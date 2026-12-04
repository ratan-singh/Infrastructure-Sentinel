// SPDX-License-Identifier: Apache-2.0
/* The device side of the link: reads the board's settings once (Vibe Mode's shared
 * information, the stored pairing and voice settings), joins Wi-Fi with the saved
 * credentials (WIFI_STORAGE_RAM: no second copy), and runs the link core on its own
 * task. The Home controller takes finished replies, the setup state and the voice
 * state from a mutex-guarded mailbox without blocking (app_sentinel's source
 * contract); its actions reach the task through its queue, the player's answer through
 * a latch.
 * Spoken clips are downloaded here into PSRAM and handed to the player (main wires
 * app_sentinel_audio), which frees them; the player's answer is latched here and
 * never waits for this task (a batch plays while the link goes on polling). The
 * link's state and buffers live in PSRAM; its task stack stays internal (it writes
 * NVS). */

#include <string.h>

#include "app_config.h"
#include "esp_check.h"
#include "esp_event.h"
#include "esp_heap_caps.h"
#include "esp_log.h"
#include "esp_netif.h"
#include "esp_timer.h"
#include "esp_wifi.h"
#include "freertos/FreeRTOS.h"
#include "freertos/queue.h"
#include "freertos/semphr.h"
#include "freertos/task.h"
#include "link_device.h"
#include "mbedtls/platform_util.h"
#include "mosaico_shared.h"
#include "nvs.h"
#include "psa/crypto.h"
#include "sentinel_link.h"

#define TASK_STACK 8192    /* esp_http_client, lwIP sockets and cJSON for the pairing reply. */
#define TASK_PRIORITY 3    /* Below GSP's render task (4): the UI never waits for the network. */
#define EVENT_DEPTH 16     /* Wi-Fi events, poll intervals, actions and player wake-ups for the task. */
#define MAX_WAIT_MS 60000  /* The task wakes at least this often. */
#define SLOW_MS 3000       /* A request this slow is logged (with every failed one). */
#define DATA_CAPS (MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT)
#define HOSTNAME "sentinel-console"
#define KEY_SERVER "sentinel_server"
#define KEY_CODE "sentinel_code"
#define SHARED_VALUE_MAX 257 /* mosaico_shared_get: 256 bytes plus NUL. */

static const char *TAG = "sentinel_link";

/* One reply as the controller receives it. */
typedef struct {
    sentinel_doc_t doc;
    int status;
    size_t len;
    char error[LINK_ERROR_MAX];
    char subject[SENTINEL_SUBJECT_MAX];
    char body[LINK_BODY_MAX + 1];
} link_msg_t;

/* The mailbox keeps the latest reply per slot: the summary, what to say, the shown
 * screen's document (a newer one replaces an older, even of another screen), an action. */
typedef enum { SLOT_ACTION = 0, SLOT_SUMMARY, SLOT_VOICE, SLOT_VIEW, SLOT_COUNT } slot_t;

static slot_t slot_of(sentinel_doc_t doc)
{
    switch (doc) {
    case SENTINEL_DOC_SUMMARY:
        return SLOT_SUMMARY;
    case SENTINEL_DOC_VOICE:
        return SLOT_VOICE;
    case SENTINEL_DOC_ACK:
    case SENTINEL_DOC_RECHECK:
        return SLOT_ACTION;
    default:
        return SLOT_VIEW;
    }
}

typedef enum {
    EVENT_WIFI = 0,
    EVENT_POLL_MS,
    EVENT_PLAYED, /* The player finished a batch (its answer is latched in `played`). */
    EVENT_ACK,    /* Hold to acknowledge. */
    EVENT_VOICE,  /* Voice on/off and volume from the board. */
    EVENT_TEST,   /* A test announcement. */
    EVENT_RECHECK, /* Hold to re-check a profile. */
    EVENT_VIEW,   /* The shown screen's document changed. */
    EVENT_REFRESH, /* The summary now. */
} event_kind_t;

#define EVENT_TEXT 100 /* Why a batch was not played; an incident id (64). */

typedef struct {
    uint8_t kind;   /* event_kind_t */
    uint8_t wifi;   /* link_wifi_event_t */
    uint8_t reason; /* link_wifi_reason_t */
    bool flag;      /* EVENT_VOICE: on. */
    uint8_t volume; /* EVENT_VOICE */
    uint32_t value; /* EVENT_POLL_MS: the interval; EVENT_VIEW: the document. */
    char text[EVENT_TEXT]; /* An incident id or a profile's name; EVENT_VIEW: the subject. */
} link_event_t;
_Static_assert(EVENT_TEXT >= SENTINEL_SUBJECT_MAX, "a view's subject fits an event");

/* The player's last answer, until the link task takes it (guarded by the lock). */
typedef struct {
    bool ready;
    uint32_t id;
    bool ok;
    char error[EVENT_TEXT];
} played_t;

struct sentinel_link {
    SemaphoreHandle_t lock; /* Guards the mailbox, status, poll_ms and played below; held briefly. */
    QueueHandle_t events;   /* To the link task: Wi-Fi events and poll intervals. */
    TaskHandle_t task;
    /* Mailbox: the latest reply per slot; the controller holds `lent` until its next take. */
    link_msg_t *pending[SLOT_COUNT];
    bool ready[SLOT_COUNT];
    link_msg_t *lent;
    sentinel_setup_status_t status;
    sentinel_voice_status_t voice;
    uint32_t poll_ms;
    sentinel_want_t want; /* The view last told to the task. */
    played_t played;
    /* Link task only (and sentinel_link_start before the task exists). */
    link_msg_t *work; /* The reply being received; swapped into the mailbox when published. */
    link_core_t core;
    sentinel_setup_t logged;
    sentinel_link_player_t player;      /* Copied at start; play is NULL without one. */
    uint8_t *clip[SENTINEL_VOICE_ITEMS]; /* Fetched for the next batch, until the player takes them. */
    size_t clip_len[SENTINEL_VOICE_ITEMS];
};

static int64_t now_ms(void)
{
    return esp_timer_get_time() / 1000;
}

static link_msg_t *msg_alloc(void)
{
    return heap_caps_calloc_prefer(1, sizeof(link_msg_t), 2, DATA_CAPS, MALLOC_CAP_DEFAULT);
}

/* A slow or failed request, without its token or a clip's name (the name is the
 * credential): which path, the status and how long it took. */
static void log_request(const link_request_t *req, const link_response_t *resp, int64_t ms)
{
    static const char CLIPS[] = "/api/v1/device/voice/clips/";
    const bool failed = resp->status == 0 || resp->status == 401 || resp->status == 429 || resp->status >= 500;
    if (!failed && ms < SLOW_MS) {
        return;
    }
    const char *path = strstr(req->url, "/api/");
    path = path != NULL ? path : "?";
    const bool clip = strncmp(path, CLIPS, sizeof(CLIPS) - 1) == 0;
    ESP_LOGW(TAG, "%s %.*s%s: HTTP %d after %lld ms%s%s", req->post ? "POST" : "GET",
             clip ? (int)(sizeof(CLIPS) - 1) : 80, path, clip ? "*.mp3" : "", resp->status, (long long)ms,
             resp->error[0] != '\0' ? " - " : "", resp->error);
}

static void drop_clips(struct sentinel_link *link)
{
    for (size_t i = 0; i < SENTINEL_VOICE_ITEMS; ++i) {
        free(link->clip[i]);
        link->clip[i] = NULL;
        link->clip_len[i] = 0;
    }
}

/* Only for a start that failed before the task existed. */
static void release(struct sentinel_link *link)
{
    for (size_t i = 0; i < SLOT_COUNT; ++i) {
        free(link->pending[i]);
    }
    free(link->lent);
    free(link->work);
    if (link->events != NULL) {
        vQueueDelete(link->events);
    }
    if (link->lock != NULL) {
        vSemaphoreDelete(link->lock);
    }
    drop_clips(link);
    link_core_deinit(&link->core);
    free(link);
}

/* link_ops_t ------------------------------------------------------------------------ */

static void op_http(void *ctx, const link_request_t *req, link_response_t *resp)
{
    struct sentinel_link *link = ctx;
    const int64_t started = now_ms();
    link_http_request(link->work->body, LINK_BODY_MAX, req, resp);
    log_request(req, resp, now_ms() - started);
}

/* A clip into PSRAM (at most LINK_CLIP_MAX), kept for the player as slot. */
static void op_fetch_clip(void *ctx, const link_request_t *req, uint8_t slot, link_response_t *resp)
{
    struct sentinel_link *link = ctx;
    if (slot >= SENTINEL_VOICE_ITEMS) {
        snprintf(resp->error, sizeof(resp->error), "no room for the clip");
        return;
    }
    char *buffer = heap_caps_malloc(LINK_CLIP_MAX + 1, DATA_CAPS); /* PSRAM only: 512 KiB. */
    if (buffer == NULL) {
        snprintf(resp->error, sizeof(resp->error), "out of memory for the clip");
        return;
    }
    const int64_t started = now_ms();
    link_http_request(buffer, LINK_CLIP_MAX, req, resp);
    log_request(req, resp, now_ms() - started);
    if (resp->status != 200 || resp->too_large || resp->body_len == 0) {
        free(buffer);
        resp->body = NULL; /* It pointed into the buffer. */
        resp->body_len = 0;
        if (resp->status == 200 && !resp->too_large) {
            snprintf(resp->error, sizeof(resp->error), "empty clip");
        }
        return;
    }
    char *fitted = heap_caps_realloc(buffer, resp->body_len, DATA_CAPS);
    free(link->clip[slot]);
    link->clip[slot] = (uint8_t *)(fitted != NULL ? fitted : buffer);
    link->clip_len[slot] = resp->body_len;
    resp->body = NULL; /* The bytes are the player's, not a reply. */
}

/* The player's answer, on its task: latched for the link task, which is woken. Never
 * dropped and never waiting for the link task (only for the lock, held for copies). */
static void on_played(void *ctx, uint32_t id, bool ok, const char *error)
{
    struct sentinel_link *link = ctx;
    xSemaphoreTake(link->lock, portMAX_DELAY);
    link->played.ready = true;
    link->played.id = id;
    link->played.ok = ok;
    snprintf(link->played.error, sizeof(link->played.error), "%s", error != NULL ? error : "");
    xSemaphoreGive(link->lock);
    const link_event_t wake = {.kind = EVENT_PLAYED};
    (void)xQueueSend(link->events, &wake, 0); /* A full queue wakes the task as well. */
}

/* The latched answer, on the link task. */
static void take_played(struct sentinel_link *link)
{
    static played_t played; /* Link task only: off its stack. */
    xSemaphoreTake(link->lock, portMAX_DELAY);
    played = link->played;
    link->played.ready = false;
    xSemaphoreGive(link->lock);
    if (played.ready) {
        link_core_played(&link->core, played.id, played.ok, played.error, now_ms());
    }
}

static bool op_play(void *ctx, const sentinel_voice_play_t *play)
{
    struct sentinel_link *link = ctx;
    if (link->player.play == NULL) {
        return false;
    }
    sentinel_link_play_t batch = {
        .id = play->id, .chime = play->chime, .volume = play->volume, .buzz = play->buzz, .clips = play->clips,
    };
    for (size_t i = 0; i < play->clips && i < SENTINEL_VOICE_ITEMS; ++i) {
        batch.clip[i] = link->clip[i];
        batch.clip_len[i] = link->clip_len[i];
        if (batch.clip[i] == NULL) {
            return false; /* The core and the slots disagree: a programming error. */
        }
    }
    if (!link->player.play(link->player.ctx, &batch, on_played, link)) {
        return false; /* The core drops the clips. */
    }
    for (size_t i = 0; i < SENTINEL_VOICE_ITEMS; ++i) {
        link->clip[i] = NULL; /* The player's now. */
        link->clip_len[i] = 0;
    }
    return true;
}

static void op_stop(void *ctx)
{
    struct sentinel_link *link = ctx;
    if (link->player.stop != NULL) {
        link->player.stop(link->player.ctx);
    }
}

static void op_drop_clips(void *ctx)
{
    drop_clips(ctx);
}

static bool op_save_voice(void *ctx, bool on, uint8_t volume)
{
    (void)ctx;
    return link_store_save_voice(on, volume) == ESP_OK;
}

static bool op_save(void *ctx, const link_store_t *store, link_save_t what)
{
    (void)ctx;
    return link_store_save(store, what) == ESP_OK;
}

/* Fill the work buffer (the body is usually there already) and swap it in. */
static void op_publish(void *ctx, const sentinel_reply_t *reply)
{
    struct sentinel_link *link = ctx;
    if ((unsigned)reply->doc >= SENTINEL_DOC_COUNT) {
        return;
    }
    const slot_t slot = slot_of(reply->doc);
    link_msg_t *msg = link->work;
    msg->doc = reply->doc;
    snprintf(msg->subject, sizeof(msg->subject), "%s", reply->subject != NULL ? reply->subject : "");
    const size_t len = reply->body == NULL ? 0 : reply->body_len < LINK_BODY_MAX ? reply->body_len : LINK_BODY_MAX;
    if (len > 0 && reply->body != msg->body) {
        memmove(msg->body, reply->body, len);
    }
    msg->body[len] = '\0';
    msg->len = len;
    msg->status = reply->http_status;
    snprintf(msg->error, sizeof(msg->error), "%s", reply->transport_error != NULL ? reply->transport_error : "");
    xSemaphoreTake(link->lock, portMAX_DELAY);
    link->work = link->pending[slot]; /* An untaken older reply is dropped: the newer wins. */
    link->pending[slot] = msg;
    link->ready[slot] = true;
    xSemaphoreGive(link->lock);
}

static void op_wifi_connect(void *ctx)
{
    (void)ctx;
    const esp_err_t err = esp_wifi_connect();
    if (err != ESP_OK) {
        ESP_LOGW(TAG, "Wi-Fi connect refused (%s)", esp_err_to_name(err));
    }
}

static void op_wifi_disconnect(void *ctx)
{
    (void)ctx;
    (void)esp_wifi_disconnect();
}

/* The UI side --------------------------------------------------------------------- */

bool sentinel_link_take(sentinel_link_handle_t link, uint32_t poll_ms, const sentinel_want_t *want,
                        sentinel_reply_t *out)
{
    if (link == NULL || out == NULL || xSemaphoreTake(link->lock, 0) != pdTRUE) {
        return false;
    }
    if (poll_ms != link->poll_ms) {
        const link_event_t event = {.kind = EVENT_POLL_MS, .value = poll_ms};
        if (xQueueSend(link->events, &event, 0) == pdTRUE) {
            link->poll_ms = poll_ms; /* Otherwise told again on the next take. */
        }
    }
    if (want != NULL && (want->doc != link->want.doc || strncmp(want->subject, link->want.subject,
                                                                sizeof(link->want.subject)) != 0)) {
        link_event_t event = {.kind = EVENT_VIEW, .value = (uint32_t)want->doc};
        snprintf(event.text, sizeof(event.text), "%.*s", (int)sizeof(want->subject) - 1, want->subject);
        if (xQueueSend(link->events, &event, 0) == pdTRUE) {
            link->want = *want; /* Otherwise told again on the next take. */
        }
    }
    bool got = false;
    for (size_t slot = 0; slot < SLOT_COUNT && !got; ++slot) { /* An action's answer first. */
        if (!link->ready[slot]) {
            continue;
        }
        link_msg_t *msg = link->pending[slot];
        link->pending[slot] = link->lent; /* The previous body is released here. */
        link->lent = msg;
        link->ready[slot] = false;
        *out = (sentinel_reply_t) {
            .doc = msg->doc, .http_status = msg->status, .body = msg->len > 0 ? msg->body : NULL,
            .body_len = msg->len, .transport_error = msg->error[0] != '\0' ? msg->error : NULL,
            .subject = msg->subject[0] != '\0' ? msg->subject : NULL,
        };
        got = true;
    }
    xSemaphoreGive(link->lock);
    return got;
}

bool sentinel_link_status(sentinel_link_handle_t link, sentinel_setup_status_t *out)
{
    if (link == NULL || out == NULL || xSemaphoreTake(link->lock, 0) != pdTRUE) {
        return false;
    }
    *out = link->status;
    xSemaphoreGive(link->lock);
    return true;
}

bool sentinel_link_voice(sentinel_link_handle_t link, sentinel_voice_status_t *out)
{
    if (link == NULL || out == NULL || xSemaphoreTake(link->lock, 0) != pdTRUE) {
        return false;
    }
    *out = link->voice;
    xSemaphoreGive(link->lock);
    return true;
}

static bool post(sentinel_link_handle_t link, const link_event_t *event)
{
    return link != NULL && xQueueSend(link->events, event, 0) == pdTRUE;
}

bool sentinel_link_ack(sentinel_link_handle_t link, const char *incident_id)
{
    if (incident_id == NULL || strnlen(incident_id, EVENT_TEXT) >= SENTINEL_ID_MAX) {
        return false;
    }
    link_event_t event = {.kind = EVENT_ACK};
    snprintf(event.text, sizeof(event.text), "%s", incident_id);
    return post(link, &event);
}

bool sentinel_link_set_voice(sentinel_link_handle_t link, bool on, uint8_t volume)
{
    const link_event_t event = {.kind = EVENT_VOICE, .flag = on, .volume = volume};
    return post(link, &event);
}

bool sentinel_link_voice_test(sentinel_link_handle_t link)
{
    const link_event_t event = {.kind = EVENT_TEST};
    return post(link, &event);
}

bool sentinel_link_recheck(sentinel_link_handle_t link, const char *name)
{
    if (name == NULL || strnlen(name, EVENT_TEXT) >= SENTINEL_ID_MAX) {
        return false;
    }
    link_event_t event = {.kind = EVENT_RECHECK};
    snprintf(event.text, sizeof(event.text), "%s", name);
    return post(link, &event);
}

bool sentinel_link_refresh(sentinel_link_handle_t link)
{
    const link_event_t event = {.kind = EVENT_REFRESH};
    return post(link, &event);
}

/* The link task ------------------------------------------------------------------- */

static const char *state_name(sentinel_setup_t state)
{
    static const char *const NAMES[SENTINEL_SETUP_COUNT] = {
        [SENTINEL_SETUP_READY] = "paired", [SENTINEL_SETUP_UNCONFIGURED] = "no sentinel_server",
        [SENTINEL_SETUP_SERVER_INVALID] = "sentinel_server invalid", [SENTINEL_SETUP_NEED_CODE] = "needs a pairing code",
        [SENTINEL_SETUP_NO_WIFI] = "no Wi-Fi saved", [SENTINEL_SETUP_WIFI_JOINING] = "joining Wi-Fi",
        [SENTINEL_SETUP_WIFI_FAILED] = "Wi-Fi failed", [SENTINEL_SETUP_PAIRING] = "pairing",
        [SENTINEL_SETUP_CODE_REJECTED] = "code rejected", [SENTINEL_SETUP_TOKEN_REJECTED] = "token rejected",
    };
    return (unsigned)state < SENTINEL_SETUP_COUNT ? NAMES[state] : "?";
}

static void publish_status(struct sentinel_link *link)
{
    sentinel_setup_status_t status;
    link_core_status(&link->core, &status);
    static sentinel_voice_status_t voice; /* Link task only: off its stack. */
    link_core_voice_status(&link->core, &voice);
    xSemaphoreTake(link->lock, portMAX_DELAY);
    link->status = status;
    link->voice = voice;
    xSemaphoreGive(link->lock);
    if (status.state != link->logged) {
        /* States and non-secret details only: never a code or a token. */
        ESP_LOGI(TAG, "Setup: %s%s%s", state_name(status.state), status.detail[0] != '\0' ? " - " : "", status.detail);
        link->logged = status.state;
    }
}

static void handle(struct sentinel_link *link, const link_event_t *event)
{
    switch (event->kind) {
    case EVENT_POLL_MS:
        link_core_set_poll_ms(&link->core, event->value);
        break;
    case EVENT_PLAYED:
        break; /* Taken from the latch after the queue (take_played). */
    case EVENT_ACK:
        if (!link_core_ack(&link->core, event->text, now_ms())) {
            ESP_LOGW(TAG, "An acknowledgement is already waiting");
        }
        break;
    case EVENT_VOICE:
        link_core_set_voice(&link->core, event->flag, event->volume, now_ms());
        break;
    case EVENT_TEST:
        (void)link_core_voice_test(&link->core);
        break;
    case EVENT_RECHECK:
        if (!link_core_recheck(&link->core, event->text, now_ms())) {
            ESP_LOGW(TAG, "An action is already waiting");
        }
        break;
    case EVENT_VIEW: {
        sentinel_want_t view = {.doc = (sentinel_doc_t)event->value};
        snprintf(view.subject, sizeof(view.subject), "%.*s", (int)sizeof(view.subject) - 1, event->text);
        link_core_set_view(&link->core, &view, now_ms());
        break;
    }
    case EVENT_REFRESH:
        link_core_refresh(&link->core, now_ms());
        break;
    default:
        link_core_wifi_event(&link->core, (link_wifi_event_t)event->wifi, (link_wifi_reason_t)event->reason,
                             now_ms());
        break;
    }
}

static void link_task(void *arg)
{
    struct sentinel_link *link = arg;
    int64_t next = now_ms();
    for (;;) {
        const int64_t now = now_ms();
        TickType_t wait = 0;
        if (next > now) {
            wait = pdMS_TO_TICKS(next - now > MAX_WAIT_MS ? MAX_WAIT_MS : next - now) + 1;
        }
        static link_event_t event; /* Link task only: off its stack. */
        if (xQueueReceive(link->events, &event, wait) == pdTRUE) {
            do {
                handle(link, &event);
            } while (xQueueReceive(link->events, &event, 0) == pdTRUE);
        }
        take_played(link);
        next = link_core_step(&link->core, now_ms());
        publish_status(link);
    }
}

/* Wi-Fi ------------------------------------------------------------------------------ */

static link_wifi_reason_t wifi_reason(uint16_t reason)
{
    switch (reason) {
    case WIFI_REASON_NO_AP_FOUND:
    case WIFI_REASON_NO_AP_FOUND_W_COMPATIBLE_SECURITY:
    case WIFI_REASON_NO_AP_FOUND_IN_AUTHMODE_THRESHOLD:
    case WIFI_REASON_NO_AP_FOUND_IN_RSSI_THRESHOLD:
        return LINK_WIFI_REASON_NOT_FOUND;
    case WIFI_REASON_AUTH_FAIL:
    case WIFI_REASON_4WAY_HANDSHAKE_TIMEOUT:
    case WIFI_REASON_HANDSHAKE_TIMEOUT:
    case WIFI_REASON_802_1X_AUTH_FAILED:
    case WIFI_REASON_MIC_FAILURE:
        return LINK_WIFI_REASON_AUTH;
    default:
        return LINK_WIFI_REASON_FAILED;
    }
}

static void post_wifi(struct sentinel_link *link, link_wifi_event_t wifi, link_wifi_reason_t reason)
{
    const link_event_t event = {.kind = EVENT_WIFI, .wifi = (uint8_t)wifi, .reason = (uint8_t)reason};
    if (xQueueSend(link->events, &event, 0) != pdTRUE) {
        ESP_LOGW(TAG, "Wi-Fi event %d dropped (queue full)", (int)wifi);
    }
}

/* Runs on the default event loop task: hand over and return. */
static void on_wifi(void *arg, esp_event_base_t base, int32_t id, void *data)
{
    struct sentinel_link *link = arg;
    if (base == WIFI_EVENT && id == WIFI_EVENT_STA_START) {
        post_wifi(link, LINK_WIFI_STARTED, LINK_WIFI_REASON_NONE);
    } else if (base == WIFI_EVENT && id == WIFI_EVENT_STA_CONNECTED) {
        post_wifi(link, LINK_WIFI_CONNECTED, LINK_WIFI_REASON_NONE);
    } else if (base == WIFI_EVENT && id == WIFI_EVENT_STA_DISCONNECTED) {
        const wifi_event_sta_disconnected_t *event = data;
        post_wifi(link, LINK_WIFI_DISCONNECTED, event != NULL ? wifi_reason(event->reason) : LINK_WIFI_REASON_FAILED);
    } else if (base == IP_EVENT && id == IP_EVENT_STA_GOT_IP) {
        post_wifi(link, LINK_WIFI_GOT_IP, LINK_WIFI_REASON_NONE);
    } else if (base == IP_EVENT && id == IP_EVENT_STA_LOST_IP) {
        post_wifi(link, LINK_WIFI_LOST_IP, LINK_WIFI_REASON_NONE);
    }
}

/* Station mode with the shared credentials, kept in RAM only. The Iris TCP
 * transport (sdkconfig) starts listening once this interface exists. */
static esp_err_t wifi_start(struct sentinel_link *link, const app_config_wifi_t *creds)
{
    ESP_RETURN_ON_ERROR(esp_netif_init(), TAG, "netif");
    const esp_err_t loop = esp_event_loop_create_default();
    if (loop != ESP_OK && loop != ESP_ERR_INVALID_STATE) { /* Already created: fine. */
        return loop;
    }
    esp_netif_t *netif = esp_netif_create_default_wifi_sta();
    if (netif == NULL) {
        return ESP_ERR_NO_MEM;
    }
    (void)esp_netif_set_hostname(netif, HOSTNAME);
    const wifi_init_config_t init = WIFI_INIT_CONFIG_DEFAULT();
    ESP_RETURN_ON_ERROR(esp_wifi_init(&init), TAG, "init");
    ESP_RETURN_ON_ERROR(esp_event_handler_instance_register(WIFI_EVENT, ESP_EVENT_ANY_ID, on_wifi, link, NULL), TAG,
                        "events");
    ESP_RETURN_ON_ERROR(esp_event_handler_instance_register(IP_EVENT, IP_EVENT_STA_GOT_IP, on_wifi, link, NULL), TAG,
                        "events");
    ESP_RETURN_ON_ERROR(esp_event_handler_instance_register(IP_EVENT, IP_EVENT_STA_LOST_IP, on_wifi, link, NULL), TAG,
                        "events");
    ESP_RETURN_ON_ERROR(esp_wifi_set_storage(WIFI_STORAGE_RAM), TAG, "storage");
    ESP_RETURN_ON_ERROR(esp_wifi_set_mode(WIFI_MODE_STA), TAG, "mode");

    wifi_config_t *config = calloc(1, sizeof(*config));
    if (config == NULL) {
        return ESP_ERR_NO_MEM;
    }
    /* Validated lengths; full-length arrays need no NUL (app_config README). */
    memcpy(config->sta.ssid, creds->ssid, strnlen(creds->ssid, sizeof(config->sta.ssid)));
    memcpy(config->sta.password, creds->password, strnlen(creds->password, sizeof(config->sta.password)));
    config->sta.threshold.authmode = creds->password[0] != '\0' ? WIFI_AUTH_WPA2_PSK : WIFI_AUTH_OPEN;
    config->sta.sae_pwe_h2e = WPA3_SAE_PWE_BOTH;
    config->sta.scan_method = WIFI_ALL_CHANNEL_SCAN;
    config->sta.sort_method = WIFI_CONNECT_AP_BY_SIGNAL;
    esp_err_t err = esp_wifi_set_config(WIFI_IF_STA, config);
    mbedtls_platform_zeroize(config, sizeof(*config));
    free(config);
    ESP_RETURN_ON_ERROR(err, TAG, "config");
    return esp_wifi_start(); /* WIFI_EVENT_STA_START: the core joins. */
}

/* Settings ---------------------------------------------------------------------------- */

static bool fingerprint(const char *code, uint8_t *fp)
{
    size_t len = 0;
    return psa_crypto_init() == PSA_SUCCESS &&
           psa_hash_compute(PSA_ALG_SHA_256, (const uint8_t *)code, strlen(code), fp, LINK_FP_LEN, &len) ==
           PSA_SUCCESS && len == LINK_FP_LEN;
}

/* Vibe Mode's shared information, read once: it changes only while Vibe Mode runs.
 * The voice settings are this app's own (NVS), the config's values until set. */
static void read_settings(link_settings_t *s, app_config_wifi_t *wifi, const sentinel_link_config_t *config)
{
    memset(s, 0, sizeof(*s));
    s->voice_on = config->voice_on;
    s->voice_volume = config->voice_volume;
    link_store_load_voice(&s->voice_on, &s->voice_volume);
    esp_err_t err = mosaico_shared_get(KEY_SERVER, s->server, sizeof(s->server));
    s->server_cfg = err == ESP_OK ? LINK_CFG_SET : err == ESP_ERR_NVS_NOT_FOUND ? LINK_CFG_MISSING : LINK_CFG_UNREADABLE;
    if (s->server_cfg == LINK_CFG_UNREADABLE) {
        ESP_LOGW(TAG, "%s unreadable (%s)", KEY_SERVER, esp_err_to_name(err));
    }

    char *raw = calloc(1, SHARED_VALUE_MAX);
    err = raw != NULL ? mosaico_shared_get(KEY_CODE, raw, SHARED_VALUE_MAX) : ESP_ERR_NO_MEM;
    if (err == ESP_OK) {
        s->code_state = link_code_normalize(raw, s->code);
        if (s->code_state == LINK_CODE_OK && !fingerprint(s->code, s->code_fp)) {
            ESP_LOGE(TAG, "Cannot hash %s; pairing is not possible", KEY_CODE);
            link_zeroize(s->code, sizeof(s->code));
            s->code_state = LINK_CODE_MISSING;
        }
    } else if (err != ESP_ERR_NVS_NOT_FOUND) {
        ESP_LOGW(TAG, "%s unreadable (%s)", KEY_CODE, esp_err_to_name(err));
    }
    if (raw != NULL) {
        mbedtls_platform_zeroize(raw, SHARED_VALUE_MAX);
        free(raw);
    }

    err = app_config_load_wifi(wifi);
    s->wifi_saved = err == ESP_OK;
    if (err != ESP_OK && err != ESP_ERR_NVS_NOT_FOUND) {
        ESP_LOGW(TAG, "Saved Wi-Fi unusable (%s); check Vibe Mode settings", esp_err_to_name(err));
    }
}

/* Start ------------------------------------------------------------------------------- */

static esp_err_t init_core(struct sentinel_link *link, const sentinel_link_config_t *config, app_config_wifi_t *wifi)
{
    link_settings_t *settings = calloc(1, sizeof(*settings));
    link_store_t *store = calloc(1, sizeof(*store));
    if (settings == NULL || store == NULL) {
        free(settings);
        free(store);
        return ESP_ERR_NO_MEM;
    }
    read_settings(settings, wifi, config);
    const esp_err_t err = link_store_load(store);
    if (err != ESP_OK) {
        ESP_LOGW(TAG, "Pairing record unreadable (%s); pairing again if a code is set", esp_err_to_name(err));
    }
    const link_ops_t ops = {
        .ctx = link, .http = op_http, .save = op_save, .publish = op_publish,
        .wifi_connect = op_wifi_connect, .wifi_disconnect = op_wifi_disconnect,
        .fetch_clip = op_fetch_clip, .play = op_play, .stop = op_stop, .drop_clips = op_drop_clips,
        .save_voice = op_save_voice,
    };
    link_core_init(&link->core, &ops, settings, store, now_ms());
    mbedtls_platform_zeroize(settings, sizeof(*settings));
    mbedtls_platform_zeroize(store, sizeof(*store));
    free(settings);
    free(store);
    link_core_status(&link->core, &link->status);
    link_core_voice_status(&link->core, &link->voice);
    link->logged = SENTINEL_SETUP_COUNT;
    return ESP_OK;
}

esp_err_t sentinel_link_start(const sentinel_link_config_t *config, sentinel_link_handle_t *out_handle)
{
    if (config == NULL || out_handle == NULL) {
        return ESP_ERR_INVALID_ARG;
    }
    *out_handle = NULL;
    /* PSRAM: about 5.6 KiB of state (no atomics; the lock and queue are FreeRTOS objects). */
    struct sentinel_link *link = heap_caps_calloc_prefer(1, sizeof(*link), 2, DATA_CAPS, MALLOC_CAP_DEFAULT);
    if (link == NULL) {
        return ESP_ERR_NO_MEM;
    }
    if (config->player != NULL) {
        link->player = *config->player;
    }
    link->lock = xSemaphoreCreateMutex();
    link->events = xQueueCreate(EVENT_DEPTH, sizeof(link_event_t));
    bool ok = link->lock != NULL && link->events != NULL;
    for (size_t i = 0; i < SLOT_COUNT && ok; ++i) {
        link->pending[i] = msg_alloc();
        ok = link->pending[i] != NULL;
    }
    link->lent = ok ? msg_alloc() : NULL;
    link->work = ok ? msg_alloc() : NULL;
    app_config_wifi_t *wifi = ok && link->lent != NULL && link->work != NULL ? calloc(1, sizeof(*wifi)) : NULL;
    if (wifi == NULL || init_core(link, config, wifi) != ESP_OK) {
        free(wifi);
        release(link);
        return ESP_ERR_NO_MEM;
    }
    link->poll_ms = LINK_POLL_DEFAULT_MS;
    link->want.doc = SENTINEL_DOC_SYSTEMS; /* As the core starts (Home). */

    if (xTaskCreate(link_task, "sentinel_link", TASK_STACK, link, TASK_PRIORITY, &link->task) != pdPASS) {
        mbedtls_platform_zeroize(wifi, sizeof(*wifi));
        free(wifi);
        release(link);
        return ESP_ERR_NO_MEM;
    }
    if (link_core_wants_wifi(&link->core)) {
        const esp_err_t err = wifi_start(link, wifi);
        if (err != ESP_OK) {
            ESP_LOGE(TAG, "Wi-Fi did not start (%s)", esp_err_to_name(err));
            post_wifi(link, LINK_WIFI_START_FAILED, LINK_WIFI_REASON_START);
        }
    }
    mbedtls_platform_zeroize(wifi, sizeof(*wifi));
    free(wifi);
    *out_handle = link;
    return ESP_OK;
}

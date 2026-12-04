// SPDX-License-Identifier: Apache-2.0
#include <stdio.h>

#include "app_display.h"
#include "app_memory.h"
#include "app_sentinel.h"
#include "esp_iris.h"
#include "esp_log.h"
#include "esp_timer.h"
#include "iris_ota_support.h"
#include "iris_pointer.h"
#include "iris_screen_mirror.h"
#include "nvs_flash.h"
#include "sentinel_audio.h"
#include "sentinel_link.h"
#include "ui_bundle.h"

static const char *TAG = "sentinel_console";

/* The composition root retains owned handles, never controller internals. */
static struct {
    esp_gsp_handle_t ui;
    sentinel_audio_handle_t audio;
    sentinel_link_handle_t link;
    app_sentinel_handle_t controller;
} application;

/* The controller's clock; the link uses the same one (esp_timer), so retry times
 * in its setup state count down correctly on Home. */
static int64_t uptime_ms(void *ctx)
{
    (void)ctx;
    return esp_timer_get_time() / 1000;
}

#define SCREEN_PX 480 /* The ESP-Mosaico display. */
#define HEAP_LOG_MS 15000 /* One `sentinel_mem` heap line this often (app_memory). */

/* The controller shows the screen; the log says which (Home's back has nowhere to go). */
static void navigate(void *ctx, const app_sentinel_nav_t *nav)
{
    (void)ctx;
    ESP_LOGI(TAG, "Screen %d%s%s", (int)nav->screen, nav->id[0] != '\0' ? " " : "", nav->id);
}

/* Spoken alerts: the link fetches what to say, the audio task says it. */
static const sentinel_audio_chime_t CHIMES[] = {
    [SENTINEL_CHIME_TEST] = SENTINEL_AUDIO_CHIME_TEST, [SENTINEL_CHIME_RESOLVED] = SENTINEL_AUDIO_CHIME_RESOLVED,
    [SENTINEL_CHIME_WARNING] = SENTINEL_AUDIO_CHIME_WARNING, [SENTINEL_CHIME_CRITICAL] = SENTINEL_AUDIO_CHIME_CRITICAL,
};

static bool speaker_play(void *ctx, const sentinel_link_play_t *play, sentinel_link_played_fn done, void *done_ctx)
{
    _Static_assert(SENTINEL_AUDIO_CLIPS == SENTINEL_VOICE_ITEMS, "a batch fits the player");
    sentinel_audio_batch_t batch = {
        .id = play->id,
        .chime = (size_t)play->chime < sizeof(CHIMES) / sizeof(CHIMES[0]) ? CHIMES[play->chime]
        : SENTINEL_AUDIO_CHIME_WARNING,
        .volume = play->volume, .buzz = play->buzz, .clips = play->clips,
    };
    for (size_t i = 0; i < play->clips && i < SENTINEL_AUDIO_CLIPS; ++i) {
        batch.clip[i] = play->clip[i];
        batch.clip_len[i] = play->clip_len[i];
    }
    return sentinel_audio_play(ctx, &batch, done, done_ctx);
}

static void speaker_stop(void *ctx)
{
    sentinel_audio_stop(ctx);
}

static bool link_voice(void *ctx, sentinel_voice_status_t *out)
{
    return sentinel_link_voice(ctx, out);
}

static bool link_act(void *ctx, const app_sentinel_action_t *action)
{
    switch (action->act) {
    case APP_SENTINEL_ACT_ACK:
        return sentinel_link_ack(ctx, action->id);
    case APP_SENTINEL_ACT_RECHECK:
        return sentinel_link_recheck(ctx, action->id);
    case APP_SENTINEL_ACT_VOICE:
        return sentinel_link_set_voice(ctx, action->on, action->volume);
    case APP_SENTINEL_ACT_VOICE_TEST:
        return sentinel_link_voice_test(ctx);
    case APP_SENTINEL_ACT_REFRESH:
        return sentinel_link_refresh(ctx);
    default:
        return false;
    }
}

/* The link feeds the console (UI loop, non-blocking: see app_sentinel_link). */
static bool link_source(void *ctx, const app_sentinel_poll_t *poll, sentinel_reply_t *out)
{
    return sentinel_link_take(ctx, poll->poll_ms, &poll->want, out);
}

/* Touches injected over Iris (pointer/v1), for the console's scroll. */
static bool injected_pointer(void *ctx, app_sentinel_pointer_t *out)
{
    (void)ctx;
    return iris_pointer_take(&out->x, &out->y, &out->pressed);
}

static bool link_setup(void *ctx, sentinel_setup_status_t *out)
{
    return sentinel_link_status(ctx, out);
}

/* Without a link (out of memory at start), Home still says why nothing arrives. */
static bool no_link(void *ctx, sentinel_setup_status_t *out)
{
    (void)ctx;
    *out = (sentinel_setup_status_t) {
        .state = SENTINEL_SETUP_WIFI_FAILED
    };
    snprintf(out->detail, sizeof(out->detail), "network did not start");
    return true;
}

void app_main(void)
{
    /* Every cJSON tree (the model parses 16 KiB replies on the UI loop) goes to PSRAM:
     * internal RAM is for Wi-Fi, the display and the other drivers. */
    app_memory_json_in_psram();
    ESP_ERROR_CHECK_WITHOUT_ABORT(esp_iris_boot_probe());
    ESP_ERROR_CHECK(nvs_flash_init());
    app_memory_log("boot");
    /* Recovery must remain reachable even when the UI bundle cannot be loaded. */
    iris_ota_support_start();

    esp_gsp_config_t config;
    const esp_err_t err = ui_bundle_open(&config);
    if (err != ESP_OK) {
        ESP_LOGE(TAG, "GSP UI unavailable (0x%x); Recovery RPC remains active", err);
        return;
    }
    esp_gsp_esp_lcd_config_t display;
    const esp_err_t display_err = app_display_init(&display);
    if (display_err != ESP_OK) {
        ESP_LOGE(TAG, "Display unavailable (0x%x); Recovery RPC remains active", display_err);
        return;
    }
    ESP_ERROR_CHECK(iris_screen_mirror_init());
    ESP_ERROR_CHECK(esp_gsp_esp_lcd_start(&config, &display, &application.ui));
    ESP_ERROR_CHECK(iris_screen_mirror_attach(application.ui));
    app_memory_log("display");

    /* Spoken alerts play on their own task (Sentinel ADR-0021); without it they are
     * reported as not played and Sentinel retries them. */
    const esp_err_t audio_err = sentinel_audio_start(&application.audio);
    if (audio_err != ESP_OK) {
        ESP_LOGE(TAG, "Speaker unavailable (%s)", esp_err_to_name(audio_err));
    }
    app_memory_log("audio");
    const sentinel_link_player_t speaker = {
        .ctx = application.audio, .play = speaker_play, .stop = speaker_stop,
    };
    /* The link reads Vibe Mode's shared information (Wi-Fi, sentinel_server,
     * sentinel_code), its own pairing record and voice settings (on by default for
     * every board), joins Wi-Fi, pairs, polls, and fetches what to say. */
    const sentinel_link_config_t link = {
        .voice_on = SENTINEL_VOICE_DEFAULT_ON, .voice_volume = SENTINEL_VOICE_DEFAULT_VOLUME,
        .player = application.audio != NULL ? &speaker : NULL,
    };
    const esp_err_t link_err = sentinel_link_start(&link, &application.link);
    if (link_err != ESP_OK) {
        ESP_LOGE(TAG, "Sentinel link unavailable (%s)", esp_err_to_name(link_err));
    }
    app_memory_log("link");
    const app_sentinel_config_t sentinel = {
        .clock = uptime_ms,
        .source = application.link != NULL ? link_source : NULL,
        .source_ctx = application.link,
        .navigate = navigate,
        .setup = application.link != NULL ? link_setup : no_link,
        .setup_ctx = application.link,
        .voice = application.link != NULL ? link_voice : NULL,
        .voice_ctx = application.link,
        .act = application.link != NULL ? link_act : NULL,
        .act_ctx = application.link,
        .pointer = injected_pointer,
        .voice_on = SENTINEL_VOICE_DEFAULT_ON,
    };
    ESP_ERROR_CHECK(app_sentinel_create(application.ui, &sentinel, &application.controller));
    /* A test hook: a host can tap and drag the screen over Iris (app_iris_pointer). */
    const esp_err_t pointer_err = iris_pointer_start(application.ui, SCREEN_PX, SCREEN_PX);
    if (pointer_err != ESP_OK) {
        ESP_LOGW(TAG, "Iris pointer/v1 unavailable (%s)", esp_err_to_name(pointer_err));
    }
    /* The heap every 15 s, at once when a frame does not reach the panel, and each
     * task's stack once (the numbers `mosaico.py iris memory` lists). */
    app_memory_log("console");
    const esp_err_t watch_err = app_memory_watch_start(HEAP_LOG_MS);
    if (watch_err != ESP_OK) {
        ESP_LOGW(TAG, "Heap watch unavailable (%s)", esp_err_to_name(watch_err));
    }
    /* GSP retains the callback context. Device UI, controller, link and audio live until
     * reboot; teardown requires quiescing GSP before app_sentinel_destroy(). */
    ESP_LOGI(TAG, "Sentinel console ready");
}

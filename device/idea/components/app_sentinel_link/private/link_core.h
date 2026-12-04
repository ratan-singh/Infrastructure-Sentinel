// SPDX-License-Identifier: Apache-2.0
#pragma once

/* Private to app_sentinel_link: the portable link core. It decides when to join
 * Wi-Fi, pair, poll and back off, and turns answers into replies for the Home
 * controller and the setup state; the device adapter (link_device.c) performs the
 * side effects through link_ops_t, and the host tests use fakes. Plain C11 and
 * cJSON: no ESP-IDF, RTOS or clock of its own. Single owner: every call comes from
 * the link task (or a test). Contracts: ../README.md. */

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#include "sentinel_model.h"
#include "sentinel_pages.h"
#include "sentinel_voice.h"

#define LINK_SERVER_MAX 257 /* sentinel_server: a shared value is at most 256 bytes. */
#define LINK_HOST_MAX 254   /* A DNS name is at most 253 characters. */
#define LINK_URL_MAX 320    /* Base URL plus the longest API path. */
#define LINK_CODE_MIN 8     /* Normalised pairing code: 8..32 of [0-9A-Z] (Sentinel issues 8). */
#define LINK_CODE_MAX 33
#define LINK_TOKEN_MIN 16   /* Device token: 16..128 URL-safe characters (Sentinel issues 48). */
#define LINK_TOKEN_MAX 129
#define LINK_NAME_MAX 65    /* Board name and token id from the pairing reply. */
#define LINK_FP_LEN 32      /* SHA-256 of a normalised code. */
#define LINK_BODY_MAX 16384 /* Sentinel refuses device replies above 16 KiB. */
#define LINK_ERROR_MAX 48   /* Why a request got no HTTP answer. */
#define LINK_CLIP_MAX (512 * 1024) /* A spoken clip: 64 kbit/s MP3, about a minute. */

#define LINK_POLL_MIN_MS 5000U /* poll_after_s is clamped to 5..300 s, as the model does. */
#define LINK_POLL_MAX_MS 300000U
#define LINK_POLL_DEFAULT_MS 15000U
#define LINK_TOKEN_RETRY_MS 300000      /* A rejected token is tried again every 5 min. */
#define LINK_PAIR_BACKOFF_MIN_MS 10000  /* Pairing after a failure: 10 s, doubling... */
#define LINK_PAIR_BACKOFF_MAX_MS 120000 /* ...up to 2 min. */
#define LINK_OLD_SERVER_RETRY_MS 300000 /* No pairing endpoint (HTTP 404): every 5 min. */
#define LINK_RETRY_AFTER_DEFAULT_S 60   /* 429 without a readable Retry-After. */
#define LINK_RETRY_AFTER_MAX_S 3600
#define LINK_WIFI_BACKOFF_MIN_MS 1000   /* Joining Wi-Fi after a failure: 1 s, doubling... */
#define LINK_WIFI_BACKOFF_MAX_MS 60000  /* ...up to 1 min. */
#define LINK_WIFI_JOIN_TIMEOUT_MS 30000 /* No IP address this long after a try: start again. */

#define LINK_PATH_PAIR "/api/v1/device/pair"
#define LINK_PATH_SUMMARY "/api/v1/device/summary"
#define LINK_PATH_SYSTEMS "/api/v1/device/systems"
#define LINK_PATH_VOICE SENTINEL_VOICE_PATH
#define LINK_PATH_INCIDENTS "/api/v1/device/incidents" /* /{id} and /{id}/ack */
#define LINK_PATH_READINESS "/api/v1/device/readiness" /* /{name}/run */
#define LINK_RECHECK_TIMEOUT_MS 90000 /* A re-check runs the profile's checks first (RECHECK_TIMEOUT_MS). */

/* Text helpers (link_parse.c) ------------------------------------------------------ */

typedef enum {
    LINK_URL_OK = 0,
    LINK_URL_EMPTY,
    LINK_URL_SCHEME, /* Not http:// (https is not supported). */
    LINK_URL_HOST,   /* Missing or malformed host name or address. */
    LINK_URL_PORT,   /* Port is not 1..65535. */
    LINK_URL_PATH,   /* A path, query or fragment after the address. */
    LINK_URL_CHARS,  /* User name, percent-escapes, spaces, backslashes or control characters. */
} link_url_err_t;

typedef struct {
    char base[LINK_SERVER_MAX]; /* "http://host[:port]": lower case, no trailing slash. */
    char host[LINK_SERVER_MAX]; /* "host[:port]", for the screen. */
} link_url_t;

/** Validate sentinel_server: [http://]host[:port][/], host a DNS name, IPv4 or [IPv6]. */
link_url_err_t link_url_parse(const char *text, link_url_t *out);

/** The setup problem for a URL error, as shown in the footer. */
const char *link_url_problem(link_url_err_t err);

typedef enum {
    LINK_CODE_MISSING = 0,
    LINK_CODE_INVALID,
    LINK_CODE_OK,
} link_code_t;

/** Normalise a pairing code as Sentinel does (upper case; spaces and dashes dropped;
 * O read as 0, I and L as 1) into out (LINK_CODE_MAX bytes, cleared unless OK). */
link_code_t link_code_normalize(const char *text, char *out);

/** Retry-After in seconds (delta-seconds only), or -1 when absent or unreadable. */
int32_t link_parse_retry_after(const char *value);

/** A device token this board will send: LINK_TOKEN_MIN.. characters of [A-Za-z0-9_.-]. */
bool link_token_valid(const char *token);

/** Clear secrets so the compiler cannot elide it (mbedtls_platform_zeroize on the device). */
void link_zeroize(void *buffer, size_t size);

/* The core -------------------------------------------------------------------------- */

typedef enum {
    LINK_WIFI_REASON_NONE = 0,
    LINK_WIFI_REASON_NOT_FOUND, /* No access point with the saved name (or security). */
    LINK_WIFI_REASON_AUTH,      /* The password was refused (handshake or authentication failure). */
    LINK_WIFI_REASON_NO_IP,     /* Joined, but no address from DHCP in time. */
    LINK_WIFI_REASON_FAILED,    /* Any other failure to join. */
    LINK_WIFI_REASON_LOST,      /* Was connected, then dropped. */
    LINK_WIFI_REASON_START,     /* The driver could not start: no retries. */
} link_wifi_reason_t;

typedef enum {
    LINK_WIFI_STARTED = 0, /* Station started: join now. */
    LINK_WIFI_CONNECTED,   /* Associated (no address yet). */
    LINK_WIFI_GOT_IP,
    LINK_WIFI_LOST_IP,
    LINK_WIFI_DISCONNECTED, /* With a reason. */
    LINK_WIFI_START_FAILED,
} link_wifi_event_t;

typedef struct {
    bool post;
    const char *url;    /* Base URL plus path. */
    const char *body;   /* POST body (JSON) or NULL. */
    size_t body_len;
    const char *bearer; /* Device token, or NULL (pairing). Never log it. */
    uint32_t timeout_ms; /* Per step; 0 = the adapter's default (10 s). */
} link_request_t;

typedef struct {
    int status;             /* HTTP status; 0 = no HTTP answer (see error). */
    const char *body;       /* Owned by the adapter until its next request. */
    size_t body_len;        /* At most LINK_BODY_MAX. */
    bool too_large;         /* The reply was longer than LINK_BODY_MAX (body is cut). */
    int32_t retry_after_s;  /* Retry-After, or -1. */
    char error[LINK_ERROR_MAX];
} link_response_t;

/* What the board keeps in its own NVS namespace (link_store.c). */
typedef struct {
    bool has_token;
    char token[LINK_TOKEN_MAX];     /* Secret. */
    char token_id[LINK_NAME_MAX];
    char server[LINK_SERVER_MAX];   /* Normalised base URL the token belongs to. */
    char name[LINK_NAME_MAX];       /* Board name the token was issued for. */
    bool has_used_fp;               /* The code the token came from: never sent again. */
    uint8_t used_fp[LINK_FP_LEN];
    bool has_rejected_fp;           /* The last code Sentinel refused: never sent again. */
    uint8_t rejected_fp[LINK_FP_LEN];
} link_store_t;

typedef enum {
    LINK_SAVE_PAIRED = 0,   /* token, token_id, server, name, used_fp */
    LINK_SAVE_REJECTED_CODE, /* rejected_fp */
} link_save_t;

typedef enum {
    LINK_CFG_MISSING = 0,
    LINK_CFG_SET,
    LINK_CFG_UNREADABLE, /* Shared information could not be read. */
} link_cfg_t;

/* Read once at start (Vibe Mode changes shared information only while it runs). */
typedef struct {
    link_cfg_t server_cfg;
    char server[LINK_SERVER_MAX];  /* sentinel_server as saved. */
    link_code_t code_state;
    char code[LINK_CODE_MAX];      /* Normalised sentinel_code. Secret. */
    uint8_t code_fp[LINK_FP_LEN];  /* SHA-256 of code. */
    bool wifi_saved;               /* Vibe Mode has a valid Wi-Fi pair. */
    bool voice_on;                 /* Spoken alerts on (this app's own setting). */
    uint8_t voice_volume;          /* 60, 80 or 100 (%). */
} link_settings_t;

typedef struct {
    void *ctx;
    /* One blocking HTTP exchange; the adapter bounds time and size. */
    void (*http)(void *ctx, const link_request_t *request, link_response_t *response);
    /* Persist part of the store; false on failure (the core carries on in RAM). */
    bool (*save)(void *ctx, const link_store_t *store, link_save_t what);
    /* Hand a reply (or failure) to the Home controller; copy what is kept. */
    void (*publish)(void *ctx, const sentinel_reply_t *reply);
    void (*wifi_connect)(void *ctx);
    void (*wifi_disconnect)(void *ctx);
    /* Spoken alerts (optional; without a player a batch is reported as not played). */
    /* Download a clip into the player's slot (at most LINK_CLIP_MAX; body not kept here). */
    void (*fetch_clip)(void *ctx, const link_request_t *request, uint8_t slot, link_response_t *response);
    /* Start the batch (chime, then slots 0..clips-1) without waiting; the player owns the clips
     * from here and answers with link_core_played(). False: it could not start. */
    bool (*play)(void *ctx, const sentinel_voice_play_t *play);
    void (*stop)(void *ctx);       /* Stop the sound now (it still answers). */
    void (*drop_clips)(void *ctx); /* Free clips fetched for a batch that will not play. */
    bool (*save_voice)(void *ctx, bool on, uint8_t volume); /* Keep the settings. */
} link_ops_t;

typedef enum {
    LINK_MODE_IDLE = 0, /* Nothing to do on the network: the setup state says why. */
    LINK_MODE_PAIR,     /* Exchange the code for a token. */
    LINK_MODE_POLL,     /* Poll the device endpoints with the token. */
} link_mode_t;

typedef struct {
    link_ops_t ops;
    link_settings_t cfg;
    link_store_t store;
    link_url_t url;
    link_mode_t mode;
    sentinel_setup_t idle_state;         /* LINK_MODE_IDLE: what the guide shows. */
    char idle_problem[SENTINEL_TEXT_MAX];

    bool wifi_started, wifi_start_failed, wifi_associated, wifi_up, wifi_kicked;
    uint32_t wifi_failures;              /* Since the last address. */
    link_wifi_reason_t wifi_reason;
    int64_t wifi_next_ms;                /* Next join; 0 = none scheduled. */
    int64_t wifi_attempt_ms;             /* Join in progress since; 0 = none. */

    int64_t pair_next_ms;
    uint32_t pair_failures;
    bool pair_waiting;                   /* A retry is scheduled (for the countdown). */
    char pair_problem[SENTINEL_TEXT_MAX];

    uint32_t poll_ms;
    int64_t summary_next_ms, view_next_ms;
    int64_t summary_last_ms, view_last_ms; /* -1 = never asked. */
    sentinel_want_t view;                /* The shown screen's document (main.lua view_path). */
    bool summary_ok;                     /* Sentinel answered a summary since start. */
    bool token_rejected;                 /* The last authenticated answer was 401. */
    sentinel_voice_t voice;              /* Spoken alerts: what to ask, play and confirm. */
    bool ack_pending;                    /* An action (acknowledge or re-check), sent before anything else. */
    sentinel_doc_t action_doc;           /* SENTINEL_DOC_ACK or SENTINEL_DOC_RECHECK */
    char ack_id[SENTINEL_ID_MAX];        /* The incident, or the profile's name. */
    char url_buf[LINK_URL_MAX];
    char body_buf[64];                   /* Pairing request body (secret while used). */
} link_core_t;

/** Start from the settings read at boot and the stored record (both copied; the
 * caller clears its own copies). Decides the mode; clears the code when unused. */
void link_core_init(link_core_t *core, const link_ops_t *ops, const link_settings_t *settings,
                    const link_store_t *store, int64_t now_ms);

/** Does the board need the network (pairing or polling)? Start Wi-Fi only then. */
bool link_core_wants_wifi(const link_core_t *core);

/** Feed a Wi-Fi event (reason only with LINK_WIFI_DISCONNECTED). */
void link_core_wifi_event(link_core_t *core, link_wifi_event_t event, link_wifi_reason_t reason, int64_t now_ms);

/** The poll interval the controller derived from the last summary (clamped 5..300 s). */
void link_core_set_poll_ms(link_core_t *core, uint32_t poll_ms);

/** Do what is due (at most one HTTP request). Returns when to call again (INT64_MAX = on an event). */
int64_t link_core_step(link_core_t *core, int64_t now_ms);

/** The setup state for the Home controller (same clock as now_ms). */
void link_core_status(const link_core_t *core, sentinel_setup_status_t *out);

/** Voice alerts on/off and volume (60/80/100) from the board's settings; kept with ops.save_voice. */
void link_core_set_voice(link_core_t *core, bool on, uint8_t volume, int64_t now_ms);

/** Ask Sentinel for a test announcement; false while voice is off. */
bool link_core_voice_test(link_core_t *core);

/** The player finished batch id (ok, or why not). */
void link_core_played(link_core_t *core, uint32_t id, bool ok, const char *error, int64_t now_ms);

/** Acknowledge an incident (POST .../incidents/{id}/ack); the answer is published as SENTINEL_DOC_ACK,
 * a refusal (not polling, no Wi-Fi, bad id) at once. False if an action is already waiting. */
bool link_core_ack(link_core_t *core, const char *incident_id, int64_t now_ms);

/** Re-check a readiness profile now (POST .../readiness/{name}/run, up to 90 s); the answer is
 * published as SENTINEL_DOC_RECHECK, a refusal at once. False if an action is already waiting. */
bool link_core_recheck(link_core_t *core, const char *name, int64_t now_ms);

/** The document the shown screen needs; a new one is asked for at once (main.lua set_view). */
void link_core_set_view(link_core_t *core, const sentinel_want_t *view, int64_t now_ms);

/** Ask for the summary now (More: REFRESH). */
void link_core_refresh(link_core_t *core, int64_t now_ms);

/** Spoken alerts as the board shows them. */
void link_core_voice_status(const link_core_t *core, sentinel_voice_status_t *out);

/** Clear the secrets (code, token, request bodies). */
void link_core_deinit(link_core_t *core);

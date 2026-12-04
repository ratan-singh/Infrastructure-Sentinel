// SPDX-License-Identifier: Apache-2.0
#pragma once

#include <stdbool.h>
#include <stdint.h>
#include "esp_gsp.h"
#include "sentinel_model.h"
#include "sentinel_pages.h"
#include "sentinel_voice.h"

#ifdef __cplusplus
extern "C" {
#endif

/** Opaque console controller; ownership and threading contracts: ../README.md. */
typedef struct app_sentinel *app_sentinel_handle_t;

/** Screens a control can ask for (reported to `navigate` after the controller shows it). */
typedef enum {
    APP_SENTINEL_NAV_BACK = 0,  /**< Leave the app (Home's back button). */
    APP_SENTINEL_NAV_HOME,
    APP_SENTINEL_NAV_SYSTEMS,
    APP_SENTINEL_NAV_SYSTEM,    /**< One host or service: see kind and id. */
    APP_SENTINEL_NAV_INCIDENTS,
    APP_SENTINEL_NAV_READINESS,
    APP_SENTINEL_NAV_SETTINGS,
    APP_SENTINEL_NAV_INCIDENT,  /**< One incident (the takeover's subject): see id. */
    APP_SENTINEL_NAV_PROFILE,   /**< One readiness profile: its name in id. */
} app_sentinel_screen_t;

/** A tap's navigation request. */
typedef struct {
    app_sentinel_screen_t screen;
    sentinel_target_kind_t kind; /**< APP_SENTINEL_NAV_SYSTEM only. */
    char id[SENTINEL_ID_MAX];    /**< APP_SENTINEL_NAV_SYSTEM, _INCIDENT; a profile's name for _PROFILE. */
} app_sentinel_nav_t;

/** Something a control asks the link to do. */
typedef enum {
    APP_SENTINEL_ACT_ACK = 0,   /**< Acknowledge incident id (POST .../incidents/{id}/ack). */
    APP_SENTINEL_ACT_RECHECK,   /**< Re-check profile id now (POST .../readiness/{name}/run). */
    APP_SENTINEL_ACT_VOICE,     /**< Voice alerts on/off and volume, kept on the board. */
    APP_SENTINEL_ACT_VOICE_TEST, /**< Ask Sentinel for a test announcement. */
    APP_SENTINEL_ACT_REFRESH,   /**< Ask for the summary now (More: REFRESH). */
} app_sentinel_act_t;

typedef struct {
    app_sentinel_act_t act;
    char id[SENTINEL_ID_MAX]; /**< ACK: the incident; RECHECK: the profile's name. */
    bool on;                  /**< VOICE */
    uint8_t volume;           /**< VOICE: 60, 80 or 100 */
} app_sentinel_action_t;

/** Passed to every source poll. */
typedef struct {
    int64_t now_ms;       /**< Controller clock. */
    uint32_t poll_ms;     /**< Interval the server asked for (5..300 s, in ms). */
    sentinel_want_t want; /**< The document the shown screen needs (main.lua view_path). */
} app_sentinel_poll_t;

/** A pointer sample from another source than the touch panel (a test host); see `pointer`. */
typedef struct {
    int16_t x, y;
    bool pressed;
} app_sentinel_pointer_t;

/** Data source, polled on the UI loop every tick; must not block. Return true with
 * *out filled when a reply (or failure) is ready; its body stays valid until the
 * next call. The device poller and the Host fixture player implement it. */
typedef bool (*app_sentinel_source_fn)(void *ctx, const app_sentinel_poll_t *poll, sentinel_reply_t *out);

/** Board setup state, polled on the UI loop every tick; must not block. Return true
 * with *out filled when the state could be read (it is applied when it changed);
 * false keeps the last one. The device link and the Host adapter implement it. */
typedef bool (*app_sentinel_setup_fn)(void *ctx, sentinel_setup_status_t *out);

/** Monotonic milliseconds. */
typedef int64_t (*app_sentinel_clock_fn)(void *ctx);

/** Called on the UI loop when a Home control asks for another screen. */
typedef void (*app_sentinel_nav_fn)(void *ctx, const app_sentinel_nav_t *nav);

/** Spoken-alert state, polled on the UI loop every tick; must not block. Return true
 * with *out filled when it could be read (applied when it changed); false keeps the last. */
typedef bool (*app_sentinel_voice_fn)(void *ctx, sentinel_voice_status_t *out);

/** Hand an action to the link, on the UI loop; must not block. The answers to ACK and
 * RECHECK arrive as replies (SENTINEL_DOC_ACK, _RECHECK). Return false if it could not be queued. */
typedef bool (*app_sentinel_action_fn)(void *ctx, const app_sentinel_action_t *action);

/** Pointer samples injected outside GSP's touch path (they bypass its pointer observer), so the
 * column scrolls for them too; polled on the UI loop, must not block. True with *out filled. */
typedef bool (*app_sentinel_pointer_fn)(void *ctx, app_sentinel_pointer_t *out);

typedef struct {
    app_sentinel_clock_fn clock;   /**< Required. */
    void *clock_ctx;
    app_sentinel_source_fn source; /**< Optional; NULL means no data ever arrives. */
    void *source_ctx;
    app_sentinel_nav_fn navigate;  /**< Optional. */
    void *navigate_ctx;
    app_sentinel_setup_fn setup;   /**< Optional; NULL means set up (READY). */
    void *setup_ctx;
    app_sentinel_voice_fn voice;   /**< Optional; NULL: voice_on, never speaking, no takeover. */
    void *voice_ctx;
    app_sentinel_action_fn act;    /**< Optional; NULL: hold to acknowledge fails ("not connected"). */
    void *act_ctx;
    app_sentinel_pointer_fn pointer; /**< Optional: injected pointer samples (scrolling). */
    void *pointer_ctx;
    bool voice_on;                 /**< Spoken alerts enabled, without a voice callback. */
    uint16_t updates_per_tick;     /**< Scene updates per 50 ms tick; 0 = default (40). */
} app_sentinel_config_t;

/** Diagnostic value copy. */
typedef struct {
    sentinel_conn_t conn;      /**< Header pill state at the last refresh. */
    uint32_t replies;          /**< Replies accepted as fresh data. */
    uint32_t failures;         /**< Failed or unreadable replies. */
    uint32_t pending_updates;  /**< Scene properties not yet applied. */
    bool has_nav;              /**< A tap asked for a screen. */
    app_sentinel_nav_t last_nav;
    sentinel_nav_t shown;      /**< The screen shown. */
    int32_t scroll;            /**< Its column's offset (px). */
    bool takeover;             /**< The takeover covers Home. */
    uint32_t actions;          /**< Actions handed to the link. */
    esp_gsp_err_t last_error;  /**< Most recent GSP error, or ESP_GSP_OK. */
} app_sentinel_snapshot_t;

/** Create the console controller for ui; the caller owns *out_handle.
 * ui, config (with clock) and out_handle must be non-NULL; ui must outlive it.
 * Returns ESP_GSP_OK or a GSP error; clears *out_handle on failure. */
esp_gsp_err_t app_sentinel_create(esp_gsp_handle_t ui, const app_sentinel_config_t *config,
                                  app_sentinel_handle_t *out_handle);

/** Report spoken-alert settings and activity without a voice callback; UI loop only. */
esp_gsp_err_t app_sentinel_set_voice(app_sentinel_handle_t handle, bool on, bool speaking);

/** A pointer sample on the UI loop (GSP's pointer observer calls this for the touch panel). */
esp_gsp_err_t app_sentinel_pointer(app_sentinel_handle_t handle, int32_t x, int32_t y, bool pressed);

/** Copy diagnostics; call on the UI loop or after dispatch stops. */
esp_gsp_err_t app_sentinel_read(app_sentinel_handle_t handle, app_sentinel_snapshot_t *out_snapshot);

/** Detach callbacks, stop the tick, release the controller and clear *handle.
 * Quiesce event/timer dispatch first; retains the handle if cleanup fails. */
esp_gsp_err_t app_sentinel_destroy(app_sentinel_handle_t *handle);

#ifdef __cplusplus
}
#endif

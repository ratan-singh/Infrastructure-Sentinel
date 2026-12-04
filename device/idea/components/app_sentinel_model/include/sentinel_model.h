// SPDX-License-Identifier: Apache-2.0
#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

/* Portable Sentinel console model: parses device API replies and derives the
 * Home view state. No UI, RTOS or network code; contracts: ../README.md. */

#define SENTINEL_SCHEMA_VERSION 1   /**< Device payload schema this model reads. */
#define SENTINEL_RING_MAX 24        /**< Ring segments per kind (hosts, services). */
#define SENTINEL_DEFAULT_POLL_S 15  /**< Poll interval until a summary says otherwise. */
#define SENTINEL_DEFAULT_STALE_S 60 /**< Stale window until a summary says otherwise. */
#define SENTINEL_TEXT_MAX 64        /**< View strings incl. NUL; fits GSP text binds. */
#define SENTINEL_ID_MAX 65          /**< Server ids: 1..64 bytes of [A-Za-z0-9_.-] plus NUL. */
#define SENTINEL_SETUP_LINES 4      /**< Guide lines inside the rings while the board is set up. */
#define SENTINEL_VOICE_KEY_MAX 36   /**< A spoken batch's ids, "41,42,43". */
#define SENTINEL_TAKEOVER_LINES 2   /**< Lines of the spoken sentence on the takeover. */
#define SENTINEL_TAKEOVER_LINGER_MS 45000 /**< The takeover stays this long after a critical alert was spoken. */
#define SENTINEL_NOTICE_MS 4000     /**< A footer notice lasts this long (NOTE_MS). */

/** Sentinel's own levels; the board colours by them and never judges. */
typedef enum {
    SENTINEL_LEVEL_NONE = 0, /**< No current data: grey. */
    SENTINEL_LEVEL_OK,
    SENTINEL_LEVEL_WARN,
    SENTINEL_LEVEL_CRIT,
} sentinel_level_t;

/** Board setup and pairing, as the device link reports it (ADR-0023). */
typedef enum {
    SENTINEL_SETUP_READY = 0,      /**< Paired: Home shows Sentinel's data. */
    SENTINEL_SETUP_UNCONFIGURED,   /**< No sentinel_server in Vibe Mode's shared information. */
    SENTINEL_SETUP_SERVER_INVALID, /**< sentinel_server is not http://host[:port]. */
    SENTINEL_SETUP_NEED_CODE,      /**< No token for this server and no unused sentinel_code. */
    SENTINEL_SETUP_NO_WIFI,        /**< No Wi-Fi saved in Vibe Mode. */
    SENTINEL_SETUP_WIFI_JOINING,   /**< Joining the saved Wi-Fi. */
    SENTINEL_SETUP_WIFI_FAILED,    /**< The saved Wi-Fi cannot be joined; retrying. */
    SENTINEL_SETUP_PAIRING,        /**< Exchanging sentinel_code for a token, or waiting to retry. */
    SENTINEL_SETUP_CODE_REJECTED,  /**< Sentinel refused the code (wrong, expired or used). */
    SENTINEL_SETUP_TOKEN_REJECTED, /**< Sentinel refuses the stored token (HTTP 401): pair again. */
    SENTINEL_SETUP_COUNT,
} sentinel_setup_t;

/** Setup status as plain values; text is printable ASCII (cleaned again on use). */
typedef struct {
    sentinel_setup_t state;
    char detail[SENTINEL_TEXT_MAX];  /**< Subject: server host, Wi-Fi reason or "Paired as <name>"; may be "". */
    char problem[SENTINEL_TEXT_MAX]; /**< Why the last try failed, for the footer; may be "". */
    int64_t retry_at_ms;             /**< Next automatic try on the controller's clock; 0 = none. */
    char server[SENTINEL_TEXT_MAX];  /**< sentinel_server as "host[:port]" when valid, else "" (More). */
    char board[SENTINEL_TEXT_MAX];   /**< The board's name from pairing, or "" (More). */
} sentinel_setup_status_t;

/** Connection to Sentinel, from the time since the last good summary (ADR-0007). */
typedef enum {
    SENTINEL_CONN_SETUP = 0, /**< Board being set up: not configured, joining Wi-Fi or pairing. */
    SENTINEL_CONN_WAITING,   /**< No answer yet and no failure yet. */
    SENTINEL_CONN_NO_DATA,   /**< Never had a good summary; the last try failed. */
    SENTINEL_CONN_STALE,     /**< Last good summary is older than the stale window. */
    SENTINEL_CONN_LIVE,
} sentinel_conn_t;

/** Device endpoints the console consumes (main.lua's paths). */
typedef enum {
    SENTINEL_DOC_SUMMARY = 0, /**< GET /api/v1/device/summary */
    SENTINEL_DOC_SYSTEMS,     /**< GET /api/v1/device/systems (Home and Systems) */
    SENTINEL_DOC_VOICE,       /**< GET /api/v1/device/voice */
    SENTINEL_DOC_ACK,         /**< POST /api/v1/device/incidents/{id}/ack (hold to acknowledge); subject: id */
    SENTINEL_DOC_SYSTEM,      /**< GET /api/v1/device/systems/{kind}/{id}; subject: "host/<id>" or "service/<id>" */
    SENTINEL_DOC_INCIDENTS,   /**< GET /api/v1/device/incidents */
    SENTINEL_DOC_INCIDENT,    /**< GET /api/v1/device/incidents/{id}; subject: id */
    SENTINEL_DOC_READINESS,   /**< GET /api/v1/device/readiness (Ready and a profile) */
    SENTINEL_DOC_RECHECK,     /**< POST /api/v1/device/readiness/{name}/run (hold to re-check); subject: name */
    SENTINEL_DOC_COUNT,
} sentinel_doc_t;

#define SENTINEL_SUBJECT_MAX 80 /**< "service/" + an id, or a profile name, plus NUL. */

/** One reply (or failed request) from the transport; borrowed for the call. */
typedef struct {
    sentinel_doc_t doc;
    int http_status;             /**< 200 on success; 0 = no HTTP answer. */
    const char *body;            /**< Reply bytes, need not be NUL-terminated. */
    size_t body_len;             /**< Bytes in body; the server caps replies at 16 KiB. */
    const char *transport_error; /**< Optional reason when http_status is 0. */
    const char *subject;         /**< What a per-item document is about (see sentinel_doc_t), or NULL. */
} sentinel_reply_t;

/** What a Home control opens when tapped. */
typedef enum {
    SENTINEL_TARGET_NONE = 0,
    SENTINEL_TARGET_HOST,
    SENTINEL_TARGET_SERVICE,
} sentinel_target_kind_t;

/** Readouts under the rings, left to right. */
enum { SENTINEL_READOUT_HOSTS = 0, SENTINEL_READOUT_SERVICES, SENTINEL_READOUT_READY, SENTINEL_READOUT_COUNT };

/** Everything the Home screen shows, as plain values (no pointers into the model). */
typedef struct {
    sentinel_conn_t conn;  /**< Header pill. */
    bool live;             /**< Summary is live: colours and the turning arc are on. */
    uint8_t host_count;    /**< Host segments with data, 0..SENTINEL_RING_MAX (0 draws one grey ring). */
    uint8_t service_count; /**< Service segments with data, 0..SENTINEL_RING_MAX. */
    sentinel_level_t host_level[SENTINEL_RING_MAX];    /**< Server order (worst first), grey unless live. */
    sentinel_level_t service_level[SENTINEL_RING_MAX];
    char big[8];                     /**< Healthy systems, or "-". */
    char of_text[SENTINEL_TEXT_MAX]; /**< "OF 18 HEALTHY", "OF 18 - LAST KNOWN" or "". */
    char chip[SENTINEL_TEXT_MAX];    /**< Open incidents or the connection. */
    sentinel_level_t chip_level;
    struct {
        bool visible;                       /**< Name and detail shown. */
        bool leader;                        /**< Leader line and pin shown. */
        sentinel_level_t name_level;        /**< Text colour of the name. */
        sentinel_level_t leader_level;      /**< Line/pin colour; NONE = faint. */
        char name[SENTINEL_TEXT_MAX];       /**< Upper case, cut to fit. */
        char detail[SENTINEL_TEXT_MAX];     /**< The system's reason, cut to fit. */
        sentinel_target_kind_t target_kind; /**< What a tap opens. */
        char target_id[SENTINEL_ID_MAX];
    } callout;
    char voice[SENTINEL_TEXT_MAX]; /**< "OFF", "ON - WAITING", "ON - LISTENING", "SPEAKING". */
    bool voice_on;
    struct {
        char text[16];          /**< "6/7" or "-". */
        sentinel_level_t level; /**< OK uses the normal text colour. */
    } readout[SENTINEL_READOUT_COUNT];
    struct {
        bool visible;                                       /**< The guide replaces the centre count. */
        char title[24];                                     /**< Upper case. */
        char line[SENTINEL_SETUP_LINES][SENTINEL_TEXT_MAX]; /**< At most 20 characters each; "" = blank. */
        bool strong[SENTINEL_SETUP_LINES];                  /**< Accent colour: a setting's name or the server. */
    } setup;
    char footer[SENTINEL_TEXT_MAX];
    sentinel_level_t footer_level; /**< NONE = faint, OK (a done notice), WARN, CRIT. */
    bool footer_muted;             /**< A notice in the muted grey (an action under way); overrides the level. */
    uint16_t open_incidents;       /**< Alerts tab badge; hidden when 0. */
    sentinel_level_t badge_level;  /**< CRIT when any open incident is critical, else WARN. */
} sentinel_home_view_t;

/** The takeover: while a critical alert is spoken, and for SENTINEL_TAKEOVER_LINGER_MS after,
 * the whole screen shows it (sentinel_alert.lua). Plain values. */
typedef struct {
    bool visible;
    bool speaking;                  /**< "SENTINEL IS SPEAKING" and the moving waveform; else "SENTINEL SAID". */
    bool can_ack;                   /**< HOLD TO ACKNOWLEDGE: the alert names an incident and the data is live. */
    bool can_open;                  /**< The subject opens the incident. */
    char state[24];                 /**< "SENTINEL IS SPEAKING" or "SENTINEL SAID". */
    char heading[32];               /**< CRITICAL ALERT, ESCALATED TO CRITICAL, CRITICAL AGAIN or REMINDER - STILL CRITICAL. */
    char subject[SENTINEL_TEXT_MAX];                         /**< Upper case, cut to fit. */
    char caption[SENTINEL_TAKEOVER_LINES][SENTINEL_TEXT_MAX]; /**< The spoken sentence, wrapped; "" = blank. */
    char close[8];                  /**< "LATER" (with HOLD TO ACKNOWLEDGE) or "CLOSE". */
    char key[SENTINEL_VOICE_KEY_MAX];
    char incident[SENTINEL_ID_MAX]; /**< What HOLD TO ACKNOWLEDGE and the subject act on, or "". */
} sentinel_takeover_view_t;

/** Opaque model; single owner, not thread-safe. */
typedef struct sentinel_model sentinel_model_t;

struct sentinel_voice_status; /* sentinel_voice.h */

/** Allocate a model in the WAITING state (set up, no data). NULL on allocation failure. */
sentinel_model_t *sentinel_model_create(void);

/** Free a model; NULL is accepted. */
void sentinel_model_destroy(sentinel_model_t *model);

/** Record the board's setup state (copied, text cleaned); NULL means READY. */
void sentinel_model_set_setup(sentinel_model_t *model, const sentinel_setup_status_t *status);

/** Record the board's voice settings/activity without alerts (no voice state machine). */
void sentinel_model_set_voice(sentinel_model_t *model, bool on, bool speaking);

/** Record the spoken-alert state (copied, text cleaned): Home's VOICE ALERTS and the takeover. */
void sentinel_model_set_voice_status(sentinel_model_t *model, const struct sentinel_voice_status *status);

/** Derive the takeover at now_ms into out (both non-NULL). */
void sentinel_model_takeover(const sentinel_model_t *model, int64_t now_ms, sentinel_takeover_view_t *out);

/** Later, Close, or an action on it: hide the takeover for this batch (a new one shows again). */
void sentinel_model_dismiss(sentinel_model_t *model, const char *key);

/** Hold to acknowledge was sent: "Acknowledging..." until SENTINEL_DOC_ACK answers. */
void sentinel_model_ack_sent(sentinel_model_t *model, int64_t now_ms);

/** Hold to re-check was sent: "Re-checking (up to a minute)..." until SENTINEL_DOC_RECHECK answers. */
void sentinel_model_recheck_sent(sentinel_model_t *model, int64_t now_ms);

/** Is an action (acknowledge, re-check) waiting for its answer? */
bool sentinel_model_action_busy(const sentinel_model_t *model);

/** Show text in the footer for SENTINEL_NOTICE_MS (level NONE = faint; muted = grey). */
void sentinel_model_notice(sentinel_model_t *model, const char *text, sentinel_level_t level, bool muted,
                           int64_t now_ms);

/** Apply one reply or failure at now_ms (monotonic). Returns true when the reply was
 * accepted as fresh data; a failure or unreadable reply is recorded and returns false. */
bool sentinel_model_apply(sentinel_model_t *model, const sentinel_reply_t *reply, int64_t now_ms);

/** Poll interval the server asked for, in ms (5..300 s; default 15 s). */
uint32_t sentinel_model_poll_ms(const sentinel_model_t *model);

/** Derive the Home view at now_ms into out (both non-NULL). */
void sentinel_model_home(const sentinel_model_t *model, int64_t now_ms, sentinel_home_view_t *out);

/** The version shown in the footer ("Updated 6 s ago - v1.0.0"), from sentinel_version.h. */
const char *sentinel_model_version(void);

#ifdef __cplusplus
}
#endif

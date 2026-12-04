// SPDX-License-Identifier: Apache-2.0
#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#include "sentinel_model.h"

#ifdef __cplusplus
extern "C" {
#endif

/* Spoken alerts (Sentinel ADR-0021), a port of sentinel_voice.lua: what to play from
 * GET /device/voice, in which batch, and what to confirm with POST /voice/played.
 * A portable state machine without I/O or clock; the device link drives it (requests,
 * clip downloads, the player) and the Host simulator drives it with a stub player.
 * Single owner, no locks. Contracts: ../README.md#spoken-alerts. */

#define SENTINEL_VOICE_ITEMS 3          /**< GET /device/voice returns at most 3 announcements. */
#define SENTINEL_VOICE_IDS 10           /**< POST /voice/played takes 1..10 ids. */
#define SENTINEL_VOICE_REMEMBERED 64    /**< Ids played on this board: a repeat is confirmed, not replayed. */
#define SENTINEL_VOICE_TEXT_MAX 96      /**< Screen line: 80 characters plus " (+2 more)". */
#define SENTINEL_VOICE_SAID_MAX 201     /**< The spoken sentence: at most 200 characters. */
#define SENTINEL_VOICE_PATH_MAX 96      /**< /api/v1/device/voice/clips/<name>.mp3 */
#define SENTINEL_VOICE_PROBLEM_MAX 104  /**< Why playing or asking failed. */
#define SENTINEL_VOICE_REPORT_MAX 288   /**< POST /voice/played body: at most 263 bytes. */
#define SENTINEL_VOICE_PLAY_TIMEOUT_MS 200000 /**< A batch not finished by then is reported failed. */
#define SENTINEL_VOICE_DEFAULT_ON true  /**< Voice alerts are on until turned off on the board. */
#define SENTINEL_VOICE_DEFAULT_VOLUME 100 /**< As sentinel_voice.lua. */

#define SENTINEL_VOICE_PATH "/api/v1/device/voice"
#define SENTINEL_VOICE_PATH_PLAYED "/api/v1/device/voice/played"
#define SENTINEL_VOICE_PATH_TEST "/api/v1/device/voice/test"

/** Chimes, in rank order: a batch sounds its highest one. */
typedef enum {
    SENTINEL_CHIME_TEST = 1,
    SENTINEL_CHIME_RESOLVED,
    SENTINEL_CHIME_WARNING,
    SENTINEL_CHIME_CRITICAL,
} sentinel_chime_t;

/** What a batch is about: the item with the highest chime (the takeover shows it). */
typedef struct {
    char key[SENTINEL_VOICE_KEY_MAX];   /**< The batch's ids; a new batch has a new key. */
    sentinel_level_t level;             /**< CRIT, WARN, or OK (resolved, test). */
    char text[SENTINEL_VOICE_TEXT_MAX]; /**< Sentinel's screen line, "CRITICAL x (+1 more)". */
    char said[SENTINEL_VOICE_SAID_MAX]; /**< The spoken sentence, or "". */
    char incident[SENTINEL_ID_MAX];     /**< Its incident, or "" (a test). */
} sentinel_voice_alert_t;

/** Spoken alerts as the board shows them; plain values, printable ASCII. */
typedef struct sentinel_voice_status {
    bool on;                       /**< Voice alerts on (kept on the board). */
    uint8_t volume;                /**< 60, 80 or 100 (%). */
    bool speaking;                 /**< A batch is being fetched or played. */
    sentinel_voice_alert_t now;    /**< The batch being spoken (speaking only). */
    bool has_last;                 /**< A batch finished since start. */
    bool last_ok;                  /**< It played completely. */
    int64_t last_at_ms;            /**< When it finished (the driver's clock). */
    sentinel_voice_alert_t last;
    char problem[SENTINEL_VOICE_PROBLEM_MAX]; /**< Why the last voice request failed; "" if it answered. */
} sentinel_voice_status_t;

/** A request the voice state wants sent (before the summary). */
typedef enum {
    SENTINEL_VOICE_REQ_NONE = 0,
    SENTINEL_VOICE_REQ_REPORT, /**< POST SENTINEL_VOICE_PATH_PLAYED with body. */
    SENTINEL_VOICE_REQ_TEST,   /**< POST SENTINEL_VOICE_PATH_TEST. */
    SENTINEL_VOICE_REQ_CLIP,   /**< GET path, into the player's slot. */
} sentinel_voice_req_kind_t;

typedef struct {
    sentinel_voice_req_kind_t kind;
    const char *path; /**< Server path; valid until the next call that changes the state. */
    const char *body; /**< REPORT: the JSON body. */
    uint8_t slot;     /**< CLIP: 0.. in playing order (failed clips leave no gap). */
} sentinel_voice_req_t;

/** A batch ready for the player: chime, then clips 0..clips-1. */
typedef struct {
    uint32_t id;      /**< Echo it in sentinel_voice_played(). */
    sentinel_chime_t chime;
    uint8_t volume;   /**< 60, 80 or 100 (%). */
    bool buzz;        /**< A critical chime: a short vibration first. */
    uint8_t clips;    /**< Clips fetched, 0..SENTINEL_VOICE_ITEMS. */
} sentinel_voice_play_t;

/** The state; embed it, but use only the functions below. */
typedef struct {
    bool on;
    uint8_t volume;
    int64_t next_ms;        /* Next GET /device/voice. */
    int64_t answered_ms;    /* Last answer to it; -1 = none yet. */
    bool test_wanted;
    bool report_pending;
    char report[SENTINEL_VOICE_REPORT_MAX];
    uint8_t phase;          /* Idle, fetching clips, playing. */
    int32_t ids[SENTINEL_VOICE_ITEMS], again[SENTINEL_VOICE_ITEMS];
    uint8_t id_count, again_count;
    char clips[SENTINEL_VOICE_ITEMS][SENTINEL_VOICE_PATH_MAX];
    uint8_t clip_count, clips_asked, clips_ok;
    char fetch_problem[SENTINEL_VOICE_PROBLEM_MAX];
    sentinel_chime_t chime;
    sentinel_voice_alert_t alert;
    uint32_t play_id;
    bool player_busy;       /* The player has not finished play_id (also after a timeout). */
    int64_t started_ms;
    int32_t played[SENTINEL_VOICE_REMEMBERED];
    uint8_t played_count, played_next;
    bool has_last, last_ok;
    int64_t last_at_ms;
    sentinel_voice_alert_t last;
    char problem[SENTINEL_VOICE_PROBLEM_MAX];
} sentinel_voice_t;

/** Start with the board's settings (volume other than 60/80/100: the default). */
void sentinel_voice_init(sentinel_voice_t *voice, bool on, uint8_t volume);

/** Change on/off and volume (60/80/100, else kept). Returns true when a batch was cancelled:
 * stop the player and drop fetched clips. Turning on asks Sentinel at once. */
bool sentinel_voice_set(sentinel_voice_t *voice, bool on, uint8_t volume, int64_t now_ms);

/** Ask Sentinel for a test announcement (the More tab); false while voice is off. */
bool sentinel_voice_test(sentinel_voice_t *voice);

/** The next request to send before the summary (a report, a test, a clip); false if none. */
bool sentinel_voice_next(const sentinel_voice_t *voice, sentinel_voice_req_t *out);

/** How the request from sentinel_voice_next() went: HTTP status (0 = no answer) and why. */
void sentinel_voice_sent(sentinel_voice_t *voice, sentinel_voice_req_kind_t kind, int status, const char *error,
                         int64_t now_ms);

/** Is GET /device/voice due (on, nothing to send or play, interval passed)? */
bool sentinel_voice_poll_due(const sentinel_voice_t *voice, int64_t now_ms);

/** The answer to GET /device/voice (status 0 = none): may start a batch or a confirmation.
 * Asked again after poll_ms, or sooner when Sentinel is still making a clip. */
void sentinel_voice_answer(sentinel_voice_t *voice, int status, const char *body, size_t body_len,
                           const char *error, uint32_t poll_ms, int64_t now_ms);

/** The poll interval changed: a shorter one applies from the last answer. */
void sentinel_voice_set_poll_ms(sentinel_voice_t *voice, uint32_t poll_ms);

/** A batch whose clips are fetched, once: hand it to the player. */
bool sentinel_voice_take_play(sentinel_voice_t *voice, int64_t now_ms, sentinel_voice_play_t *out);

/** The player finished batch id (ok, or why not); queues the confirmation. */
void sentinel_voice_played(sentinel_voice_t *voice, uint32_t id, bool ok, const char *error, int64_t now_ms);

/** Time limits; true when a batch timed out (stop the player). */
bool sentinel_voice_check(sentinel_voice_t *voice, int64_t now_ms);

/** When the driver must step again: now_ms, a deadline, the next poll (when may_poll), or INT64_MAX. */
int64_t sentinel_voice_wake_ms(const sentinel_voice_t *voice, bool may_poll, int64_t now_ms);

/** The state as the board shows it. */
void sentinel_voice_status(const sentinel_voice_t *voice, sentinel_voice_status_t *out);

#ifdef __cplusplus
}
#endif

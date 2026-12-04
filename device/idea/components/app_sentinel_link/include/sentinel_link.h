// SPDX-License-Identifier: Apache-2.0
#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#include "esp_err.h"
#include "sentinel_model.h"
#include "sentinel_pages.h"
#include "sentinel_voice.h"

#ifdef __cplusplus
extern "C" {
#endif

/** The device link to Sentinel: Wi-Fi, pairing, token storage, HTTP polling, spoken
 * alerts and actions, in its own task. Lives until reboot; ownership and threading:
 * ../README.md. */
typedef struct sentinel_link *sentinel_link_handle_t;

/** A batch for the speaker: the chime, then clips 0..clips-1 (MP3 from heap_caps_malloc). */
typedef struct {
    uint32_t id;           /**< Echo it to the done callback. */
    sentinel_chime_t chime;
    uint8_t volume;        /**< 60, 80 or 100 (%). */
    bool buzz;             /**< Vibrate with the chime (critical). */
    uint8_t clips;
    uint8_t *clip[SENTINEL_VOICE_ITEMS];
    size_t clip_len[SENTINEL_VOICE_ITEMS];
} sentinel_link_play_t;

/** The player says a batch ended (any task): played completely, or why not. */
typedef void (*sentinel_link_played_fn)(void *ctx, uint32_t id, bool ok, const char *error);

/** The speaker, supplied by main (app_sentinel_audio). Both calls must not block. */
typedef struct {
    void *ctx;
    /** Start a batch; true: it owns (frees) the clips and calls done once. */
    bool (*play)(void *ctx, const sentinel_link_play_t *play, sentinel_link_played_fn done, void *done_ctx);
    void (*stop)(void *ctx); /**< Stop the sound now; done still follows. */
} sentinel_link_player_t;

typedef struct {
    bool voice_on;        /**< Spoken alerts until the board's own setting says otherwise. */
    uint8_t voice_volume; /**< Likewise: 60, 80 or 100 (%). */
    const sentinel_link_player_t *player; /**< Optional (copied): without it alerts are reported unplayed. */
} sentinel_link_config_t;

/** Read shared information and the stored pairing, start Wi-Fi when needed and the link
 * task. Task context, once, after nvs_flash_init(). ESP_OK, ESP_ERR_INVALID_ARG or
 * ESP_ERR_NO_MEM; nothing is left running on failure. */
esp_err_t sentinel_link_start(const sentinel_link_config_t *config, sentinel_link_handle_t *out_handle);

/** Non-blocking, UI loop only: the next reply for the console controller (true), the body
 * valid until the next call. poll_ms: the controller's poll interval; want: the document the
 * shown screen needs (NULL keeps the last). */
bool sentinel_link_take(sentinel_link_handle_t link, uint32_t poll_ms, const sentinel_want_t *want,
                        sentinel_reply_t *out);

/** Non-blocking, UI loop only: the setup state; false when busy (ask on the next tick). */
bool sentinel_link_status(sentinel_link_handle_t link, sentinel_setup_status_t *out);

/** Non-blocking, UI loop only: the spoken-alert state; false when busy. */
bool sentinel_link_voice(sentinel_link_handle_t link, sentinel_voice_status_t *out);

/** Non-blocking: acknowledge an incident; the answer arrives as SENTINEL_DOC_ACK. False if
 * it could not be queued. */
bool sentinel_link_ack(sentinel_link_handle_t link, const char *incident_id);

/** Non-blocking: voice on/off and volume (60/80/100), kept in this app's NVS namespace. */
bool sentinel_link_set_voice(sentinel_link_handle_t link, bool on, uint8_t volume);

/** Non-blocking: ask Sentinel for a test announcement (while voice is on). */
bool sentinel_link_voice_test(sentinel_link_handle_t link);

/** Non-blocking: re-check a readiness profile now; the answer arrives as SENTINEL_DOC_RECHECK.
 * False if it could not be queued. */
bool sentinel_link_recheck(sentinel_link_handle_t link, const char *name);

/** Non-blocking: ask for the summary now (More: REFRESH). */
bool sentinel_link_refresh(sentinel_link_handle_t link);

#ifdef __cplusplus
}
#endif

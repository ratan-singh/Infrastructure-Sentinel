// SPDX-License-Identifier: Apache-2.0
#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#include "esp_err.h"

#ifdef __cplusplus
extern "C" {
#endif

/** The board's speaker for spoken alerts (Sentinel ADR-0021): a chime, then MP3 clips,
 * played on its own task. One batch at a time; contracts: ../README.md. */
typedef struct sentinel_audio *sentinel_audio_handle_t;

#define SENTINEL_AUDIO_CLIPS 3 /**< Clips in one batch. */

typedef enum {
    SENTINEL_AUDIO_CHIME_TEST = 0,
    SENTINEL_AUDIO_CHIME_RESOLVED,
    SENTINEL_AUDIO_CHIME_WARNING,
    SENTINEL_AUDIO_CHIME_CRITICAL,
} sentinel_audio_chime_t;

/** A batch: the chime, then each clip in order. */
typedef struct {
    uint32_t id;                  /**< Echoed to done. */
    sentinel_audio_chime_t chime;
    uint8_t volume;               /**< Speaker volume, 0..100 (%). */
    bool buzz;                    /**< Vibrate 250 ms with the chime (critical). */
    uint8_t clips;                /**< 0..SENTINEL_AUDIO_CLIPS. */
    uint8_t *clip[SENTINEL_AUDIO_CLIPS]; /**< MP3 bytes from malloc/heap_caps_malloc; taken on success. */
    size_t clip_len[SENTINEL_AUDIO_CLIPS];
} sentinel_audio_batch_t;

/** Called on the audio task when a batch ended: played completely, or why not (ASCII). */
typedef void (*sentinel_audio_done_fn)(void *ctx, uint32_t id, bool ok, const char *error);

/** Start the audio task; the speaker opens on the first batch. Task context, once.
 * ESP_OK, ESP_ERR_INVALID_ARG or ESP_ERR_NO_MEM (nothing left running). */
esp_err_t sentinel_audio_start(sentinel_audio_handle_t *out_handle);

/** Queue a batch without waiting. On true the player owns (and frees) its clips and calls
 * done once; false (busy or bad arguments): the caller keeps them. Any task. */
bool sentinel_audio_play(sentinel_audio_handle_t audio, const sentinel_audio_batch_t *batch,
                         sentinel_audio_done_fn done, void *done_ctx);

/** Stop the batch being played as soon as possible (done still follows). Any task. */
void sentinel_audio_stop(sentinel_audio_handle_t audio);

#ifdef __cplusplus
}
#endif

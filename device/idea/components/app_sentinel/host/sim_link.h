// SPDX-License-Identifier: Apache-2.0
#pragma once

/* Host-only stand-in for the device link's spoken alerts and actions, so that the
 * takeover and hold to acknowledge can be seen in the simulator. It runs the real
 * voice state machine (sentinel_voice.h) on the fixture player's answers: clips
 * "download" at once, a stub player "plays" a batch for speak_ms and confirms it, and
 * reports and acknowledgements are logged ("sentinel_backend: voice ...", "... ack ...")
 * and answered by a scripted Sentinel. Everything else comes from the fixture player. */

#include <stdbool.h>
#include <stdint.h>

#include "app_sentinel.h"
#include "fixture_source.h"

typedef enum {
    SIM_ACK_OK = 0,  /* Sentinel acknowledges after SIM_ACK_DELAY_MS. */
    SIM_ACK_SLOW,    /* No answer while the simulator runs: "Acknowledging...". */
    SIM_ACK_FAIL,    /* Sentinel answers with an error status after SIM_ACK_DELAY_MS. */
} sim_ack_t;

#define SIM_ACK_DELAY_MS 1500

typedef struct sim_link sim_link_t;

typedef int64_t (*sim_clock_fn)(void);

/** Wrap source (borrowed; it must outlive the stand-in). NULL on allocation failure. */
sim_link_t *sim_link_create(fixture_source_t *source, sim_clock_fn clock, bool voice_on, uint32_t speak_ms,
                            sim_ack_t ack, int ack_status);

/** app_sentinel_source_fn: an acknowledgement, what to say, or the fixture player's next reply. */
bool sim_link_poll(void *ctx, const app_sentinel_poll_t *poll, sentinel_reply_t *out);

/** app_sentinel_voice_fn */
bool sim_link_voice(void *ctx, sentinel_voice_status_t *out);

/** app_sentinel_action_fn */
bool sim_link_act(void *ctx, const app_sentinel_action_t *action);

void sim_link_destroy(sim_link_t *link);

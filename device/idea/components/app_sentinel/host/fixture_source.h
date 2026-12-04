// SPDX-License-Identifier: Apache-2.0
#pragma once

/* Host-only data source: answers the console's endpoints from JSON files in a fixture
 * directory (summary.json, systems.json, voice.json, or the saved-reply names
 * device-summary.json, ...; incidents.json, incident-<id>.json, system-<kind>-<id>.json,
 * readiness.json for the screens); a missing file answers 404. The summary and the shown
 * screen's document follow the board's schedule (main.lua schedule()); what to say is
 * asked for by the voice stand-in (sim_link.c) when its state machine wants it. The link
 * can be down from the start (NO DATA) or drop after a while (STALE once the stale window
 * passes). */

#include <stdbool.h>
#include <stdint.h>
#include "app_sentinel.h"

typedef enum {
    FIXTURE_LINK_UP = 0, /* Every request answers from the files. */
    FIXTURE_LINK_DOWN,   /* Every request fails: Sentinel unreachable. */
    FIXTURE_LINK_DROP,   /* Answers until drop_after_ms, then fails. */
} fixture_link_t;

typedef struct fixture_source fixture_source_t;

/** Load the fixture files from dir (voice_file, when set, instead of its voice.json);
 * NULL if nothing can be read or memory runs out. */
fixture_source_t *fixture_source_create(const char *dir, const char *voice_file, fixture_link_t link,
                                        uint32_t drop_after_ms);

/** app_sentinel_source_fn for the summary and the shown screen's document: one reply per call when due. */
bool fixture_source_poll(void *ctx, const app_sentinel_poll_t *poll, sentinel_reply_t *out);

/** Ask for the summary at once (More: REFRESH). */
void fixture_source_refresh(fixture_source_t *source);

/** A document file of the directory (name as in the header), loaded; NULL when missing. Free it. */
char *fixture_source_load(const fixture_source_t *source, const char *name, size_t *out_len);

/** Is the link up at now_ms (not down, not dropped yet)? */
bool fixture_source_up(const fixture_source_t *source, int64_t now_ms);

/** Answer doc now, as the link would (up, down or dropped); the body stays valid. */
void fixture_source_answer(fixture_source_t *source, sentinel_doc_t doc, int64_t now_ms, sentinel_reply_t *out);

void fixture_source_destroy(fixture_source_t *source);

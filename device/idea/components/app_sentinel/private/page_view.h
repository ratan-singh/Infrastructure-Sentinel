// SPDX-License-Identifier: Apache-2.0
#pragma once

/* Private to app_sentinel: binds the screens behind Home (sentinel_pages.h views) to the
 * page layer of the generated scene (ui/gen_pages.py, private/page_scene.h). Like
 * home_view it remembers what the scene shows and sends only differences, at most a
 * budget per flush, whole groups at a time; texts are remembered as hashes and read
 * from the caller's view structs when sent, so those must stay valid (unchanged or
 * re-set) until the next set. Single owner: call only from the UI loop. */

#include <stddef.h>
#include <stdint.h>

#include "esp_gsp.h"
#include "sentinel_pages.h"

typedef struct page_view page_view_t;

/** The screens of the page layer, in the order of PG_SCREEN_VIS. */
typedef enum {
    PAGE_SYSTEMS = 0,
    PAGE_SYSTEM,
    PAGE_INCIDENTS,
    PAGE_INCIDENT,
    PAGE_READINESS,
    PAGE_PROFILE,
    PAGE_SETTINGS,
    PAGE_COUNT,
    PAGE_NONE = PAGE_COUNT, /**< Home: the page layer is hidden. */
} page_t;

page_view_t *page_view_create(esp_gsp_handle_t ui);
void page_view_destroy(page_view_t *view);

/** The chrome shared with Home: heading, layers, tabs, the strip. */
void page_view_set_chrome(page_view_t *view, const sentinel_chrome_view_t *chrome, page_t page);

/** The shown screen's content (only the one matching page in set_chrome is shown). Each
 * returns the height of the screen's column in px. */
int32_t page_view_set_systems(page_view_t *view, const sentinel_systems_view_t *s);
int32_t page_view_set_system(page_view_t *view, const sentinel_system_view_t *s);
int32_t page_view_set_incidents(page_view_t *view, const sentinel_incidents_view_t *s);
int32_t page_view_set_incident(page_view_t *view, const sentinel_incident_view_t *s);
int32_t page_view_set_readiness(page_view_t *view, const sentinel_readiness_view_t *s);
int32_t page_view_set_profile(page_view_t *view, const sentinel_profile_view_t *s);
int32_t page_view_set_settings(page_view_t *view, const sentinel_settings_view_t *s, bool pair_guide);

/** Send up to budget pending updates (see home_view_flush); returns updates still pending. */
size_t page_view_flush(page_view_t *view, size_t budget, esp_gsp_err_t *out_error);

/** Scroll the shown column to offset px (0 = top); sent at once. */
esp_gsp_err_t page_view_scroll(page_view_t *view, int32_t offset);

/** What a tap on the page layer meant (the slot's index where there are several). */
typedef enum {
    PAGE_TAP_NONE = 0,
    PAGE_TAP_STRIP,
    PAGE_TAP_HOST_ROW,
    PAGE_TAP_SERVICE_ROW,
    PAGE_TAP_OPEN_CARD,
    PAGE_TAP_RESOLVED_ROW,
    PAGE_TAP_HOLD_ACK,
    PAGE_TAP_PROFILE_ROW,
    PAGE_TAP_HOLD_RECHECK,
    PAGE_TAP_VOICE_SWITCH,
    PAGE_TAP_VOLUME,
    PAGE_TAP_VOICE_TEST,
    PAGE_TAP_REFRESH,
    PAGE_TAP_PAIR,
} page_tap_kind_t;

typedef struct {
    page_tap_kind_t kind;
    uint8_t index;
} page_tap_t;

/** Decode an event of the page layer; false (and PAGE_TAP_NONE) for any other. */
bool page_view_tap(const esp_gsp_event_t *event, page_tap_t *out);

// SPDX-License-Identifier: Apache-2.0
#pragma once

/* Private to app_sentinel: the setter types of the generated tables in page_scene.h
 * (ui/gen_pages.py). Each table entry is a generated GSP function of the scene. */

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#include "esp_gsp.h"

typedef esp_gsp_err_t (*page_text_fn)(esp_gsp_handle_t, const char *);
typedef esp_gsp_err_t (*page_int_fn)(esp_gsp_handle_t, int32_t);
typedef esp_gsp_err_t (*page_bool_fn)(esp_gsp_handle_t, bool);
typedef esp_gsp_err_t (*page_rgb_fn)(esp_gsp_handle_t, uint32_t);
typedef esp_gsp_err_t (*page_series_fn)(esp_gsp_handle_t, const int32_t *, size_t);
typedef bool (*page_tap_fn)(const esp_gsp_event_t *);

/** A block of a screen's column: its place and whether it shows. */
typedef struct {
    page_int_fn y;
    page_bool_fn visible;
} page_block_t;

/** A status ring's four looks: open ice, open faint, full warn, full crit (one shown). */
typedef struct {
    page_bool_fn look[4];
} page_ring_t;

/** A 270-degree gauge: value (0..100) and its colour, the limit tick, label and detail. */
typedef struct {
    page_int_fn value;
    page_rgb_fn colour;
    page_int_fn tick_value;
    page_int_fn tick_start;
    page_text_fn label;
    page_text_fn sub;
} page_gauge_t;

/** A reason panel: metric or text look, their fills, the bar and the clear mark. */
typedef struct {
    page_bool_fn metric;
    page_bool_fn text;
    page_rgb_fn metric_fill;
    page_rgb_fn text_fill;
    page_int_fn bar_x;
    page_rgb_fn bar_colour;
    page_int_fn mark_x;
    page_bool_fn mark;
} page_reason_t;

/** A segment of a readiness ring: start, length and colour. */
typedef struct {
    page_int_fn start;
    page_int_fn value;
    page_rgb_fn colour;
} page_seg_t;

// SPDX-License-Identifier: Apache-2.0
#pragma once

/* Private to app_sentinel: binds a sentinel_home_view_t and the takeover to the
 * generated Home scene API. It remembers what the scene shows and sends only differences, at
 * most `budget` updates per flush, so a burst never overruns the device's GSP
 * command queue. Single owner: call only from the UI loop. */

#include <stddef.h>
#include "esp_gsp.h"
#include "sentinel_model.h"

typedef struct home_view home_view_t;

/** Allocate the binder for ui; NULL on allocation failure. Sends nothing yet. */
home_view_t *home_view_create(esp_gsp_handle_t ui);

/** Free the binder; NULL is accepted. */
void home_view_destroy(home_view_t *view);

/** Make state the wanted picture; cheap, sends nothing. */
void home_view_set(home_view_t *view, const sentinel_home_view_t *state);

/** Make the takeover (over Home) the wanted picture; cheap, sends nothing. */
void home_view_set_takeover(home_view_t *view, const sentinel_takeover_view_t *takeover);

/** Send up to budget pending updates, whole groups at a time (a ring slot, a set of
 * colour variants), in paint-priority order. Returns updates still pending; the
 * first failure of this flush is stored in *out_error (left alone on success).
 * A failed update stays pending and is retried on a later flush. */
size_t home_view_flush(home_view_t *view, size_t budget, esp_gsp_err_t *out_error);

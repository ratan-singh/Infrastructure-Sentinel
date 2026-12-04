// SPDX-License-Identifier: Apache-2.0
#pragma once

/* Private to app_sentinel_link: the ESP-IDF side effects behind link_ops_t. All of
 * them run on the link task (link_device.c) and never log a code or a token. */

#include "esp_err.h"
#include "link_core.h"

#define LINK_HTTP_TIMEOUT_MS 10000 /* Connect, send and each read (main.lua: 10 s). */

/** One HTTP exchange into buffer (capacity + 1 bytes); resp->body points into it and
 * resp->too_large says the answer was longer than capacity. */
void link_http_request(char *buffer, size_t capacity, const link_request_t *req, link_response_t *resp);

/** Read the pairing record from this app's NVS namespace; missing parts stay empty.
 * Returns ESP_OK (also when nothing is stored) or the NVS error (out is then empty). */
esp_err_t link_store_load(link_store_t *out);

/** Write part of the record (link_save_t) and commit. */
esp_err_t link_store_save(const link_store_t *store, link_save_t what);

/** The board's voice settings; *on and *volume keep their defaults where nothing is stored. */
void link_store_load_voice(bool *on, uint8_t *volume);

/** Keep the voice settings (voice_on, voice_vol) and commit. */
esp_err_t link_store_save_voice(bool on, uint8_t volume);

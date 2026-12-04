// SPDX-License-Identifier: Apache-2.0
#pragma once

#include <stddef.h>
#include <stdint.h>

#include "esp_err.h"

#ifdef __cplusplus
extern "C" {
#endif

/** Application data first in PSRAM, internal RAM only when PSRAM is short (never for
 * DMA or code that runs with the flash cache off). Free with free(). */
void *app_memory_calloc(size_t count, size_t size);

/** Route every cJSON allocation through app_memory_calloc's policy. Call once at start,
 * before anything parses JSON. */
void app_memory_json_in_psram(void);

/** Log one `sentinel_mem` heap line now, labelled with what just started. Task context. */
void app_memory_log(const char *stage);

/** Start the heap watch: a line every period_ms, one at once when a display render fails,
 * and the task table once. ESP_OK, ESP_ERR_INVALID_STATE (started) or ESP_ERR_NO_MEM. */
esp_err_t app_memory_watch_start(uint32_t period_ms);

#ifdef __cplusplus
}
#endif

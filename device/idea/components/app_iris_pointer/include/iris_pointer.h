// SPDX-License-Identifier: Apache-2.0
#pragma once

#include <stdbool.h>
#include <stdint.h>

#include "esp_err.h"
#include "esp_gsp.h"

#ifdef __cplusplus
extern "C" {
#endif

/* A test hook: ESP-Iris's optional `pointer/v1` RPC profile (service 0x1001, method 1)
 * lets a host inject touches into the running app over USB; each sample goes into GSP's
 * input like a real touch (esp_gsp_inject_touch) and is kept for the console's scroll.
 * Device only; contracts: ../README.md. */

/** Register the profile for ui (width x height pixels). Task context, once, after GSP
 * started. ESP_OK, ESP_ERR_INVALID_ARG, ESP_ERR_INVALID_STATE (twice) or Iris's error. */
esp_err_t iris_pointer_start(esp_gsp_handle_t ui, uint16_t width, uint16_t height);

/** The oldest injected sample not taken yet (any task, never blocks); false when none. */
bool iris_pointer_take(int16_t *x, int16_t *y, bool *pressed);

#ifdef __cplusplus
}
#endif

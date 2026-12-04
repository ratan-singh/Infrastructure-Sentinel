// SPDX-License-Identifier: Apache-2.0
/* ESP-Iris pointer/v1 (protocol/spec.md, "Reserved optional RPC service profiles"): a
 * 12-byte little-endian <BBhhHI> sample, phase (0 begin, 1 move, 2 end), reserved 0,
 * x, y in display pixels, reserved 0, sequence; answered with the sample as accepted
 * (coordinates clamped to the display). The sample goes into GSP as a touch would; a
 * copy waits in a small ring for the console's scroll (GSP routes injected samples
 * around its pointer observer). */

#include "iris_pointer.h"

#include <string.h>

#include "esp_gsp_debug.h"
#include "esp_iris.h"
#include "esp_iris_service_profiles.h"
#include "freertos/FreeRTOS.h"

#define RING 32 /* Samples kept for the scroll; the oldest is dropped when full. */

static struct {
    bool started;
    esp_gsp_handle_t ui;
    uint16_t width, height;
    portMUX_TYPE lock;
    struct {
        int16_t x, y;
        bool pressed;
    } ring[RING];
    unsigned head, count;
} s_pointer = {.lock = portMUX_INITIALIZER_UNLOCKED};

static int16_t read_i16(const uint8_t *p)
{
    return (int16_t)((uint16_t)p[0] | ((uint16_t)p[1] << 8));
}

static void write_i16(uint8_t *p, int16_t value)
{
    p[0] = (uint8_t)value;
    p[1] = (uint8_t)((uint16_t)value >> 8);
}

static int16_t clamp(int16_t value, uint16_t size)
{
    return value < 0 ? 0 : value >= (int16_t)size ? (int16_t)(size - 1) : value;
}

static esp_err_t on_pointer(const esp_iris_rpc_request_t *request, uint8_t *response, size_t capacity,
                            size_t *response_size, void *ctx)
{
    (void)ctx;
    if (request == NULL || request->payload == NULL || request->payload_size != ESP_IRIS_POINTER_MESSAGE_SIZE ||
            response == NULL || capacity < ESP_IRIS_POINTER_MESSAGE_SIZE || response_size == NULL ||
            request->payload[0] > 2) {
        return ESP_ERR_INVALID_SIZE;
    }
    const int16_t x = clamp(read_i16(request->payload + 2), s_pointer.width);
    const int16_t y = clamp(read_i16(request->payload + 4), s_pointer.height);
    const bool pressed = request->payload[0] != 2;
    const esp_gsp_err_t err = esp_gsp_inject_touch(s_pointer.ui, x, y, pressed);
    if (err != ESP_GSP_OK) {
        return ESP_FAIL;
    }
    portENTER_CRITICAL(&s_pointer.lock);
    if (s_pointer.count == RING) {
        s_pointer.head = (s_pointer.head + 1) % RING;
        s_pointer.count--;
    }
    const unsigned at = (s_pointer.head + s_pointer.count++) % RING;
    s_pointer.ring[at].x = x;
    s_pointer.ring[at].y = y;
    s_pointer.ring[at].pressed = pressed;
    portEXIT_CRITICAL(&s_pointer.lock);
    memcpy(response, request->payload, ESP_IRIS_POINTER_MESSAGE_SIZE);
    write_i16(response + 2, x);
    write_i16(response + 4, y);
    *response_size = ESP_IRIS_POINTER_MESSAGE_SIZE;
    return ESP_OK;
}

esp_err_t iris_pointer_start(esp_gsp_handle_t ui, uint16_t width, uint16_t height)
{
    if (ui == NULL || width == 0 || height == 0 || width > INT16_MAX || height > INT16_MAX) {
        return ESP_ERR_INVALID_ARG;
    }
    if (s_pointer.started) {
        return ESP_ERR_INVALID_STATE;
    }
    s_pointer.ui = ui;
    s_pointer.width = width;
    s_pointer.height = height;
    const esp_err_t err = esp_iris_rpc_register(ESP_IRIS_POINTER_SERVICE_ID, ESP_IRIS_POINTER_METHOD_ID, on_pointer,
                                                NULL);
    s_pointer.started = err == ESP_OK;
    return err;
}

bool iris_pointer_take(int16_t *x, int16_t *y, bool *pressed)
{
    if (x == NULL || y == NULL || pressed == NULL) {
        return false;
    }
    bool got = false;
    portENTER_CRITICAL(&s_pointer.lock);
    if (s_pointer.count > 0) {
        *x = s_pointer.ring[s_pointer.head].x;
        *y = s_pointer.ring[s_pointer.head].y;
        *pressed = s_pointer.ring[s_pointer.head].pressed;
        s_pointer.head = (s_pointer.head + 1) % RING;
        s_pointer.count--;
        got = true;
    }
    portEXIT_CRITICAL(&s_pointer.lock);
    return got;
}

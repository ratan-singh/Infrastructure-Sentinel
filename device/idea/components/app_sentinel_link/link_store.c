// SPDX-License-Identifier: Apache-2.0
/* The pairing record in this application's own NVS namespace ("sentinel" in the
 * default "nvs" partition), never in Vibe Mode's shared information: a token there
 * would be readable by every IDEA on the board (ADR-0023). Only fingerprints of
 * pairing codes are kept, never a code. Nothing here logs a value. */

#include <string.h>

#include "esp_log.h"
#include "link_device.h"
#include "nvs.h"

#define NAMESPACE "sentinel"
#define KEY_TOKEN "token"
#define KEY_TOKEN_ID "token_id"
#define KEY_SERVER "server"
#define KEY_NAME "name"
#define KEY_USED_FP "used_fp"
#define KEY_REJECTED_FP "bad_fp"
#define KEY_VOICE_ON "voice_on"
#define KEY_VOICE_VOLUME "voice_vol"

static const char *TAG = "sentinel_store";

static bool get_str(nvs_handle_t nvs, const char *key, char *out, size_t size)
{
    size_t len = size;
    if (nvs_get_str(nvs, key, out, &len) != ESP_OK) {
        link_zeroize(out, size);
        return false;
    }
    return true;
}

static bool get_fp(nvs_handle_t nvs, const char *key, uint8_t *out)
{
    size_t len = LINK_FP_LEN;
    if (nvs_get_blob(nvs, key, out, &len) != ESP_OK || len != LINK_FP_LEN) {
        memset(out, 0, LINK_FP_LEN);
        return false;
    }
    return true;
}

esp_err_t link_store_load(link_store_t *out)
{
    memset(out, 0, sizeof(*out));
    nvs_handle_t nvs;
    esp_err_t err = nvs_open_from_partition(NVS_DEFAULT_PART_NAME, NAMESPACE, NVS_READONLY, &nvs);
    if (err == ESP_ERR_NVS_NOT_FOUND) {
        return ESP_OK; /* Never paired. */
    }
    if (err != ESP_OK) {
        return err;
    }
    /* A token counts only with the server it belongs to, and only in a shape we send. */
    out->has_token = get_str(nvs, KEY_TOKEN, out->token, sizeof(out->token)) &&
                     get_str(nvs, KEY_SERVER, out->server, sizeof(out->server)) &&
                     link_token_valid(out->token) && out->server[0] != '\0';
    if (!out->has_token) {
        link_zeroize(out->token, sizeof(out->token));
    }
    (void)get_str(nvs, KEY_TOKEN_ID, out->token_id, sizeof(out->token_id));
    (void)get_str(nvs, KEY_NAME, out->name, sizeof(out->name));
    out->has_used_fp = get_fp(nvs, KEY_USED_FP, out->used_fp);
    out->has_rejected_fp = get_fp(nvs, KEY_REJECTED_FP, out->rejected_fp);
    nvs_close(nvs);
    return ESP_OK;
}

esp_err_t link_store_save(const link_store_t *store, link_save_t what)
{
    nvs_handle_t nvs;
    esp_err_t err = nvs_open_from_partition(NVS_DEFAULT_PART_NAME, NAMESPACE, NVS_READWRITE, &nvs);
    if (err != ESP_OK) {
        return err;
    }
    if (what == LINK_SAVE_PAIRED) {
        /* The server first: a token is only used with the server stored beside it. */
        err = nvs_set_str(nvs, KEY_SERVER, store->server);
        if (err == ESP_OK) {
            err = nvs_set_str(nvs, KEY_TOKEN, store->token);
        }
        if (err == ESP_OK) {
            err = nvs_set_str(nvs, KEY_TOKEN_ID, store->token_id);
        }
        if (err == ESP_OK) {
            err = nvs_set_str(nvs, KEY_NAME, store->name);
        }
        if (err == ESP_OK) {
            err = nvs_set_blob(nvs, KEY_USED_FP, store->used_fp, LINK_FP_LEN);
        }
    } else {
        err = nvs_set_blob(nvs, KEY_REJECTED_FP, store->rejected_fp, LINK_FP_LEN);
    }
    if (err == ESP_OK) {
        err = nvs_commit(nvs);
    }
    nvs_close(nvs);
    if (err != ESP_OK) {
        ESP_LOGW(TAG, "Could not save the pairing record (%s)", esp_err_to_name(err));
    }
    return err;
}

void link_store_load_voice(bool *on, uint8_t *volume)
{
    nvs_handle_t nvs;
    if (nvs_open_from_partition(NVS_DEFAULT_PART_NAME, NAMESPACE, NVS_READONLY, &nvs) != ESP_OK) {
        return; /* Never set: the defaults. */
    }
    uint8_t value = 0;
    if (nvs_get_u8(nvs, KEY_VOICE_ON, &value) == ESP_OK) {
        *on = value != 0;
    }
    if (nvs_get_u8(nvs, KEY_VOICE_VOLUME, &value) == ESP_OK && (value == 60 || value == 80 || value == 100)) {
        *volume = value;
    }
    nvs_close(nvs);
}

esp_err_t link_store_save_voice(bool on, uint8_t volume)
{
    nvs_handle_t nvs;
    esp_err_t err = nvs_open_from_partition(NVS_DEFAULT_PART_NAME, NAMESPACE, NVS_READWRITE, &nvs);
    if (err != ESP_OK) {
        return err;
    }
    err = nvs_set_u8(nvs, KEY_VOICE_ON, on ? 1 : 0);
    if (err == ESP_OK) {
        err = nvs_set_u8(nvs, KEY_VOICE_VOLUME, volume);
    }
    if (err == ESP_OK) {
        err = nvs_commit(nvs);
    }
    nvs_close(nvs);
    if (err != ESP_OK) {
        ESP_LOGW(TAG, "Could not save the voice settings (%s)", esp_err_to_name(err));
    }
    return err;
}

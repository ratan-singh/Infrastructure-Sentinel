// SPDX-License-Identifier: Apache-2.0
/* The HTTP transport: one esp_http_client exchange per request, bounded in time
 * (LINK_HTTP_TIMEOUT_MS per step) and size (LINK_BODY_MAX, LINK_CLIP_MAX for a clip), no redirects (a token
 * must not follow a Location elsewhere), Retry-After captured from the headers.
 * Plain http:// on the LAN (Sentinel ADR-0004). Never logs headers or bodies. */

#include <errno.h>
#include <stdio.h>
#include <string.h>
#include <strings.h>

#include "esp_http_client.h"
#include "esp_log.h"
#include "link_device.h"
#include "sentinel_model.h"

#define TX_BUFFER 1024 /* Request line and headers (the token is 48 characters). */
#define RX_BUFFER 2048 /* Response header lines. */
#define AUTH_MAX (sizeof("Bearer ") + LINK_TOKEN_MAX)

static const char *TAG = "sentinel_http";

typedef struct {
    link_response_t *resp;
} http_ctx_t;

static esp_err_t on_event(esp_http_client_event_t *event)
{
    if (event->event_id == HTTP_EVENT_ON_HEADER && event->header_key != NULL &&
            strcasecmp(event->header_key, "Retry-After") == 0) {
        http_ctx_t *ctx = event->user_data;
        ctx->resp->retry_after_s = link_parse_retry_after(event->header_value);
    }
    return ESP_OK;
}

/* Why there was no answer, in a few words for "Cannot reach Sentinel: ...". */
static void describe(link_response_t *resp, esp_err_t err, int sock_errno)
{
    const char *why;
    switch (sock_errno) {
    case ECONNREFUSED:
        why = "connection refused";
        break;
    case EHOSTUNREACH:
    case ENETUNREACH:
        why = "host unreachable";
        break;
    case ETIMEDOUT:
    case EAGAIN:
        why = "timed out";
        break;
    case ECONNRESET:
        why = "connection reset";
        break;
    default:
        why = err == ESP_ERR_HTTP_EAGAIN || err == ESP_ERR_HTTP_READ_TIMEOUT || err == ESP_ERR_HTTP_CONNECTING
              ? "timed out"
              : err == ESP_ERR_HTTP_CONNECT ? "cannot connect (address or name?)"
              : err == ESP_ERR_HTTP_CONNECTION_CLOSED ? "connection closed"
              : err == ESP_ERR_NO_MEM ? "out of memory" : "no answer";
        break;
    }
    snprintf(resp->error, sizeof(resp->error), "%s", why);
}

static esp_err_t set_headers(esp_http_client_handle_t client, const link_request_t *req)
{
    char agent[40];
    snprintf(agent, sizeof(agent), "sentinel-console/%s", sentinel_model_version());
    esp_err_t err = esp_http_client_set_header(client, "Accept", "application/json");
    if (err == ESP_OK) {
        err = esp_http_client_set_header(client, "User-Agent", agent);
    }
    if (err == ESP_OK && req->post) {
        err = esp_http_client_set_header(client, "Content-Type", "application/json");
    }
    if (err == ESP_OK && req->bearer != NULL) {
        char auth[AUTH_MAX];
        snprintf(auth, sizeof(auth), "Bearer %s", req->bearer);
        err = esp_http_client_set_header(client, "Authorization", auth);
        link_zeroize(auth, sizeof(auth));
    }
    return err;
}

/* Read the body; false on a broken or timed-out read (status then means nothing). */
static bool read_body(esp_http_client_handle_t client, char *buffer, size_t capacity, link_response_t *resp)
{
    size_t got = 0;
    for (;;) {
        const int n = esp_http_client_read(client, buffer + got, (int)(capacity + 1 - got));
        if (n == 0) {
            break;
        }
        if (n < 0) {
            describe(resp, n == -ESP_ERR_HTTP_EAGAIN ? ESP_ERR_HTTP_EAGAIN : ESP_FAIL,
                     esp_http_client_get_errno(client));
            return false;
        }
        got += (size_t)n;
        if (got > capacity) {
            resp->too_large = true; /* The server caps device replies at 16 KiB, clips here: not ours. */
            got = capacity;
            break;
        }
    }
    buffer[got] = '\0';
    resp->body_len = got;
    return true;
}

void link_http_request(char *buffer, size_t capacity, const link_request_t *req, link_response_t *resp)
{
    *resp = (link_response_t) {
        .body = buffer, .retry_after_s = -1
    };
    buffer[0] = '\0';
    http_ctx_t ctx = {.resp = resp};
    const esp_http_client_config_t config = {
        .url = req->url,
        .method = req->post ? HTTP_METHOD_POST : HTTP_METHOD_GET,
        .timeout_ms = req->timeout_ms != 0 ? (int)req->timeout_ms : LINK_HTTP_TIMEOUT_MS,
        .disable_auto_redirect = true,
        .event_handler = on_event,
        .user_data = &ctx,
        .buffer_size = RX_BUFFER,
        .buffer_size_tx = TX_BUFFER,
    };
    esp_http_client_handle_t client = esp_http_client_init(&config);
    if (client == NULL) {
        describe(resp, ESP_ERR_NO_MEM, 0);
        return;
    }
    esp_err_t err = set_headers(client, req);
    if (err == ESP_OK) {
        err = esp_http_client_open(client, req->post ? (int)req->body_len : 0);
    }
    if (err != ESP_OK) {
        describe(resp, err, esp_http_client_get_errno(client));
    } else if (req->post && req->body_len > 0 &&
               esp_http_client_write(client, req->body, (int)req->body_len) != (int)req->body_len) {
        describe(resp, ESP_ERR_HTTP_WRITE_DATA, esp_http_client_get_errno(client));
    } else {
        const int64_t length = esp_http_client_fetch_headers(client);
        if (length < 0) {
            describe(resp, length == -ESP_ERR_HTTP_EAGAIN ? ESP_ERR_HTTP_EAGAIN : ESP_ERR_HTTP_FETCH_HEADER,
                     esp_http_client_get_errno(client));
        } else {
            const int status = esp_http_client_get_status_code(client);
            if (read_body(client, buffer, capacity, resp)) {
                resp->status = status;
            }
        }
    }
    if (resp->status == 0) {
        ESP_LOGD(TAG, "no answer: %s", resp->error);
    }
    esp_http_client_close(client);
    esp_http_client_cleanup(client);
}

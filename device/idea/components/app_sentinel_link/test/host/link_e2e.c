// SPDX-License-Identifier: Apache-2.0
/* End-to-end check of the link core against a real Sentinel server on this computer
 * (not run by ctest). The core runs as on the board, with a plain-socket HTTP/1.1
 * client instead of esp_http_client, Wi-Fi that is always up, a file instead of NVS
 * and the real model; it prints the setup states, the requests' answers and Home's
 * header at the end. Only for a throwaway server you started (see ../../README.md):
 *
 *   link_e2e http://127.0.0.1:18710 ABCD-EFGH state.bin [seconds]
 *
 * Spoken alerts use a stub player (it "plays" a batch for E2E_SPEAK_MS, default 1500,
 * and confirms it). E2E_VOICE_TEST=1 asks Sentinel for a test announcement once
 * polling; E2E_ACK=<incident id> holds to acknowledge it after the first summary.
 * Never prints the code or the token. */

#include <netdb.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <strings.h>
#include <sys/socket.h>
#include <sys/time.h>
#include <time.h>
#include <unistd.h>

#include "link_core.h"
#include "sentinel_model.h"

#define IO_TIMEOUT_S 10
#define RAW_MAX (8192 + LINK_CLIP_MAX + 1)

static struct {
    const char *state_path;
    char raw[RAW_MAX + 1];
    sentinel_model_t *model;
    link_core_t *core;
    int64_t speak_ms;
    bool playing;
    uint32_t play_id;
    int64_t play_end_ms;
} e2e;

static int64_t now_ms(void)
{
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (int64_t)ts.tv_sec * 1000 + ts.tv_nsec / 1000000;
}

/* http://host[:port]/path into its parts; the core built the URL, so it is well formed. */
static bool split_url(const char *url, char *host, size_t host_size, char *port, size_t port_size, const char **path)
{
    if (strncmp(url, "http://", 7) != 0) {
        return false;
    }
    const char *h = url + 7;
    *path = strchr(h, '/');
    const char *colon = memchr(h, ':', (size_t)(*path - h));
    const size_t hl = (size_t)((colon != NULL ? colon : *path) - h);
    snprintf(host, host_size, "%.*s", (int)hl, h);
    snprintf(port, port_size, "%.*s", colon != NULL ? (int)(*path - colon - 1) : 2, colon != NULL ? colon + 1 : "80");
    return *path != NULL;
}

static int connect_to(const char *host, const char *port)
{
    struct addrinfo hints = {.ai_socktype = SOCK_STREAM};
    struct addrinfo *list = NULL;
    if (getaddrinfo(host, port, &hints, &list) != 0) {
        return -1;
    }
    int fd = -1;
    for (struct addrinfo *a = list; a != NULL && fd < 0; a = a->ai_next) {
        fd = socket(a->ai_family, a->ai_socktype, a->ai_protocol);
        const struct timeval tv = {.tv_sec = IO_TIMEOUT_S};
        if (fd >= 0) {
            setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &tv, sizeof(tv));
            setsockopt(fd, SOL_SOCKET, SO_SNDTIMEO, &tv, sizeof(tv));
            if (connect(fd, a->ai_addr, a->ai_addrlen) != 0) {
                close(fd);
                fd = -1;
            }
        }
    }
    freeaddrinfo(list);
    return fd;
}

static void http(void *ctx, const link_request_t *req, link_response_t *resp)
{
    (void)ctx;
    char host[256], port[8], head[1024];
    const char *path = NULL;
    if (!split_url(req->url, host, sizeof(host), port, sizeof(port), &path)) {
        snprintf(resp->error, sizeof(resp->error), "bad url");
        return;
    }
    const int fd = connect_to(host, port);
    if (fd < 0) {
        snprintf(resp->error, sizeof(resp->error), "cannot connect");
        return;
    }
    int n = snprintf(head, sizeof(head),
                     "%s %s HTTP/1.1\r\nHost: %s:%s\r\nConnection: close\r\nAccept: application/json\r\n"
                     "User-Agent: sentinel-console-e2e\r\n",
                     req->post ? "POST" : "GET", path, host, port);
    if (req->bearer != NULL) {
        n += snprintf(head + n, sizeof(head) - (size_t)n, "Authorization: Bearer %s\r\n", req->bearer);
    }
    if (req->post) {
        n += snprintf(head + n, sizeof(head) - (size_t)n, "Content-Type: application/json\r\nContent-Length: %zu\r\n",
                      req->body_len);
    }
    n += snprintf(head + n, sizeof(head) - (size_t)n, "\r\n");
    const bool sent = send(fd, head, (size_t)n, 0) == n &&
                      (req->body_len == 0 || send(fd, req->body, req->body_len, 0) == (ssize_t)req->body_len);
    link_zeroize(head, sizeof(head));
    size_t got = 0;
    ssize_t r = 0;
    while (sent && got < RAW_MAX && (r = recv(fd, e2e.raw + got, RAW_MAX - got, 0)) > 0) {
        got += (size_t)r;
    }
    close(fd);
    e2e.raw[got] = '\0';
    char *body = strstr(e2e.raw, "\r\n\r\n");
    if (!sent || r < 0 || body == NULL || sscanf(e2e.raw, "HTTP/1.%*d %d", &resp->status) != 1) {
        resp->status = 0;
        snprintf(resp->error, sizeof(resp->error), "%s", sent ? "timed out" : "send failed");
        return;
    }
    *body = '\0';
    body += 4;
    for (char *line = strstr(e2e.raw, "\r\n"); line != NULL; line = strstr(line + 2, "\r\n")) {
        if (strncasecmp(line + 2, "Retry-After:", 12) == 0) {
            char value[32];
            snprintf(value, sizeof(value), "%.*s", (int)strcspn(line + 14, "\r"), line + 14);
            resp->retry_after_s = link_parse_retry_after(value);
        }
    }
    resp->body = body;
    resp->body_len = got - (size_t)(body - e2e.raw);
    const size_t cap = strstr(path, "/voice/clips/") != NULL ? LINK_CLIP_MAX : LINK_BODY_MAX;
    resp->too_large = resp->body_len > cap;
    resp->body_len = resp->too_large ? cap : resp->body_len;
    /* A clip's name is its credential: shown cut, like Sentinel's access log. */
    const bool clip = strstr(path, "/voice/clips/") != NULL;
    printf("  %-4s %-28s -> HTTP %d%s\n", req->post ? "POST" : "GET", clip ? "/api/v1/device/voice/clips/***" : path,
           resp->status, resp->retry_after_s >= 0 ? " (Retry-After)" : "");
    if (req->post && strstr(path, "/voice/played") != NULL) {
        printf("       body %.*s\n", (int)req->body_len, req->body);
    }
}

/* The stub player: clips "downloaded" (sizes printed), a batch "played" for speak_ms. */
static void fetch_clip(void *ctx, const link_request_t *req, uint8_t slot, link_response_t *resp)
{
    http(ctx, req, resp);
    printf("       clip %u: %zu bytes%s\n", (unsigned)slot, resp->body_len, resp->too_large ? " (too large)" : "");
    resp->body = NULL;
}

static bool play(void *ctx, const sentinel_voice_play_t *batch)
{
    (void)ctx;
    static const char *const CHIMES[] = {"?", "test", "resolved", "warning", "critical"};
    printf("  play batch %u: chime %s, %u clip(s), volume %u%s\n", (unsigned)batch->id,
           CHIMES[batch->chime <= SENTINEL_CHIME_CRITICAL ? batch->chime : 0], (unsigned)batch->clips,
           (unsigned)batch->volume, batch->buzz ? ", buzz" : "");
    e2e.playing = true;
    e2e.play_id = batch->id;
    e2e.play_end_ms = now_ms() + e2e.speak_ms;
    return true;
}

static bool save(void *ctx, const link_store_t *store, link_save_t what)
{
    (void)ctx;
    FILE *f = fopen(e2e.state_path, "wb");
    const bool ok = f != NULL && fwrite(store, sizeof(*store), 1, f) == 1;
    if (f != NULL) {
        fclose(f);
    }
    printf("  saved %s\n", what == LINK_SAVE_PAIRED ? "the pairing (token, server, name, code print)" : "the refused code's print");
    return ok;
}

static void publish(void *ctx, const sentinel_reply_t *reply)
{
    (void)ctx;
    sentinel_model_apply(e2e.model, reply, now_ms());
}

static void wifi_connect(void *ctx)
{
    (void)ctx;
    link_core_wifi_event(e2e.core, LINK_WIFI_GOT_IP, LINK_WIFI_REASON_NONE, now_ms()); /* Always up. */
}

static void fingerprint(const char *code, uint8_t *fp)
{
    memset(fp, 0, LINK_FP_LEN); /* Not SHA-256 (the board uses PSA); stable across runs. */
    for (size_t i = 0; code[i] != '\0'; ++i) {
        fp[i % LINK_FP_LEN] = (uint8_t)(fp[i % LINK_FP_LEN] * 31U + (uint8_t)code[i] + 1U);
    }
}

static const char *const STATES[SENTINEL_SETUP_COUNT] = {
    "READY", "UNCONFIGURED", "SERVER_INVALID", "NEED_CODE", "NO_WIFI", "WIFI_JOINING",
    "WIFI_FAILED", "PAIRING", "CODE_REJECTED", "TOKEN_REJECTED",
};

int main(int argc, char **argv)
{
    if (argc < 4) {
        fprintf(stderr, "usage: %s SERVER CODE STATE_FILE [SECONDS]\n", argv[0]);
        return 2;
    }
    static link_core_t core;
    static link_settings_t settings;
    static link_store_t store;
    e2e.state_path = argv[3];
    e2e.core = &core;
    e2e.model = sentinel_model_create();
    const int64_t run_ms = (argc > 4 ? atoi(argv[4]) : 3) * 1000LL;

    settings.server_cfg = LINK_CFG_SET;
    snprintf(settings.server, sizeof(settings.server), "%s", argv[1]);
    settings.code_state = argv[2][0] != '\0' ? link_code_normalize(argv[2], settings.code) : LINK_CODE_MISSING;
    if (settings.code_state == LINK_CODE_OK) {
        fingerprint(settings.code, settings.code_fp);
    }
    settings.wifi_saved = true;
    settings.voice_on = true;
    FILE *f = fopen(e2e.state_path, "rb");
    if (f != NULL) {
        if (fread(&store, sizeof(store), 1, f) != 1) {
            memset(&store, 0, sizeof(store));
        }
        fclose(f);
    }
    const link_ops_t ops = {.http = http, .save = save, .publish = publish, .wifi_connect = wifi_connect,
                            .fetch_clip = fetch_clip, .play = play
                           };
    const char *speak = getenv("E2E_SPEAK_MS");
    e2e.speak_ms = speak != NULL ? atoi(speak) : 1500;
    const char *test = getenv("E2E_VOICE_TEST");
    bool test_wanted = test != NULL && test[0] == '1';
    const char *ack_id = getenv("E2E_ACK");
    bool ack_wanted = ack_id != NULL && ack_id[0] != '\0';
    link_core_init(&core, &ops, &settings, &store, now_ms());
    link_zeroize(&settings, sizeof(settings));
    link_zeroize(&store, sizeof(store));
    link_core_wifi_event(&core, LINK_WIFI_STARTED, LINK_WIFI_REASON_NONE, now_ms());

    sentinel_setup_t shown = SENTINEL_SETUP_COUNT;
    const int64_t end = now_ms() + run_ms;
    for (int64_t t = now_ms(); t < end; t = now_ms()) {
        sentinel_setup_status_t st;
        link_core_status(&core, &st);
        if (st.state != shown) {
            printf("state %s%s%s%s%s\n", STATES[st.state], st.detail[0] ? " | " : "", st.detail,
                   st.problem[0] ? " | " : "", st.problem);
            shown = st.state;
        }
        link_core_set_poll_ms(&core, sentinel_model_poll_ms(e2e.model));
        if (e2e.playing && t >= e2e.play_end_ms) {
            e2e.playing = false;
            printf("  played batch %u\n", (unsigned)e2e.play_id);
            link_core_played(&core, e2e.play_id, true, NULL, t);
        }
        if (test_wanted && core.mode == LINK_MODE_POLL && core.summary_ok) {
            test_wanted = !link_core_voice_test(&core);
        }
        if (ack_wanted && core.mode == LINK_MODE_POLL && core.summary_ok) {
            ack_wanted = false;
            printf("  hold to acknowledge %s\n", ack_id);
            sentinel_model_ack_sent(e2e.model, t);
            (void)link_core_ack(&core, ack_id, t);
        }
        int64_t next = link_core_step(&core, t);
        next = e2e.playing && e2e.play_end_ms < next ? e2e.play_end_ms : next;
        const int64_t wait = next < end ? next - now_ms() : end - now_ms();
        if (wait > 0) {
            usleep((useconds_t)(wait > 200 ? 200 : wait) * 1000);
        }
    }
    sentinel_setup_status_t st;
    link_core_status(&core, &st);
    sentinel_model_set_setup(e2e.model, &st);
    sentinel_home_view_t v;
    sentinel_model_home(e2e.model, now_ms(), &v);
    static const char *const CONN[] = {"SETUP", "WAITING", "NO DATA", "STALE", "LIVE"};
    printf("final %s%s%s | Home %s, chip \"%s\", voice \"%s\", footer \"%s\"\n", STATES[st.state],
           st.detail[0] ? " | " : "", st.detail, CONN[v.conn], v.chip, v.voice, v.footer);
    sentinel_voice_status_t vs;
    link_core_voice_status(&core, &vs);
    if (vs.has_last) {
        printf("last spoken %s: \"%s\" (%s)\n", vs.last.key, vs.last.text, vs.last_ok ? "played" : "not played");
    }
    if (st.retry_at_ms > 0) {
        printf("retry in %lld s\n", (long long)((st.retry_at_ms - now_ms() + 999) / 1000));
    }
    link_core_deinit(&core);
    sentinel_model_destroy(e2e.model);
    return 0;
}

// SPDX-License-Identifier: Apache-2.0
/* Host tests for the link core: settings checks, the pairing and polling state
 * machine against a scripted fake server, Wi-Fi backoff, and staleness end to end
 * with the real model. Time is a fake millisecond clock; nothing touches a network. */

#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#if defined(__APPLE__)
#include <malloc/malloc.h>
#elif defined(__GLIBC__)
#include <malloc.h>
#endif

#include "cJSON.h"
#include "link_core.h"
#include "sentinel_model.h"

static int failures;

#define CHECK(cond)                                                                  \
    do {                                                                             \
        if (!(cond)) {                                                               \
            fprintf(stderr, "%s:%d: CHECK failed: %s\n", __FILE__, __LINE__, #cond); \
            failures++;                                                              \
        }                                                                            \
    } while (0)

#define CHECK_STR(actual, expected)                                                                 \
    do {                                                                                            \
        if (strcmp((actual), (expected)) != 0) {                                                    \
            fprintf(stderr, "%s:%d: \"%s\" != \"%s\"\n", __FILE__, __LINE__, (actual), (expected)); \
            failures++;                                                                             \
        }                                                                                           \
    } while (0)

#define SERVER "http://10.0.0.5:8710"
/* Made-up values in the server's formats: not credentials. */
#define TOKEN "sntl_AbCdEfGhIjKlMnOpQrStUvWxYz0123456789-_abcd" // pragma: allowlist secret
#define OLD_TOKEN "sntl_old0000000000000000000000000000000000000000"
#define PAIR_REPLY "{\"token\":\"" TOKEN "\",\"token_id\":\"tok_1a2b\",\"name\":\"lab-board\"}"
#define SUMMARY_OK "{\"v\":1,\"poll_after_s\":15,\"stale_after_s\":60}"

/* The fake board: a scripted server, a clock, a store and a record of everything. */

typedef struct {
    int status;
    const char *body;
    int32_t retry_after_s;
    const char *error;
    bool too_large;
} answer_t;

typedef struct {
    bool post;
    char url[LINK_URL_MAX];
    char body[200];
    char bearer[LINK_TOKEN_MAX];
    int64_t at_ms;
    uint32_t timeout_ms;
} request_t;

static struct {
    int64_t now_ms;
    answer_t script[64];
    size_t scripted, answered;
    request_t req[256];
    size_t requests;
    int saved_paired, saved_rejected;
    link_store_t saved;
    bool save_fails;
    sentinel_reply_t pub[256];
    char pub_error[256][LINK_ERROR_MAX];
    size_t published;
    sentinel_model_t *model; /* Optional: published replies also go to a real model. */
    /* Optional: answers every request by its path (long runs), instead of the script. */
    int (*responder)(const char *path, const char **body);
    int connects, disconnects;
    /* The player. */
    int fetches, plays, stops, drops, saves;
    uint8_t fetch_slot[8];
    sentinel_voice_play_t play;
    bool play_fails;
    bool saved_on;
    uint8_t saved_volume;
} fake;

static void reset(void)
{
    sentinel_model_t *model = fake.model;
    memset(&fake, 0, sizeof(fake));
    fake.model = model;
}

static void answer(int status, const char *body)
{
    fake.script[fake.scripted++] = (answer_t) {
        .status = status, .body = body, .retry_after_s = -1
    };
}

static void http(void *ctx, const link_request_t *rq, link_response_t *resp)
{
    (void)ctx;
    request_t *r = &fake.req[fake.requests++ % 256];
    r->post = rq->post;
    snprintf(r->url, sizeof(r->url), "%s", rq->url);
    snprintf(r->body, sizeof(r->body), "%.*s", (int)rq->body_len, rq->body != NULL ? rq->body : "");
    snprintf(r->bearer, sizeof(r->bearer), "%s", rq->bearer != NULL ? rq->bearer : "");
    r->at_ms = fake.now_ms;
    r->timeout_ms = rq->timeout_ms;
    if (fake.responder != NULL) {
        const char *path = strstr(rq->url, "/api/");
        const char *body = NULL;
        resp->status = fake.responder(path != NULL ? path : rq->url, &body);
        resp->body = body;
        resp->body_len = body != NULL ? strlen(body) : 0;
        return;
    }
    if (fake.answered >= fake.scripted) {
        resp->status = 0;
        snprintf(resp->error, sizeof(resp->error), "unscripted request");
        return;
    }
    const answer_t *a = &fake.script[fake.answered++];
    resp->status = a->status;
    resp->body = a->body;
    resp->body_len = a->body != NULL ? strlen(a->body) : 0;
    resp->retry_after_s = a->retry_after_s;
    resp->too_large = a->too_large;
    snprintf(resp->error, sizeof(resp->error), "%s", a->error != NULL ? a->error : "");
}

static bool save(void *ctx, const link_store_t *store, link_save_t what)
{
    (void)ctx;
    fake.saved = *store;
    if (what == LINK_SAVE_PAIRED) {
        fake.saved_paired++;
    } else {
        fake.saved_rejected++;
    }
    return !fake.save_fails;
}

static void publish(void *ctx, const sentinel_reply_t *reply)
{
    (void)ctx;
    const size_t i = fake.published++ % 256;
    fake.pub[i] = *reply;
    snprintf(fake.pub_error[i], LINK_ERROR_MAX, "%s", reply->transport_error != NULL ? reply->transport_error : "");
    fake.pub[i].body = NULL; /* Borrowed: do not keep it. */
    if (fake.model != NULL) {
        sentinel_model_apply(fake.model, reply, fake.now_ms);
    }
}

static void wifi_connect(void *ctx)
{
    (void)ctx;
    fake.connects++;
}

static void wifi_disconnect(void *ctx)
{
    (void)ctx;
    fake.disconnects++;
}

/* Clips come from the same scripted server; the player only counts. */
static void fetch_clip(void *ctx, const link_request_t *rq, uint8_t slot, link_response_t *resp)
{
    fake.fetch_slot[fake.fetches++ % 8] = slot;
    http(ctx, rq, resp);
}

static bool play(void *ctx, const sentinel_voice_play_t *batch)
{
    (void)ctx;
    fake.plays++;
    fake.play = *batch;
    return !fake.play_fails;
}

static void stop(void *ctx)
{
    (void)ctx;
    fake.stops++;
}

static void drop_clips(void *ctx)
{
    (void)ctx;
    fake.drops++;
}

static bool save_voice(void *ctx, bool on, uint8_t volume)
{
    (void)ctx;
    fake.saves++;
    fake.saved_on = on;
    fake.saved_volume = volume;
    return true;
}

static const link_ops_t OPS = {
    .http = http, .save = save, .publish = publish, .wifi_connect = wifi_connect, .wifi_disconnect = wifi_disconnect,
    .fetch_clip = fetch_clip, .play = play, .stop = stop, .drop_clips = drop_clips, .save_voice = save_voice,
};

static void fp_of(const char *seed, uint8_t *fp)
{
    /* Stand-in for SHA-256 (the device hashes with PSA): distinct seeds, distinct prints. */
    memset(fp, 0, LINK_FP_LEN);
    for (size_t i = 0; seed[i] != '\0'; ++i) {
        fp[i % LINK_FP_LEN] = (uint8_t)(fp[i % LINK_FP_LEN] * 31U + (uint8_t)seed[i]);
    }
}

static link_settings_t settings(const char *server, const char *code)
{
    link_settings_t s = {.server_cfg = server != NULL ? LINK_CFG_SET : LINK_CFG_MISSING, .wifi_saved = true,
                         .voice_on = true
                        };
    snprintf(s.server, sizeof(s.server), "%s", server != NULL ? server : "");
    s.code_state = link_code_normalize(code, s.code);
    if (s.code_state == LINK_CODE_OK) {
        fp_of(s.code, s.code_fp);
    }
    return s;
}

static link_store_t paired_store(const char *server, const char *token, const char *used_code)
{
    link_store_t s = {.has_token = true};
    snprintf(s.token, sizeof(s.token), "%s", token);
    snprintf(s.server, sizeof(s.server), "%s", server);
    snprintf(s.name, sizeof(s.name), "lab-board");
    if (used_code != NULL) {
        char code[LINK_CODE_MAX];
        link_code_normalize(used_code, code);
        fp_of(code, s.used_fp);
        s.has_used_fp = true;
    }
    return s;
}

/* Step the core as the link task does, until `until_ms`. */
static void run(link_core_t *core, int64_t until_ms)
{
    for (int guard = 0; guard < 100000; ++guard) {
        const int64_t next = link_core_step(core, fake.now_ms);
        if (next <= fake.now_ms) {
            continue;
        }
        if (next > until_ms) {
            fake.now_ms = until_ms;
            return;
        }
        fake.now_ms = next;
    }
    fprintf(stderr, "run: no progress\n");
    failures++;
}

static void wifi_up(link_core_t *core)
{
    link_core_wifi_event(core, LINK_WIFI_STARTED, LINK_WIFI_REASON_NONE, fake.now_ms);
    link_core_step(core, fake.now_ms); /* Joins. */
    link_core_wifi_event(core, LINK_WIFI_CONNECTED, LINK_WIFI_REASON_NONE, fake.now_ms);
    link_core_wifi_event(core, LINK_WIFI_GOT_IP, LINK_WIFI_REASON_NONE, fake.now_ms);
}

static sentinel_setup_status_t status_of(const link_core_t *core)
{
    sentinel_setup_status_t st;
    link_core_status(core, &st);
    return st;
}

static bool all_zero(const void *p, size_t n)
{
    const unsigned char *b = p;
    for (size_t i = 0; i < n; ++i) {
        if (b[i] != 0) {
            return false;
        }
    }
    return true;
}

/* Settings checks ---------------------------------------------------------------- */

static void test_url(void)
{
    static const struct {
        const char *in;
        link_url_err_t err;
        const char *base;
        const char *host;
    } CASES[] = {
        {"http://10.0.0.5:8710", LINK_URL_OK, "http://10.0.0.5:8710", "10.0.0.5:8710"},
        {"  HTTP://Sentinel.LAN:08710/  ", LINK_URL_OK, "http://sentinel.lan:8710", "sentinel.lan:8710"},
        {"sentinel.lan", LINK_URL_OK, "http://sentinel.lan", "sentinel.lan"},
        {"http://10.0.0.5:8710\r\n", LINK_URL_OK, "http://10.0.0.5:8710", "10.0.0.5:8710"},
        {"10.0.0.5:8710", LINK_URL_OK, "http://10.0.0.5:8710", "10.0.0.5:8710"},
        {"http://[fd00::5]:8710", LINK_URL_OK, "http://[fd00::5]:8710", "[fd00::5]:8710"},
        {"", LINK_URL_EMPTY, "", ""},
        {"   ", LINK_URL_EMPTY, "", ""},
        {"https://10.0.0.5:8710", LINK_URL_SCHEME, "", ""},
        {"ftp://10.0.0.5", LINK_URL_SCHEME, "", ""},
        {"http://", LINK_URL_HOST, "", ""},
        {"http://:8710", LINK_URL_HOST, "", ""},
        {"http://-bad.lan", LINK_URL_HOST, "", ""},
        {"http://a..b", LINK_URL_HOST, "", ""},
        {"http://under_score.lan", LINK_URL_HOST, "", ""},
        {"http://[fe80::1%25eth0]", LINK_URL_CHARS, "", ""},
        {"http://[zz::1]", LINK_URL_HOST, "", ""},
        {"http://host:0", LINK_URL_PORT, "", ""},
        {"http://host:65536", LINK_URL_PORT, "", ""},
        {"http://host:", LINK_URL_PORT, "", ""},
        {"http://host:80a", LINK_URL_PORT, "", ""},
        {"http://host:8710/api", LINK_URL_PATH, "", ""},
        {"http://host:8710//", LINK_URL_PATH, "", ""},
        {"http://host/../x", LINK_URL_PATH, "", ""},
        {"http://host?x=1", LINK_URL_PATH, "", ""},
        {"http://host#frag", LINK_URL_PATH, "", ""},
        {"http://user:pw@host", LINK_URL_CHARS, "", ""}, // pragma: allowlist secret
        {"http://ho st", LINK_URL_CHARS, "", ""},
        {"http://host\\x", LINK_URL_CHARS, "", ""},
        {"http://%68ost", LINK_URL_CHARS, "", ""},
        {"http://host\r\nX-Evil: 1", LINK_URL_CHARS, "", ""},
    };
    for (size_t i = 0; i < sizeof(CASES) / sizeof(CASES[0]); ++i) {
        link_url_t url;
        const link_url_err_t err = link_url_parse(CASES[i].in, &url);
        if (err != CASES[i].err) {
            fprintf(stderr, "url \"%s\": %d, expected %d\n", CASES[i].in, err, CASES[i].err);
            failures++;
        }
        CHECK_STR(url.base, CASES[i].base);
        CHECK_STR(url.host, CASES[i].host);
    }
    /* Labels: 63 characters fit, 64 do not; a name of 254 characters does not. */
    char name[300];
    memset(name, 'a', 63);
    snprintf(name + 63, sizeof(name) - 63, ".lan");
    link_url_t url;
    CHECK(link_url_parse(name, &url) == LINK_URL_OK);
    memset(name, 'a', 64);
    snprintf(name + 64, sizeof(name) - 64, ".lan");
    CHECK(link_url_parse(name, &url) == LINK_URL_HOST);
    CHECK(strlen(link_url_problem(LINK_URL_SCHEME)) < SENTINEL_TEXT_MAX);
    CHECK(strlen(link_url_problem(LINK_URL_HOST)) < SENTINEL_TEXT_MAX);
}

static void test_code_and_headers(void)
{
    char code[LINK_CODE_MAX];
    CHECK(link_code_normalize("abcd-efgh", code) == LINK_CODE_OK);
    CHECK_STR(code, "ABCDEFGH");
    CHECK(link_code_normalize(" o1il-LIo0 ", code) == LINK_CODE_OK);
    CHECK_STR(code, "01111100");
    CHECK(link_code_normalize("ABCD-EFGH\r\n", code) == LINK_CODE_OK);
    CHECK_STR(code, "ABCDEFGH");
    CHECK(link_code_normalize("", code) == LINK_CODE_MISSING);
    CHECK(link_code_normalize(" - ", code) == LINK_CODE_MISSING);
    CHECK(link_code_normalize("ABC-123", code) == LINK_CODE_INVALID); /* Too short. */
    CHECK(code[0] == '\0');
    CHECK(link_code_normalize("ABCD\"EFGH", code) == LINK_CODE_INVALID); /* Nothing to escape, ever. */
    CHECK(link_code_normalize("ABCDEFGH\xc3\xa9", code) == LINK_CODE_INVALID);
    CHECK(link_code_normalize("0123456789ABCDEFGHJKMNPQRSTVWXYZ", code) == LINK_CODE_OK); // pragma: allowlist secret
    CHECK(link_code_normalize("0123456789ABCDEFGHJKMNPQRSTVWXYZ0", code) == LINK_CODE_INVALID); // pragma: allowlist secret

    CHECK(link_parse_retry_after("60") == 60);
    CHECK(link_parse_retry_after(" 120 ") == 120);
    CHECK(link_parse_retry_after("0") == 0);
    CHECK(link_parse_retry_after("") == -1);
    CHECK(link_parse_retry_after(NULL) == -1);
    CHECK(link_parse_retry_after("-5") == -1);
    CHECK(link_parse_retry_after("Wed, 21 Oct 2015 07:28:00 GMT") == -1);
    CHECK(link_parse_retry_after("9999999999") == -1);
    CHECK(link_parse_retry_after("12abc") == -1);

    CHECK(link_token_valid(TOKEN));
    CHECK(!link_token_valid("short"));
    CHECK(!link_token_valid("sntl_abc\r\nX-Evil: 1aaaaaaaaaaaaaaa"));
    CHECK(!link_token_valid("sntl_with space_aaaaaaaaaaaaaaaaaaa"));
}

/* Modes at start ------------------------------------------------------------------ */

static void test_modes(void)
{
    link_core_t core;
    link_settings_t s = settings(NULL, NULL);
    link_core_init(&core, &OPS, &s, NULL, 0);
    CHECK(status_of(&core).state == SENTINEL_SETUP_UNCONFIGURED && !link_core_wants_wifi(&core));

    s = settings(NULL, "ABCD-EFGH");
    s.server_cfg = LINK_CFG_UNREADABLE;
    link_core_init(&core, &OPS, &s, NULL, 0);
    CHECK(status_of(&core).state == SENTINEL_SETUP_UNCONFIGURED);
    CHECK_STR(status_of(&core).problem, "Shared information unreadable - check Vibe Mode");
    CHECK(all_zero(core.cfg.code, sizeof(core.cfg.code))); /* Not needed: cleared at once. */

    s = settings("https://10.0.0.5", "ABCD-EFGH");
    link_core_init(&core, &OPS, &s, NULL, 0);
    CHECK(status_of(&core).state == SENTINEL_SETUP_SERVER_INVALID);
    CHECK_STR(status_of(&core).problem, "sentinel_server must start with http://");

    s = settings(SERVER, NULL);
    link_core_init(&core, &OPS, &s, NULL, 0);
    CHECK(status_of(&core).state == SENTINEL_SETUP_NEED_CODE && !link_core_wants_wifi(&core));

    s = settings(SERVER, "nope");
    link_core_init(&core, &OPS, &s, NULL, 0);
    CHECK(status_of(&core).state == SENTINEL_SETUP_CODE_REJECTED);
    CHECK_STR(status_of(&core).problem, "sentinel_code is not a pairing code");

    /* Paired with this code before: never sent again; the token is used. */
    link_store_t st = paired_store(SERVER, TOKEN, "ABCD-EFGH");
    s = settings(SERVER, "abcdefgh");
    link_core_init(&core, &OPS, &s, &st, 0);
    CHECK(core.mode == LINK_MODE_POLL && link_core_wants_wifi(&core));
    CHECK(all_zero(core.cfg.code, sizeof(core.cfg.code)));

    /* The same code, the token lost (say, a different server since): ask for a new code. */
    st.has_token = false;
    link_core_init(&core, &OPS, &s, &st, 0);
    CHECK(status_of(&core).state == SENTINEL_SETUP_NEED_CODE);
    CHECK_STR(status_of(&core).problem, "This sentinel_code was used already");

    /* A token for another server is never sent here. */
    st = paired_store("http://10.0.0.9:8710", TOKEN, "ABCD-EFGH");
    link_core_init(&core, &OPS, &s, &st, 0);
    CHECK(status_of(&core).state == SENTINEL_SETUP_NEED_CODE);
    CHECK_STR(status_of(&core).problem, "Paired with another server - pair again");

    /* A new code wins over the stored token. */
    st = paired_store(SERVER, TOKEN, "ABCD-EFGH");
    s = settings(SERVER, "WXYZ-2345");
    link_core_init(&core, &OPS, &s, &st, 0);
    CHECK(core.mode == LINK_MODE_PAIR);

    /* No Wi-Fi saved: nothing can happen; say so. */
    s.wifi_saved = false;
    link_core_init(&core, &OPS, &s, &st, 0);
    CHECK(status_of(&core).state == SENTINEL_SETUP_NO_WIFI && !link_core_wants_wifi(&core));
    link_core_deinit(&core);
    CHECK(all_zero(core.store.token, sizeof(core.store.token)));
}

/* Pairing ------------------------------------------------------------------------- */

static void test_pairing_success(void)
{
    reset();
    link_core_t core;
    link_settings_t s = settings(SERVER "/", "abcd-efgh");
    link_core_init(&core, &OPS, &s, NULL, 0);
    CHECK(core.mode == LINK_MODE_PAIR && link_core_wants_wifi(&core));
    CHECK(status_of(&core).state == SENTINEL_SETUP_WIFI_JOINING);
    run(&core, 1000);
    CHECK(fake.requests == 0); /* Nothing before Wi-Fi. */

    answer(200, PAIR_REPLY);
    answer(200, SUMMARY_OK);
    wifi_up(&core);
    CHECK(status_of(&core).state == SENTINEL_SETUP_PAIRING);
    CHECK_STR(status_of(&core).detail, "10.0.0.5:8710");
    link_core_step(&core, fake.now_ms);
    CHECK(fake.requests == 1);
    CHECK(fake.req[0].post);
    CHECK_STR(fake.req[0].url, SERVER "/api/v1/device/pair");
    CHECK_STR(fake.req[0].body, "{\"code\":\"ABCDEFGH\"}");
    CHECK_STR(fake.req[0].bearer, ""); /* Pairing carries no token. */
    CHECK(fake.saved_paired == 1);
    CHECK_STR(fake.saved.token, TOKEN);
    CHECK_STR(fake.saved.token_id, "tok_1a2b");
    CHECK_STR(fake.saved.name, "lab-board");
    CHECK_STR(fake.saved.server, SERVER);
    CHECK(fake.saved.has_used_fp && memcmp(fake.saved.used_fp, s.code_fp, LINK_FP_LEN) == 0);
    CHECK(all_zero(core.cfg.code, sizeof(core.cfg.code)) && all_zero(core.body_buf, sizeof(core.body_buf)));
    sentinel_setup_status_t st = status_of(&core);
    CHECK(st.state == SENTINEL_SETUP_READY);
    CHECK_STR(st.detail, "Paired as lab-board");

    /* At once: the summary with the new token. */
    link_core_step(&core, fake.now_ms);
    CHECK(fake.requests == 2);
    CHECK(!fake.req[1].post);
    CHECK_STR(fake.req[1].url, SERVER "/api/v1/device/summary");
    CHECK_STR(fake.req[1].bearer, TOKEN);
    CHECK(fake.published == 1 && fake.pub[0].doc == SENTINEL_DOC_SUMMARY && fake.pub[0].http_status == 200);

    /* Next boot: same code, token stored: no pairing, straight to polling. */
    reset();
    link_store_t stored = core.store;
    link_core_init(&core, &OPS, &s, &stored, 0);
    CHECK(core.mode == LINK_MODE_POLL);
    answer(200, SUMMARY_OK);
    wifi_up(&core);
    link_core_step(&core, fake.now_ms);
    CHECK(fake.requests == 1 && !fake.req[0].post);
    CHECK_STR(fake.req[0].url, SERVER "/api/v1/device/summary");
}

static void test_pairing_refused(void)
{
    reset();
    link_core_t core;
    link_settings_t s = settings(SERVER, "ABCD-EFGH");
    link_core_init(&core, &OPS, &s, NULL, 0);
    answer(401, "{\"error\":{\"code\":\"unauthorized\"}}");
    wifi_up(&core);
    run(&core, 3600 * 1000);
    CHECK(fake.requests == 1); /* Never retried. */
    CHECK(fake.saved_rejected == 1);
    CHECK(fake.saved.has_rejected_fp && memcmp(fake.saved.rejected_fp, s.code_fp, LINK_FP_LEN) == 0);
    CHECK(status_of(&core).state == SENTINEL_SETUP_CODE_REJECTED);
    CHECK(!link_core_wants_wifi(&core));
    CHECK(all_zero(core.cfg.code, sizeof(core.cfg.code)));

    /* Next boot with the same code: still refused, nothing sent. */
    reset();
    link_store_t stored = core.store;
    link_core_init(&core, &OPS, &s, &stored, 0);
    CHECK(status_of(&core).state == SENTINEL_SETUP_CODE_REJECTED && !link_core_wants_wifi(&core));

    /* 422 (not a code at all) is the same refusal. */
    reset();
    s = settings(SERVER, "QRST-VWXY");
    link_core_init(&core, &OPS, &s, NULL, 0);
    answer(422, "{}");
    wifi_up(&core);
    run(&core, 60000);
    CHECK(fake.requests == 1 && status_of(&core).state == SENTINEL_SETUP_CODE_REJECTED);

    /* A new code refused while an older token exists: carry on with the token. */
    reset();
    link_store_t st = paired_store(SERVER, OLD_TOKEN, "ABCD-EFGH");
    s = settings(SERVER, "WXYZ-2345");
    link_core_init(&core, &OPS, &s, &st, 0);
    answer(401, "{}");
    answer(200, SUMMARY_OK);
    wifi_up(&core);
    link_core_step(&core, fake.now_ms);
    link_core_step(&core, fake.now_ms);
    CHECK(fake.requests == 2);
    CHECK_STR(fake.req[1].url, SERVER "/api/v1/device/summary");
    CHECK_STR(fake.req[1].bearer, OLD_TOKEN);
    CHECK(status_of(&core).state == SENTINEL_SETUP_READY);
}

static void test_pairing_retries(void)
{
    reset();
    link_core_t core;
    link_settings_t s = settings(SERVER, "ABCD-EFGH");
    link_core_init(&core, &OPS, &s, NULL, 0);
    wifi_up(&core);
    const int64_t t0 = fake.now_ms;

    /* 429 with Retry-After: not a moment earlier. */
    fake.script[fake.scripted++] = (answer_t) {
        .status = 429, .body = "{}", .retry_after_s = 42
    };
    link_core_step(&core, t0);
    sentinel_setup_status_t st = status_of(&core);
    CHECK(st.state == SENTINEL_SETUP_PAIRING);
    CHECK(st.retry_at_ms == t0 + 42000);
    CHECK_STR(st.problem, "Too many pairing attempts (HTTP 429)");
    run(&core, t0 + 41999);
    CHECK(fake.requests == 1);

    /* 429 without a readable Retry-After: a minute. */
    answer(429, "{}");
    run(&core, t0 + 42000);
    CHECK(fake.requests == 2 && fake.req[1].at_ms == t0 + 42000);
    CHECK(status_of(&core).retry_at_ms == t0 + 42000 + 60000);

    /* No answer, then 503: growing waits. */
    const int64_t t1 = t0 + 102000;
    fake.script[fake.scripted++] = (answer_t) {
        .status = 0, .retry_after_s = -1, .error = "timed out"
    };
    answer(503, "{}");
    answer(500, "{}");
    run(&core, t1);
    CHECK(fake.requests == 3);
    st = status_of(&core);
    CHECK_STR(st.problem, "Cannot reach Sentinel: timed out");
    const int64_t first_wait = st.retry_at_ms - t1;
    run(&core, st.retry_at_ms);
    CHECK(fake.requests == 4);
    st = status_of(&core);
    CHECK_STR(st.problem, "Sentinel cannot pair now (HTTP 503)");
    const int64_t second_wait = st.retry_at_ms - fake.now_ms;
    CHECK(second_wait == 2 * first_wait);
    run(&core, st.retry_at_ms);
    CHECK(fake.requests == 5);
    CHECK_STR(status_of(&core).problem, "Sentinel answered HTTP 500");

    /* A server without the pairing endpoint: ask again in five minutes. */
    answer(404, "{}");
    run(&core, status_of(&core).retry_at_ms);
    CHECK(fake.requests == 6);
    CHECK(status_of(&core).retry_at_ms == fake.now_ms + LINK_OLD_SERVER_RETRY_MS);
    CHECK_STR(status_of(&core).problem, "This Sentinel cannot pair boards - update it");

    /* A 200 that is not a token is not stored; a retry follows. */
    answer(200, "{\"token\":\"bad token\"}");
    run(&core, status_of(&core).retry_at_ms);
    CHECK(fake.requests == 7 && fake.saved_paired == 0);
    CHECK_STR(status_of(&core).problem, "Unreadable pairing reply from Sentinel");
    CHECK(core.mode == LINK_MODE_PAIR);

    /* Pairing waits are capped at two minutes. */
    for (int i = 0; i < 6; ++i) {
        answer(502, "{}");
        run(&core, status_of(&core).retry_at_ms);
    }
    CHECK(status_of(&core).retry_at_ms - fake.now_ms == LINK_PAIR_BACKOFF_MAX_MS);
}

/* Polling ------------------------------------------------------------------------- */

static void start_paired(link_core_t *core, link_settings_t *s)
{
    reset();
    *s = settings(SERVER, NULL);
    link_store_t st = paired_store(SERVER, TOKEN, "ABCD-EFGH");
    link_core_init(core, &OPS, s, &st, 0);
    wifi_up(core);
}

static void test_polling(void)
{
    link_core_t core;
    link_settings_t s;
    start_paired(&core, &s);
    const int64_t t0 = fake.now_ms;
    for (int i = 0; i < 3; ++i) {
        answer(200, SUMMARY_OK);
    }
    run(&core, t0);
    /* main.lua's order: summary, what to say, then the list. */
    CHECK(fake.requests == 3);
    CHECK_STR(fake.req[0].url, SERVER "/api/v1/device/summary");
    CHECK_STR(fake.req[1].url, SERVER "/api/v1/device/voice");
    CHECK_STR(fake.req[2].url, SERVER "/api/v1/device/systems");
    for (size_t i = 0; i < 3; ++i) {
        CHECK_STR(fake.req[i].bearer, TOKEN);
    }
    CHECK(fake.published == 3 && fake.pub[1].doc == SENTINEL_DOC_VOICE && fake.pub[2].doc == SENTINEL_DOC_SYSTEMS);

    /* Every 15 s by default; the controller's interval (from poll_after_s) applies. */
    for (int i = 0; i < 3; ++i) {
        answer(200, SUMMARY_OK);
    }
    run(&core, t0 + 14999);
    CHECK(fake.requests == 3);
    run(&core, t0 + 15000);
    CHECK(fake.requests == 6 && fake.req[3].at_ms == t0 + 15000);
    link_core_set_poll_ms(&core, 5000);
    for (int i = 0; i < 3; ++i) {
        answer(200, SUMMARY_OK);
    }
    run(&core, t0 + 20000);
    CHECK(fake.requests == 9 && fake.req[6].at_ms == t0 + 20000);
    link_core_set_poll_ms(&core, 100);
    CHECK(core.poll_ms == LINK_POLL_MIN_MS);
    link_core_set_poll_ms(&core, 3600000);
    CHECK(core.poll_ms == LINK_POLL_MAX_MS);

    /* Voice off: never asked. */
    start_paired(&core, &s);
    link_core_set_voice(&core, false, 100, fake.now_ms);
    CHECK(fake.saves == 1 && !fake.saved_on && fake.saved_volume == 100);
    answer(200, SUMMARY_OK);
    answer(200, SUMMARY_OK);
    run(&core, fake.now_ms);
    CHECK(fake.requests == 2);
    CHECK_STR(fake.req[1].url, SERVER "/api/v1/device/systems");

    /* Voice waits for Sentinel's first answer. */
    start_paired(&core, &s);
    answer(503, "{}");
    answer(503, "{}");
    run(&core, fake.now_ms);
    CHECK(fake.requests == 2);
    CHECK_STR(fake.req[1].url, SERVER "/api/v1/device/systems");
    CHECK(fake.pub[0].http_status == 503); /* Failures go to the model as they are. */
}

static void test_polling_errors(void)
{
    link_core_t core;
    link_settings_t s;

    /* 401: the token is refused. Say "pair again", stop the lists, try the summary
     * every five minutes, and come back if Sentinel accepts the token again. */
    start_paired(&core, &s);
    const int64_t t0 = fake.now_ms;
    answer(401, "{\"error\":{\"code\":\"unauthorized\"}}");
    run(&core, t0 + LINK_TOKEN_RETRY_MS - 1);
    CHECK(fake.requests == 1);
    CHECK(fake.published == 1 && fake.pub[0].http_status == 401);
    CHECK(status_of(&core).state == SENTINEL_SETUP_TOKEN_REJECTED);
    CHECK(link_core_wants_wifi(&core));
    for (int i = 0; i < 3; ++i) {
        answer(200, SUMMARY_OK);
    }
    run(&core, t0 + LINK_TOKEN_RETRY_MS);
    CHECK(fake.requests == 4);
    CHECK(status_of(&core).state == SENTINEL_SETUP_READY);

    /* 429: wait as long as Sentinel asks, at least the poll interval. */
    start_paired(&core, &s);
    const int64_t t1 = fake.now_ms;
    fake.script[fake.scripted++] = (answer_t) {
        .status = 429, .body = "{}", .retry_after_s = 120
    };
    fake.script[fake.scripted++] = (answer_t) {
        .status = 429, .body = "{}", .retry_after_s = 1
    };
    run(&core, t1);
    CHECK(fake.requests == 2); /* Summary 429, then the list (also 429). */
    CHECK(core.summary_next_ms == t1 + 120000);
    CHECK(core.view_next_ms == t1 + 15000); /* Never sooner than the poll interval. */

    /* 5xx and timeouts: published, asked again on the next poll. */
    start_paired(&core, &s);
    const int64_t t2 = fake.now_ms;
    answer(500, "{}");
    fake.script[fake.scripted++] = (answer_t) {
        .status = 0, .retry_after_s = -1, .error = "timed out"
    };
    run(&core, t2);
    CHECK(fake.published == 2 && fake.pub[0].http_status == 500 && fake.pub[1].http_status == 0);
    CHECK_STR(fake.pub_error[1], "timed out");
    CHECK(core.summary_next_ms == t2 + 15000);

    /* A reply above 16 KiB is a failure, not data. */
    start_paired(&core, &s);
    fake.script[fake.scripted++] = (answer_t) {
        .status = 200, .body = "{\"v\":1", .retry_after_s = -1, .too_large = true
    };
    link_core_step(&core, fake.now_ms);
    CHECK(fake.published == 1 && fake.pub[0].http_status == 0);
    CHECK_STR(fake.pub_error[0], "reply too large");
}

/* Wi-Fi ---------------------------------------------------------------------------- */

static void test_wifi(void)
{
    reset();
    link_core_t core;
    link_settings_t s = settings(SERVER, "ABCD-EFGH");
    link_core_init(&core, &OPS, &s, NULL, 0);
    link_core_wifi_event(&core, LINK_WIFI_STARTED, LINK_WIFI_REASON_NONE, 0);
    run(&core, 0);
    CHECK(fake.connects == 1);
    CHECK(status_of(&core).state == SENTINEL_SETUP_WIFI_JOINING);

    /* Refused: retry after 1, 2, 4 ... s, at most a minute apart. */
    int64_t waits[8];
    for (int i = 0; i < 8; ++i) {
        link_core_wifi_event(&core, LINK_WIFI_DISCONNECTED, LINK_WIFI_REASON_AUTH, fake.now_ms);
        const sentinel_setup_status_t st = status_of(&core);
        CHECK(st.state == SENTINEL_SETUP_WIFI_FAILED);
        CHECK_STR(st.detail, "password rejected");
        waits[i] = st.retry_at_ms - fake.now_ms;
        run(&core, st.retry_at_ms - 1);
        CHECK(fake.connects == i + 1);
        run(&core, st.retry_at_ms);
        CHECK(fake.connects == i + 2);
    }
    CHECK(waits[0] == 1000 && waits[1] == 2000 && waits[2] == 4000 && waits[6] == 60000 && waits[7] == 60000);

    /* Joined but no address: start over after the join timeout. */
    link_core_wifi_event(&core, LINK_WIFI_CONNECTED, LINK_WIFI_REASON_NONE, fake.now_ms);
    const int64_t joined = fake.now_ms;
    run(&core, joined + LINK_WIFI_JOIN_TIMEOUT_MS);
    CHECK(fake.disconnects == 1);
    CHECK_STR(status_of(&core).detail, "no IP address");
    link_core_wifi_event(&core, LINK_WIFI_DISCONNECTED, LINK_WIFI_REASON_FAILED, fake.now_ms); /* Our own. */
    CHECK_STR(status_of(&core).detail, "no IP address");

    /* An address resets the backoff; a later drop retries after a second. */
    run(&core, status_of(&core).retry_at_ms);
    link_core_wifi_event(&core, LINK_WIFI_GOT_IP, LINK_WIFI_REASON_NONE, fake.now_ms);
    CHECK(status_of(&core).state == SENTINEL_SETUP_PAIRING);
    core.mode = LINK_MODE_POLL; /* (Pretend it paired, to see a drop.) */
    link_core_wifi_event(&core, LINK_WIFI_DISCONNECTED, LINK_WIFI_REASON_FAILED, fake.now_ms);
    CHECK_STR(status_of(&core).detail, "connection lost");
    CHECK(status_of(&core).retry_at_ms == fake.now_ms + 1000);

    /* No access point. */
    link_core_wifi_event(&core, LINK_WIFI_DISCONNECTED, LINK_WIFI_REASON_NOT_FOUND, fake.now_ms);
    CHECK_STR(status_of(&core).detail, "network not found");

    /* The driver did not start: say so; no retries. */
    reset();
    link_core_init(&core, &OPS, &s, NULL, 0);
    link_core_wifi_event(&core, LINK_WIFI_START_FAILED, LINK_WIFI_REASON_START, 0);
    run(&core, 600000);
    CHECK(fake.connects == 0);
    CHECK(status_of(&core).state == SENTINEL_SETUP_WIFI_FAILED);
    CHECK_STR(status_of(&core).detail, "Wi-Fi did not start");
    CHECK(status_of(&core).retry_at_ms == 0);
}

/* End to end with the model: a lost link greys out after the stale window. ----------- */

static char *read_fixture(const char *variant, const char *name)
{
    char path[512];
    snprintf(path, sizeof(path), "%s/%s/%s", FIXTURES_DIR, variant, name);
    FILE *file = fopen(path, "rb");
    if (file == NULL) {
        fprintf(stderr, "missing fixture %s\n", path);
        exit(2);
    }
    char *data = calloc(1, LINK_BODY_MAX + 1);
    if (data == NULL || fread(data, 1, LINK_BODY_MAX, file) == 0) {
        exit(2);
    }
    fclose(file);
    return data;
}

static void test_stale_end_to_end(void)
{
    char *summary = read_fixture("warnings", "summary.json"); /* poll 5 s, stale 10 s */
    char *systems = read_fixture("warnings", "systems.json");
    char *voice_doc = read_fixture("warnings", "voice.json");
    fake.model = sentinel_model_create();
    link_core_t core;
    link_settings_t s;
    start_paired(&core, &s);
    const int64_t t0 = fake.now_ms;
    answer(200, summary);
    answer(200, voice_doc);
    answer(200, systems);
    run(&core, t0);
    link_core_set_poll_ms(&core, sentinel_model_poll_ms(fake.model)); /* As the controller passes it. */
    CHECK(core.poll_ms == 5000);
    sentinel_home_view_t v;
    sentinel_model_home(fake.model, t0 + 1000, &v);
    CHECK(v.conn == SENTINEL_CONN_LIVE && v.live && v.host_count == 7);
    CHECK_STR(v.voice, "ON - LISTENING");

    /* The access point goes away at t0 + 2 s. */
    fake.now_ms = t0 + 2000;
    link_core_wifi_event(&core, LINK_WIFI_DISCONNECTED, LINK_WIFI_REASON_NONE, fake.now_ms);
    run(&core, t0 + 9000);
    CHECK(fake.requests == 3); /* Nothing sent without Wi-Fi... */
    CHECK(fake.published == 4); /* ...but the due summary is reported as failed. */
    sentinel_model_home(fake.model, t0 + 9000, &v);
    CHECK(v.conn == SENTINEL_CONN_LIVE);
    CHECK_STR(v.footer, "Last try failed: Cannot reach Sentinel: Wi-Fi not connected");
    sentinel_setup_status_t st = status_of(&core);
    CHECK(st.state == SENTINEL_SETUP_WIFI_FAILED);
    sentinel_model_set_setup(fake.model, &st);
    sentinel_model_home(fake.model, t0 + 9000, &v);
    CHECK(!v.setup.visible); /* Data seen: no guide, the data just ages. */
    run(&core, t0 + 10001);
    sentinel_model_home(fake.model, t0 + 10001, &v);
    CHECK(v.conn == SENTINEL_CONN_STALE && !v.live);
    CHECK(v.host_level[0] == SENTINEL_LEVEL_NONE);

    /* Back: the summary is asked for at once and Home is live again. */
    answer(200, summary);
    link_core_wifi_event(&core, LINK_WIFI_GOT_IP, LINK_WIFI_REASON_NONE, fake.now_ms);
    link_core_step(&core, fake.now_ms);
    CHECK(fake.requests == 4);
    sentinel_model_home(fake.model, fake.now_ms, &v);
    CHECK(v.conn == SENTINEL_CONN_LIVE);

    sentinel_model_destroy(fake.model);
    fake.model = NULL;
    free(summary);
    free(systems);
    free(voice_doc);
}

/* Spoken alerts and hold to acknowledge ----------------------------------------------- */

#define CLIP_A "/api/v1/device/voice/clips/AbC_d-0123456789abcdefgh.mp3"
#define CLIP_B "/api/v1/device/voice/clips/ZyX_w-9876543210zyxwvuts.mp3"
#define TWO_ITEMS                                                                                         \
    "{\"v\":1,\"retry_in_s\":0,\"items\":["                                                               \
    "{\"id\":21,\"event\":\"opened\",\"severity\":\"CRITICAL\",\"chime\":\"critical\",\"text\":\"CRITICAL lab-server-3 down\"," \
    "\"said\":\"lab-server-3 is critical\",\"incident\":\"inc_1\",\"clip\":\"" CLIP_A "\"},"                  \
    "{\"id\":22,\"severity\":\"WARNING\",\"chime\":\"warning\",\"text\":\"WARNING x\",\"clip\":\"" CLIP_B "\"}]}"
#define NO_ITEMS "{\"v\":1,\"items\":[]}"

static void test_voice(void)
{
    link_core_t core;
    link_settings_t s;
    start_paired(&core, &s);
    const int64_t t0 = fake.now_ms;
    answer(200, SUMMARY_OK);
    answer(200, TWO_ITEMS);
    answer(200, "MP3A");
    answer(200, "MP3B");
    answer(200, SUMMARY_OK); /* systems */
    run(&core, t0);
    /* The summary, what to say, its clips in order (before anything else), then the list. */
    CHECK(fake.requests == 5);
    CHECK_STR(fake.req[1].url, SERVER "/api/v1/device/voice");
    CHECK_STR(fake.req[2].url, SERVER CLIP_A);
    CHECK_STR(fake.req[3].url, SERVER CLIP_B);
    CHECK_STR(fake.req[4].url, SERVER "/api/v1/device/systems");
    CHECK(!fake.req[2].post);
    CHECK(fake.fetches == 2 && fake.fetch_slot[0] == 0 && fake.fetch_slot[1] == 1);
    CHECK(fake.plays == 1 && fake.play.clips == 2 && fake.play.chime == SENTINEL_CHIME_CRITICAL && fake.play.buzz);
    CHECK(fake.play.volume == SENTINEL_VOICE_DEFAULT_VOLUME);
    sentinel_voice_status_t vs;
    link_core_voice_status(&core, &vs);
    CHECK(vs.on && vs.speaking);
    CHECK_STR(vs.now.key, "21,22");
    CHECK_STR(vs.now.incident, "inc_1");
    /* Not asked again while it plays. */
    answer(200, SUMMARY_OK);
    answer(200, SUMMARY_OK);
    run(&core, t0 + 15000);
    CHECK(fake.requests == 7);
    CHECK_STR(fake.req[6].url, SERVER "/api/v1/device/systems");

    /* Played: confirmed first, then Sentinel is asked again at once. */
    link_core_played(&core, fake.play.id, true, NULL, fake.now_ms);
    answer(200, "{\"v\":1,\"recorded\":2}");
    answer(200, NO_ITEMS);
    run(&core, fake.now_ms);
    CHECK(fake.requests == 9 && fake.req[7].post);
    CHECK_STR(fake.req[7].url, SERVER "/api/v1/device/voice/played");
    CHECK_STR(fake.req[7].body, "{\"ids\":[21,22],\"ok\":true}");
    CHECK_STR(fake.req[7].bearer, TOKEN);
    CHECK_STR(fake.req[8].url, SERVER "/api/v1/device/voice");
    link_core_voice_status(&core, &vs);
    CHECK(!vs.speaking && vs.has_last && vs.last_ok);

    /* The same items again (the confirmation was lost): confirmed, not replayed. */
    answer(200, SUMMARY_OK);
    answer(200, TWO_ITEMS);
    answer(200, "{\"v\":1,\"recorded\":2}");
    answer(200, SUMMARY_OK);
    run(&core, t0 + 30000);
    CHECK(fake.plays == 1);
    CHECK_STR(fake.req[11].body, "{\"ids\":[21,22],\"ok\":true}");

    /* Voice off while it plays: stopped, its clips dropped, reported, and the setting kept. */
    start_paired(&core, &s);
    answer(200, SUMMARY_OK);
    answer(200, TWO_ITEMS);
    answer(200, "MP3A");
    fake.script[fake.scripted++] = (answer_t) {
        .status = 404, .body = "{}", .retry_after_s = -1
    };
    answer(200, SUMMARY_OK);
    run(&core, fake.now_ms);
    CHECK(fake.plays == 1 && fake.play.clips == 1); /* The clip that came; the chime anyway. */
    link_core_set_voice(&core, false, 80, fake.now_ms);
    CHECK(fake.stops == 1 && fake.drops == 1 && fake.saves == 1 && !fake.saved_on && fake.saved_volume == 80);
    answer(200, "{\"v\":1,\"recorded\":2}");
    link_core_step(&core, fake.now_ms);
    CHECK_STR(fake.req[5].body, "{\"ids\":[21,22],\"ok\":false,\"error\":\"voice turned off on the board\"}");
    link_core_played(&core, fake.play.id, true, NULL, fake.now_ms); /* Late: nothing more. */
    CHECK(link_core_step(&core, fake.now_ms) > fake.now_ms);
    link_core_voice_status(&core, &vs);
    CHECK(!vs.on && vs.volume == 80);
    CHECK(!link_core_voice_test(&core));

    /* The speaker cannot start: the clips are dropped and the batch reported. */
    start_paired(&core, &s);
    fake.play_fails = true;
    answer(200, SUMMARY_OK);
    answer(200, "{\"v\":1,\"items\":[{\"id\":31,\"chime\":\"critical\",\"severity\":\"CRITICAL\",\"text\":\"CRITICAL x\"}]}");
    answer(200, "{\"v\":1,\"recorded\":1}");
    answer(200, NO_ITEMS);
    answer(200, SUMMARY_OK);
    run(&core, fake.now_ms);
    CHECK(fake.plays == 1 && fake.drops == 1);
    CHECK_STR(fake.req[2].body, "{\"ids\":[31],\"ok\":false,\"error\":\"the speaker could not start\"}");

    /* Wi-Fi drops while clips are fetched: the chime plays now, the report waits for Wi-Fi. */
    start_paired(&core, &s);
    answer(200, SUMMARY_OK);
    answer(200, TWO_ITEMS);
    link_core_step(&core, fake.now_ms);
    link_core_step(&core, fake.now_ms);
    CHECK(fake.requests == 2);
    link_core_wifi_event(&core, LINK_WIFI_DISCONNECTED, LINK_WIFI_REASON_NONE, fake.now_ms);
    link_core_step(&core, fake.now_ms);
    CHECK(fake.plays == 1 && fake.play.clips == 0);
    link_core_played(&core, fake.play.id, true, NULL, fake.now_ms);
    link_core_step(&core, fake.now_ms);
    CHECK(fake.requests == 2);
    answer(200, "{\"v\":1,\"recorded\":2}");
    link_core_wifi_event(&core, LINK_WIFI_GOT_IP, LINK_WIFI_REASON_NONE, fake.now_ms);
    link_core_step(&core, fake.now_ms);
    CHECK(fake.requests == 3);
    CHECK_STR(fake.req[2].body, "{\"ids\":[21,22],\"ok\":false,\"error\":\"the clip could not be fetched: Cannot reach "
              "Sentinel: Wi-Fi not connected\"}");

    /* A test from the board goes before the summary; then Sentinel is asked at once. */
    start_paired(&core, &s);
    CHECK(link_core_voice_test(&core));
    answer(200, "{\"v\":1,\"queued\":1}");
    answer(200, SUMMARY_OK);
    answer(200, NO_ITEMS);
    answer(200, SUMMARY_OK);
    run(&core, fake.now_ms);
    CHECK(fake.requests == 4 && fake.req[0].post);
    CHECK_STR(fake.req[0].url, SERVER "/api/v1/device/voice/test");
    CHECK_STR(fake.req[2].url, SERVER "/api/v1/device/voice");
}

static void test_ack(void)
{
    char *summary = read_fixture("critical", "summary.json");
    fake.model = sentinel_model_create();
    link_core_t core;
    link_settings_t s;
    start_paired(&core, &s);
    answer(200, summary);
    answer(200, NO_ITEMS);
    answer(200, SUMMARY_OK);
    run(&core, fake.now_ms);
    CHECK(fake.requests == 3);

    /* Sent before anything else; the answer goes to the model, then the summary at once. */
    CHECK(link_core_ack(&core, "inc_1a2b0001", fake.now_ms));
    CHECK(!link_core_ack(&core, "inc_1a2b0001", fake.now_ms)); /* One at a time. */
    sentinel_model_ack_sent(fake.model, fake.now_ms);
    answer(200, "{\"v\":1,\"id\":\"inc_1a2b0001\",\"changed\":true}");
    answer(200, summary);
    run(&core, fake.now_ms);
    CHECK(fake.requests == 5 && fake.req[3].post);
    CHECK_STR(fake.req[3].url, SERVER "/api/v1/device/incidents/inc_1a2b0001/ack");
    CHECK_STR(fake.req[3].body, "{}");
    CHECK_STR(fake.req[3].bearer, TOKEN);
    CHECK(fake.pub[3].doc == SENTINEL_DOC_ACK && fake.pub[3].http_status == 200);
    CHECK_STR(fake.req[4].url, SERVER "/api/v1/device/summary");
    sentinel_home_view_t v;
    sentinel_model_home(fake.model, fake.now_ms, &v);
    CHECK_STR(v.footer, "Acknowledged");

    /* Refused at once: a bad id, no Wi-Fi. Limited by Sentinel: shown as it says. */
    CHECK(link_core_ack(&core, "../x", fake.now_ms));
    CHECK(fake.pub[5].doc == SENTINEL_DOC_ACK && fake.pub[5].http_status == 404);
    CHECK(link_core_ack(&core, "inc_2", fake.now_ms));
    fake.script[fake.scripted++] = (answer_t) {
        .status = 429, .body = "{}", .retry_after_s = 60
    };
    link_core_step(&core, fake.now_ms);
    sentinel_model_ack_sent(fake.model, fake.now_ms);
    sentinel_model_apply(fake.model, &fake.pub[6], fake.now_ms);
    sentinel_model_home(fake.model, fake.now_ms, &v);
    CHECK_STR(v.footer, "Acknowledge failed: Too many actions - wait a minute (HTT..."); /* Cut to fit. */
    link_core_wifi_event(&core, LINK_WIFI_DISCONNECTED, LINK_WIFI_REASON_NONE, fake.now_ms);
    CHECK(link_core_ack(&core, "inc_3", fake.now_ms));
    CHECK(fake.pub[7].doc == SENTINEL_DOC_ACK && fake.pub[7].http_status == 0);
    CHECK_STR(fake.pub_error[7], "Wi-Fi not connected");

    /* Not paired: nothing to send it to. */
    reset();
    s = settings(SERVER, NULL);
    link_core_init(&core, &OPS, &s, NULL, 0);
    CHECK(link_core_ack(&core, "inc_4", 0));
    CHECK(fake.published == 1 && fake.pub[0].http_status == 0);
    CHECK_STR(fake.pub_error[0], "not paired with Sentinel");

    sentinel_model_destroy(fake.model);
    fake.model = NULL;
    free(summary);
}

/* The screens' documents: the shown screen's document is asked for at once when it changes,
 * then every poll after the summary and what to say (main.lua schedule()); actions first. */
static void test_views(void)
{
    link_core_t core;
    link_settings_t s;
    start_paired(&core, &s);
    answer(200, SUMMARY_OK);
    answer(200, NO_ITEMS); /* voice */
    answer(200, "{\"v\":1,\"items\":[]}"); /* systems: Home's document */
    run(&core, fake.now_ms);
    CHECK(fake.requests == 3);
    CHECK_STR(fake.req[2].url, SERVER "/api/v1/device/systems");
    sentinel_setup_status_t st = status_of(&core);
    CHECK_STR(st.server, "10.0.0.5:8710");
    CHECK_STR(st.board, "lab-board");

    static const struct {
        sentinel_doc_t doc;
        const char *subject;
        const char *path;
    } VIEWS[] = {
        {SENTINEL_DOC_SYSTEM, "host/host_1a2b0002", "/api/v1/device/systems/host/host_1a2b0002"},
        {SENTINEL_DOC_SYSTEM, "service/chk_5c6d000a", "/api/v1/device/systems/service/chk_5c6d000a"},
        {SENTINEL_DOC_INCIDENTS, "", "/api/v1/device/incidents"},
        {SENTINEL_DOC_INCIDENT, "inc_7e8f9a01", "/api/v1/device/incidents/inc_7e8f9a01"},
        {SENTINEL_DOC_READINESS, "", "/api/v1/device/readiness"},
    };
    for (size_t i = 0; i < sizeof(VIEWS) / sizeof(VIEWS[0]); ++i) {
        sentinel_want_t want = {.doc = VIEWS[i].doc};
        snprintf(want.subject, sizeof(want.subject), "%s", VIEWS[i].subject);
        link_core_set_view(&core, &want, fake.now_ms);
        const size_t before = fake.requests, pub = fake.published;
        answer(200, "{\"v\":1}");
        run(&core, fake.now_ms + 1);
        CHECK(fake.requests == before + 1);
        char url[LINK_URL_MAX];
        snprintf(url, sizeof(url), SERVER "%s", VIEWS[i].path);
        CHECK_STR(fake.req[before].url, url);
        CHECK(fake.req[before].timeout_ms == 0); /* The adapter's 10 s. */
        CHECK(!fake.req[before].post);
        CHECK_STR(fake.req[before].bearer, TOKEN);
        CHECK(fake.pub[pub].doc == VIEWS[i].doc);
        CHECK_STR(fake.pub[pub].subject != NULL ? fake.pub[pub].subject : "", VIEWS[i].subject);
    }
    /* The same screen again: nothing new until its next poll. */
    sentinel_want_t same = {.doc = SENTINEL_DOC_READINESS};
    link_core_set_view(&core, &same, fake.now_ms);
    size_t before = fake.requests;
    run(&core, fake.now_ms + 1000);
    CHECK(fake.requests == before);
    /* Then with the summary and what to say, on the poll interval. */
    answer(200, SUMMARY_OK);
    answer(200, NO_ITEMS);
    answer(200, "{\"v\":1,\"items\":[]}");
    run(&core, fake.now_ms + 15000);
    CHECK(fake.requests == before + 3);
    CHECK_STR(fake.req[before + 2].url, SERVER "/api/v1/device/readiness");

    /* More needs no document; an unsafe subject is never put in a path. */
    sentinel_want_t none = {.doc = SENTINEL_DOC_COUNT};
    link_core_set_view(&core, &none, fake.now_ms);
    before = fake.requests;
    run(&core, fake.now_ms + 1000);
    CHECK(fake.requests == before);
    sentinel_want_t bad = {.doc = SENTINEL_DOC_SYSTEM};
    snprintf(bad.subject, sizeof(bad.subject), "host/../../admin");
    link_core_set_view(&core, &bad, fake.now_ms);
    run(&core, fake.now_ms + 1000);
    snprintf(bad.subject, sizeof(bad.subject), "disk/host_1");
    link_core_set_view(&core, &bad, fake.now_ms);
    run(&core, fake.now_ms + 1000);
    bad.doc = SENTINEL_DOC_INCIDENT;
    snprintf(bad.subject, sizeof(bad.subject), "inc?x=1");
    link_core_set_view(&core, &bad, fake.now_ms);
    run(&core, fake.now_ms + 1000);
    CHECK(fake.requests == before);

    /* REFRESH: the summary now. */
    link_core_refresh(&core, fake.now_ms);
    answer(200, SUMMARY_OK);
    run(&core, fake.now_ms + 1);
    CHECK(fake.requests == before + 1);
    CHECK_STR(fake.req[before].url, SERVER "/api/v1/device/summary");
}

static void test_recheck(void)
{
    link_core_t core;
    link_settings_t s;
    start_paired(&core, &s);
    answer(200, SUMMARY_OK);
    answer(200, NO_ITEMS);
    answer(200, "{\"v\":1,\"items\":[]}");
    run(&core, fake.now_ms);
    CHECK(link_core_recheck(&core, "lab-server-1", fake.now_ms));
    CHECK(!link_core_ack(&core, "inc_1", fake.now_ms)); /* One action at a time. */
    answer(200, "{\"v\":1,\"items\":[{\"name\":\"lab-server-1\"}]}");
    answer(200, SUMMARY_OK);
    const size_t before = fake.requests, pub = fake.published;
    run(&core, fake.now_ms + 1);
    CHECK(fake.requests == before + 2);
    CHECK(fake.req[before].post);
    CHECK_STR(fake.req[before].url, SERVER "/api/v1/device/readiness/lab-server-1/run");
    CHECK_STR(fake.req[before].body, "{}");
    CHECK(fake.req[before].timeout_ms == LINK_RECHECK_TIMEOUT_MS); /* It runs the checks first. */
    CHECK(fake.pub[pub].doc == SENTINEL_DOC_RECHECK && fake.pub[pub].http_status == 200);
    CHECK_STR(fake.pub[pub].subject, "lab-server-1");
    CHECK_STR(fake.req[before + 1].url, SERVER "/api/v1/device/summary"); /* At once after. */
    /* A name that is not safe, or no Wi-Fi: refused at once, without a request. */
    CHECK(link_core_recheck(&core, "a/b", fake.now_ms));
    CHECK(fake.pub[pub + 2].doc == SENTINEL_DOC_RECHECK && fake.pub[pub + 2].http_status == 404);
    link_core_wifi_event(&core, LINK_WIFI_DISCONNECTED, LINK_WIFI_REASON_LOST, fake.now_ms);
    CHECK(link_core_recheck(&core, "lab-server-1", fake.now_ms));
    CHECK(fake.pub[pub + 3].doc == SENTINEL_DOC_RECHECK && fake.pub[pub + 3].http_status == 0);
    CHECK(fake.requests == before + 2);
}

/* Spoken alerts never hold up polling; memory per poll and per clip ------------------- */

/* The player as the device wires it: clips fetched into heap buffers (one per slot), handed
 * over when a batch starts, freed when the player answers or when the core drops them. */
static struct {
    uint8_t *slot[SENTINEL_VOICE_ITEMS];
    uint8_t *playing[SENTINEL_VOICE_ITEMS];
    long live;     /* Clip buffers not freed yet. */
    long fetched;  /* Clip buffers ever allocated. */
    bool busy;     /* A batch is with the player. */
    uint32_t id;
} clips;

static void clips_free(uint8_t **buf)
{
    for (size_t i = 0; i < SENTINEL_VOICE_ITEMS; ++i) {
        if (buf[i] != NULL) {
            free(buf[i]);
            buf[i] = NULL;
            clips.live--;
        }
    }
}

static void fetch_clip_heap(void *ctx, const link_request_t *rq, uint8_t slot, link_response_t *resp)
{
    fetch_clip(ctx, rq, slot, resp);
    if (resp->status == 200 && !resp->too_large && resp->body_len > 0 && slot < SENTINEL_VOICE_ITEMS) {
        uint8_t *bytes = malloc(resp->body_len);
        memcpy(bytes, resp->body, resp->body_len);
        if (clips.slot[slot] != NULL) {
            free(clips.slot[slot]);
            clips.live--;
        }
        clips.slot[slot] = bytes;
        clips.live++;
        clips.fetched++;
    }
    resp->body = NULL; /* The bytes are the player's, not a reply. */
}

static bool play_heap(void *ctx, const sentinel_voice_play_t *batch)
{
    if (!play(ctx, batch) || clips.busy) {
        return false; /* Not taken: the core drops them. */
    }
    for (size_t i = 0; i < SENTINEL_VOICE_ITEMS; ++i) {
        clips.playing[i] = clips.slot[i];
        clips.slot[i] = NULL;
    }
    clips.busy = true;
    clips.id = batch->id;
    return true;
}

static void drop_heap(void *ctx)
{
    drop_clips(ctx);
    clips_free(clips.slot);
}

/* The player finishes (on its own task on the device): frees what it played, then answers. */
static void player_done(link_core_t *core, bool ok, const char *error)
{
    if (!clips.busy) {
        return;
    }
    clips_free(clips.playing);
    clips.busy = false;
    link_core_played(core, clips.id, ok, error, fake.now_ms);
}

static const link_ops_t HEAP_OPS = {
    .http = http, .save = save, .publish = publish, .wifi_connect = wifi_connect, .wifi_disconnect = wifi_disconnect,
    .fetch_clip = fetch_clip_heap, .play = play_heap, .stop = stop, .drop_clips = drop_heap, .save_voice = save_voice,
};

static void start_with_player(link_core_t *core, link_settings_t *s)
{
    reset();
    clips_free(clips.slot);
    clips_free(clips.playing);
    memset(&clips, 0, sizeof(clips));
    *s = settings(SERVER, NULL);
    link_store_t st = paired_store(SERVER, TOKEN, "ABCD-EFGH");
    link_core_init(core, &HEAP_OPS, s, &st, 0);
    wifi_up(core);
}

static size_t count_requests(const char *path, int64_t from_ms, int64_t to_ms)
{
    size_t n = 0;
    for (size_t i = 0; i < fake.requests && i < 256; ++i) {
        if (strcmp(fake.req[i].url, path) == 0 && fake.req[i].at_ms >= from_ms && fake.req[i].at_ms <= to_ms) {
            n++;
        }
    }
    return n;
}

/* A 90 s batch: the summary and the shown screen's document every 15 s while it plays,
 * nothing waits for the player, and the confirmation goes first once it answers. */
static void test_voice_does_not_block(void)
{
    link_core_t core;
    link_settings_t s;
    start_with_player(&core, &s);
    const int64_t t0 = fake.now_ms;
    answer(200, SUMMARY_OK);
    answer(200, TWO_ITEMS);
    answer(200, "MP3A");
    answer(200, "MP3B");
    answer(200, SUMMARY_OK); /* systems */
    run(&core, t0);
    CHECK(fake.plays == 1 && clips.busy && clips.live == 2);
    const int64_t playing_from = fake.now_ms;
    /* While it plays: the step never sleeps past the next poll. */
    for (int i = 0; i < 12; ++i) {
        answer(200, SUMMARY_OK);
    }
    const int64_t until = playing_from + 6 * 15000;
    for (int guard = 0; guard < 1000; ++guard) {
        const int64_t next = link_core_step(&core, fake.now_ms);
        CHECK(next <= fake.now_ms + (int64_t)LINK_POLL_DEFAULT_MS);
        if (next <= fake.now_ms) {
            continue;
        }
        if (next > until) {
            fake.now_ms = until;
            break;
        }
        fake.now_ms = next;
    }
    const int64_t playing_to = fake.now_ms;
    CHECK(count_requests(SERVER "/api/v1/device/summary", playing_from + 1, playing_to) == 6);
    CHECK(count_requests(SERVER "/api/v1/device/systems", playing_from + 1, playing_to) == 6);
    CHECK(count_requests(SERVER "/api/v1/device/voice", playing_from + 1, playing_to) == 0);
    sentinel_voice_status_t vs;
    link_core_voice_status(&core, &vs);
    CHECK(vs.speaking);

    /* The player answers between two polls: confirmed at once, then what to say next. */
    fake.now_ms += 1000;
    player_done(&core, true, NULL);
    CHECK(clips.live == 0);
    const size_t before = fake.requests;
    answer(200, "{\"v\":1,\"recorded\":2}");
    answer(200, NO_ITEMS);
    run(&core, fake.now_ms);
    CHECK(fake.requests == before + 2);
    CHECK_STR(fake.req[before].url, SERVER "/api/v1/device/voice/played");
    CHECK_STR(fake.req[before].body, "{\"ids\":[21,22],\"ok\":true}");
    CHECK(fake.req[before].at_ms == fake.now_ms);
    CHECK_STR(fake.req[before + 1].url, SERVER "/api/v1/device/voice");
    link_core_voice_status(&core, &vs);
    CHECK(!vs.speaking && vs.last_ok);
}

/* Every clip buffer is freed: played, stopped by voice off, refused by the speaker, cut by
 * Wi-Fi, timed out (the player's late answer frees it), cancelled while fetching. */
static void test_clip_memory(void)
{
    link_core_t core;
    link_settings_t s;

    for (int round = 0; round < 3; ++round) { /* Played, three batches in a row. */
        if (round == 0) {
            start_with_player(&core, &s);
        }
        answer(200, SUMMARY_OK);
        answer(200, round == 0 ? TWO_ITEMS : round == 1 ? "{\"v\":1,\"items\":[{\"id\":41,\"chime\":\"warning\","
               "\"clip\":\"" CLIP_A "\"}]}" : "{\"v\":1,\"items\":[{\"id\":42,\"clip\":\"" CLIP_B "\"}]}");
        answer(200, "MP3A");
        if (round == 0) {
            answer(200, "MP3B");
        }
        answer(200, SUMMARY_OK);
        run(&core, fake.now_ms);
        CHECK(clips.busy && clips.live == (round == 0 ? 2 : 1));
        fake.now_ms += 5000;
        player_done(&core, true, NULL);
        CHECK(clips.live == 0);
        answer(200, "{\"v\":1,\"recorded\":1}");
        answer(200, NO_ITEMS);
        run(&core, fake.now_ms);
        fake.now_ms += LINK_POLL_DEFAULT_MS; /* The next batch on the next poll. */
    }
    CHECK(clips.fetched == 4 && clips.live == 0);

    /* Voice off while it plays: stopped; the player frees the clips when it answers. */
    start_with_player(&core, &s);
    answer(200, SUMMARY_OK);
    answer(200, TWO_ITEMS);
    answer(200, "MP3A");
    answer(200, "MP3B");
    answer(200, SUMMARY_OK);
    run(&core, fake.now_ms);
    CHECK(clips.live == 2);
    link_core_set_voice(&core, false, 100, fake.now_ms);
    CHECK(fake.stops == 1);
    player_done(&core, false, "stopped on the board");
    CHECK(clips.live == 0);

    /* The speaker refuses the batch: the core drops the clips. */
    start_with_player(&core, &s);
    fake.play_fails = true;
    answer(200, SUMMARY_OK);
    answer(200, TWO_ITEMS);
    answer(200, "MP3A");
    answer(200, "MP3B");
    answer(200, "{\"v\":1,\"recorded\":2}");
    answer(200, NO_ITEMS);
    answer(200, SUMMARY_OK);
    run(&core, fake.now_ms);
    CHECK(fake.drops >= 1 && clips.fetched == 2 && clips.live == 0);

    /* Voice off while the clips are fetched: dropped before they ever play. */
    start_with_player(&core, &s);
    answer(200, SUMMARY_OK);
    answer(200, TWO_ITEMS);
    answer(200, "MP3A");
    link_core_step(&core, fake.now_ms);
    link_core_step(&core, fake.now_ms);
    link_core_step(&core, fake.now_ms);
    CHECK(clips.live == 1 && !clips.busy);
    link_core_set_voice(&core, false, 100, fake.now_ms);
    CHECK(clips.live == 0 && fake.plays == 0);

    /* Wi-Fi drops after the first clip: the chime and that clip play, then all is freed. */
    start_with_player(&core, &s);
    answer(200, SUMMARY_OK);
    answer(200, TWO_ITEMS);
    answer(200, "MP3A");
    link_core_step(&core, fake.now_ms);
    link_core_step(&core, fake.now_ms);
    link_core_step(&core, fake.now_ms);
    link_core_wifi_event(&core, LINK_WIFI_DISCONNECTED, LINK_WIFI_REASON_NONE, fake.now_ms);
    link_core_step(&core, fake.now_ms);
    CHECK(clips.busy && fake.play.clips == 1 && clips.live == 1);
    player_done(&core, true, NULL);
    CHECK(clips.live == 0);

    /* The player never answers: after 200 s the batch is reported failed and the player
     * stopped; its late answer still frees the clips, and the next batch can start. */
    start_with_player(&core, &s);
    answer(200, SUMMARY_OK);
    answer(200, TWO_ITEMS);
    answer(200, "MP3A");
    answer(200, "MP3B");
    answer(200, SUMMARY_OK);
    run(&core, fake.now_ms);
    const int64_t started = fake.now_ms;
    fake.responder = NULL;
    for (int i = 0; i < 40; ++i) {
        answer(200, i % 2 == 0 ? SUMMARY_OK : SUMMARY_OK);
    }
    answer(200, "{\"v\":1,\"recorded\":2}");
    run(&core, started + SENTINEL_VOICE_PLAY_TIMEOUT_MS + 1);
    CHECK(fake.stops == 1 && clips.live == 2);
    player_done(&core, false, "stopped on the board");
    CHECK(clips.live == 0);
}

/* The bytes the code under test holds in cJSON trees (the device sends them to PSRAM). */
static struct {
    long live, calls, peak_live;
    size_t bytes, peak_bytes;
} json;

static void *json_malloc(size_t size)
{
    size_t *block = malloc(2 * sizeof(size_t) + size);
    if (block == NULL) {
        return NULL;
    }
    block[0] = size;
    json.live++;
    json.calls++;
    json.bytes += size;
    json.peak_live = json.live > json.peak_live ? json.live : json.peak_live;
    json.peak_bytes = json.bytes > json.peak_bytes ? json.bytes : json.peak_bytes;
    return block + 2;
}

static void json_free(void *ptr)
{
    if (ptr != NULL) {
        size_t *block = (size_t *)ptr - 2;
        json.live--;
        json.bytes -= block[0];
        free(block);
    }
}

#if defined(__SANITIZE_ADDRESS__)
#define UNDER_ASAN 1
#elif defined(__has_feature)
#if __has_feature(address_sanitizer)
#define UNDER_ASAN 1
#endif
#endif

/* Bytes the process holds on its heap; 0 where the host cannot say (or under ASan, whose
 * quarantine keeps freed blocks counted). */
static size_t heap_in_use(void)
{
#if defined(UNDER_ASAN)
    return 0;
#elif defined(__APPLE__)
    malloc_statistics_t stats;
    malloc_zone_statistics(NULL, &stats);
    return stats.size_in_use;
#elif defined(__GLIBC__) && (__GLIBC__ > 2 || (__GLIBC__ == 2 && __GLIBC_MINOR__ >= 33))
    return mallinfo2().uordblks;
#else
    return 0;
#endif
}

static char *poll_summary, *poll_systems, *poll_incidents, *poll_incident;

static int poll_responder(const char *path, const char **body)
{
    if (strcmp(path, "/api/v1/device/summary") == 0) {
        *body = poll_summary;
    } else if (strcmp(path, "/api/v1/device/systems") == 0) {
        *body = poll_systems;
    } else if (strcmp(path, "/api/v1/device/incidents") == 0) {
        *body = poll_incidents;
    } else if (strncmp(path, "/api/v1/device/incidents/", 25) == 0) {
        *body = poll_incident;
    } else {
        *body = NO_ITEMS; /* What to say: nothing. */
    }
    return 200;
}

/* Two hours of polls with the real model: every reply's tree is freed before the next
 * step, nothing stays behind, and the transient peak per poll is reported. */
static void test_poll_memory(void)
{
    poll_summary = read_fixture("critical", "summary.json");
    poll_systems = read_fixture("critical", "systems.json");
    poll_incidents = read_fixture("critical", "incidents.json");
    poll_incident = read_fixture("critical", "incident-inc_7e8f9a01.json");
    cJSON_Hooks hooks = {.malloc_fn = json_malloc, .free_fn = json_free};
    cJSON_InitHooks(&hooks);
    fake.model = sentinel_model_create();
    link_core_t core;
    link_settings_t s;
    start_paired(&core, &s);
    fake.responder = poll_responder;
    static const sentinel_want_t VIEWS[] = {
        {.doc = SENTINEL_DOC_SYSTEMS}, {.doc = SENTINEL_DOC_INCIDENTS}, {.doc = SENTINEL_DOC_INCIDENT, .subject = "inc_7e8f9a01"},
    };
    size_t baseline = 0;
    long calls_after_warmup = 0;
    bool clean = true;
    const int polls = 480; /* 2 h at 15 s */
    for (int i = 0; i < polls; ++i) {
        if (i % 40 == 0) {
            link_core_set_view(&core, &VIEWS[(i / 40) % 3], fake.now_ms);
        }
        const int64_t until = fake.now_ms + LINK_POLL_DEFAULT_MS;
        while (fake.now_ms < until) {
            const int64_t next = link_core_step(&core, fake.now_ms);
            clean = clean && json.live == 0; /* Each tree is gone when the step returns. */
            fake.now_ms = next > until ? until : next > fake.now_ms ? next : fake.now_ms + 1;
        }
        if (i == 120) { /* Warm: every document and view seen at least once. */
            baseline = heap_in_use();
            calls_after_warmup = json.calls;
        }
    }
    CHECK(clean && json.live == 0 && json.bytes == 0);
    const size_t after = heap_in_use();
    CHECK(baseline == 0 || after <= baseline);
    printf("per poll (summary, what to say, the screen's document): cJSON peak %zu bytes in %ld blocks, "
           "%.0f allocations per poll; process heap %zu -> %zu bytes after %d more polls\n",
           json.peak_bytes, json.peak_live, (double)(json.calls - calls_after_warmup) / (polls - 121), baseline, after,
           polls - 121);
    fake.responder = NULL;
    sentinel_model_destroy(fake.model);
    fake.model = NULL;
    cJSON_InitHooks(NULL);
    free(poll_summary);
    free(poll_systems);
    free(poll_incidents);
    free(poll_incident);
}

int main(void)
{
    test_url();
    test_code_and_headers();
    test_modes();
    test_pairing_success();
    test_pairing_refused();
    test_pairing_retries();
    test_polling();
    test_polling_errors();
    test_wifi();
    test_stale_end_to_end();
    test_voice();
    test_ack();
    test_views();
    test_recheck();
    test_voice_does_not_block();
    test_clip_memory();
    test_poll_memory();
    if (failures != 0) {
        fprintf(stderr, "%d check(s) failed\n", failures);
        return 1;
    }
    printf("sentinel link: all checks passed\n");
    return 0;
}

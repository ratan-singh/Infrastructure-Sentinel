// SPDX-License-Identifier: Apache-2.0
/* Host tests for the Sentinel model: committed synthetic fixtures plus
 * hand-made replies for the failure, staleness and bounds cases. */

#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "sentinel_version.h"
#include "sentinel_model.h"

static int failures;

#define CHECK(cond)                                                              \
    do {                                                                         \
        if (!(cond)) {                                                           \
            fprintf(stderr, "%s:%d: CHECK failed: %s\n", __FILE__, __LINE__, #cond); \
            failures++;                                                          \
        }                                                                        \
    } while (0)

#define CHECK_STR(actual, expected)                                                         \
    do {                                                                                    \
        if (strcmp((actual), (expected)) != 0) {                                            \
            fprintf(stderr, "%s:%d: \"%s\" != \"%s\"\n", __FILE__, __LINE__, (actual), (expected)); \
            failures++;                                                                     \
        }                                                                                   \
    } while (0)

static char *read_file(const char *variant, const char *name, size_t *out_len)
{
    char path[512];
    snprintf(path, sizeof(path), "%s/%s/%s", FIXTURES_DIR, variant, name);
    FILE *file = fopen(path, "rb");
    if (file == NULL) {
        fprintf(stderr, "missing fixture %s\n", path);
        exit(2);
    }
    fseek(file, 0, SEEK_END);
    const long size = ftell(file);
    fseek(file, 0, SEEK_SET);
    char *data = malloc((size_t)size + 1);
    if (data == NULL || fread(data, 1, (size_t)size, file) != (size_t)size) {
        exit(2);
    }
    fclose(file);
    data[size] = '\0';
    *out_len = (size_t)size;
    return data;
}

static bool feed_text(sentinel_model_t *model, sentinel_doc_t doc, const char *json, int64_t now_ms)
{
    const sentinel_reply_t reply = {.doc = doc, .http_status = 200, .body = json, .body_len = strlen(json)};
    return sentinel_model_apply(model, &reply, now_ms);
}

static void feed_fixture(sentinel_model_t *model, const char *variant, int64_t now_ms)
{
    static const struct {
        sentinel_doc_t doc;
        const char *file;
    } docs[] = {
        {SENTINEL_DOC_SUMMARY, "summary.json"},
        {SENTINEL_DOC_SYSTEMS, "systems.json"},
        {SENTINEL_DOC_VOICE, "voice.json"},
    };
    for (size_t i = 0; i < sizeof(docs) / sizeof(docs[0]); ++i) {
        size_t len = 0;
        char *body = read_file(variant, docs[i].file, &len);
        const sentinel_reply_t reply = {.doc = docs[i].doc, .http_status = 200, .body = body, .body_len = len};
        CHECK(sentinel_model_apply(model, &reply, now_ms));
        free(body);
    }
}

static void fail(sentinel_model_t *model, sentinel_doc_t doc, int status, int64_t now_ms)
{
    const sentinel_reply_t reply = {.doc = doc, .http_status = status, .transport_error = "timed out"};
    CHECK(!sentinel_model_apply(model, &reply, now_ms));
}

static void test_critical(void)
{
    sentinel_model_t *model = sentinel_model_create();
    feed_fixture(model, "critical", 1000);
    sentinel_home_view_t v;
    sentinel_model_home(model, 7000, &v);
    CHECK(v.conn == SENTINEL_CONN_LIVE && v.live);
    CHECK(v.host_count == 7 && v.service_count == 11);
    CHECK(v.host_level[0] == SENTINEL_LEVEL_CRIT);
    for (int i = 1; i < 7; ++i) {
        CHECK(v.host_level[i] == SENTINEL_LEVEL_OK);
    }
    for (int i = 0; i < 11; ++i) {
        CHECK(v.service_level[i] == SENTINEL_LEVEL_OK);
    }
    CHECK_STR(v.big, "17");
    CHECK_STR(v.of_text, "OF 18 HEALTHY");
    CHECK_STR(v.chip, "1 CRITICAL - ACK");
    CHECK(v.chip_level == SENTINEL_LEVEL_CRIT);
    CHECK(v.callout.visible && v.callout.leader);
    CHECK_STR(v.callout.name, "LAB-SERVER-3");
    CHECK_STR(v.callout.detail, "temperature 90 C");
    CHECK(v.callout.name_level == SENTINEL_LEVEL_CRIT && v.callout.target_kind == SENTINEL_TARGET_HOST);
    CHECK_STR(v.callout.target_id, "host_1a2b0002");
    CHECK_STR(v.voice, "ON - LISTENING");
    CHECK_STR(v.readout[SENTINEL_READOUT_HOSTS].text, "6/7");
    CHECK(v.readout[SENTINEL_READOUT_HOSTS].level == SENTINEL_LEVEL_CRIT);
    CHECK_STR(v.readout[SENTINEL_READOUT_SERVICES].text, "11/11");
    CHECK(v.readout[SENTINEL_READOUT_SERVICES].level == SENTINEL_LEVEL_OK);
    CHECK_STR(v.readout[SENTINEL_READOUT_READY].text, "4/5");
    CHECK(v.readout[SENTINEL_READOUT_READY].level == SENTINEL_LEVEL_WARN);
    CHECK_STR(v.footer, "Updated 6 s ago - v" SENTINEL_CONSOLE_VERSION);
    CHECK(v.footer_level == SENTINEL_LEVEL_NONE);
    CHECK(v.open_incidents == 1 && v.badge_level == SENTINEL_LEVEL_CRIT);
    sentinel_model_destroy(model);
}

static void test_healthy_and_warnings(void)
{
    sentinel_model_t *model = sentinel_model_create();
    feed_fixture(model, "healthy", 0);
    sentinel_home_view_t v;
    sentinel_model_home(model, 100, &v);
    CHECK_STR(v.chip, "ALL CLEAR");
    CHECK(v.chip_level == SENTINEL_LEVEL_OK);
    CHECK(!v.callout.visible && !v.callout.leader);
    CHECK_STR(v.big, "18");
    CHECK(v.open_incidents == 0);
    CHECK(v.readout[SENTINEL_READOUT_READY].level == SENTINEL_LEVEL_OK);
    sentinel_model_destroy(model);

    model = sentinel_model_create();
    feed_fixture(model, "warnings", 0);
    sentinel_model_home(model, 100, &v);
    CHECK_STR(v.chip, "3 OPEN");
    CHECK(v.chip_level == SENTINEL_LEVEL_WARN && v.badge_level == SENTINEL_LEVEL_WARN);
    CHECK(v.callout.name_level == SENTINEL_LEVEL_WARN);
    CHECK_STR(v.callout.name, "BUILD-MAC-1");
    CHECK_STR(v.callout.detail, "disk 91%");
    CHECK(v.readout[SENTINEL_READOUT_HOSTS].level == SENTINEL_LEVEL_WARN);
    CHECK(v.readout[SENTINEL_READOUT_SERVICES].level == SENTINEL_LEVEL_WARN);
    CHECK(sentinel_model_poll_ms(model) == 5000);
    sentinel_model_destroy(model);
}

/* Not live: everything grey, the last counts kept, the chip names the staleness. */
static void test_stale_and_no_data(void)
{
    sentinel_model_t *model = sentinel_model_create();
    feed_fixture(model, "warnings", 0); /* poll 5 s, stale 10 s */
    fail(model, SENTINEL_DOC_SUMMARY, 0, 5000);
    sentinel_home_view_t v;
    sentinel_model_home(model, 9000, &v);
    CHECK(v.conn == SENTINEL_CONN_LIVE);
    CHECK_STR(v.footer, "Last try failed: Cannot reach Sentinel: timed out");
    CHECK(v.footer_level == SENTINEL_LEVEL_WARN);
    sentinel_model_home(model, 12500, &v);
    CHECK(v.conn == SENTINEL_CONN_STALE && !v.live);
    CHECK_STR(v.chip, "STALE 12 S");
    CHECK(v.chip_level == SENTINEL_LEVEL_WARN);
    CHECK_STR(v.of_text, "OF 18 - LAST KNOWN");
    CHECK(v.host_count == 7);
    for (int i = 0; i < v.host_count; ++i) {
        CHECK(v.host_level[i] == SENTINEL_LEVEL_NONE);
    }
    CHECK(!v.callout.visible);
    CHECK(v.readout[SENTINEL_READOUT_HOSTS].level == SENTINEL_LEVEL_NONE);
    sentinel_model_home(model, 200000, &v);
    CHECK_STR(v.chip, "STALE 3 MIN");
    sentinel_model_destroy(model);

    model = sentinel_model_create();
    sentinel_model_home(model, 0, &v);
    CHECK(v.conn == SENTINEL_CONN_WAITING);
    CHECK_STR(v.chip, "CONNECTING");
    CHECK_STR(v.big, "-");
    CHECK_STR(v.footer, "v" SENTINEL_CONSOLE_VERSION);
    fail(model, SENTINEL_DOC_SUMMARY, 401, 10);
    sentinel_model_home(model, 20, &v);
    CHECK(v.conn == SENTINEL_CONN_NO_DATA);
    CHECK_STR(v.chip, "NO DATA");
    CHECK(v.chip_level == SENTINEL_LEVEL_CRIT && v.footer_level == SENTINEL_LEVEL_CRIT);
    CHECK_STR(v.footer, "Device token rejected (HTTP 401) - pair the board again");
    CHECK(v.host_count == 0 && v.service_count == 0);
    sentinel_model_destroy(model);
}

static sentinel_setup_status_t setup_of(sentinel_setup_t state, const char *detail, const char *problem,
                                        int64_t retry_at_ms)
{
    sentinel_setup_status_t status = {.state = state, .retry_at_ms = retry_at_ms};
    snprintf(status.detail, sizeof(status.detail), "%s", detail);
    snprintf(status.problem, sizeof(status.problem), "%s", problem);
    return status;
}

static void test_setup_and_voice(void)
{
    sentinel_model_t *model = sentinel_model_create();
    sentinel_setup_status_t status = setup_of(SENTINEL_SETUP_UNCONFIGURED, "", "", 0);
    sentinel_model_set_setup(model, &status);
    sentinel_home_view_t v;
    sentinel_model_home(model, 0, &v);
    CHECK(v.conn == SENTINEL_CONN_SETUP && !v.live);
    CHECK_STR(v.chip, "NOT CONFIGURED");
    CHECK(v.chip_level == SENTINEL_LEVEL_WARN);
    CHECK(!v.callout.visible); /* The guide sits inside the rings, not at two o'clock. */
    CHECK(v.setup.visible);
    CHECK_STR(v.setup.title, "SET UP SENTINEL");
    CHECK_STR(v.setup.line[0], "Vibe Mode > Settings");
    CHECK_STR(v.setup.line[2], "sentinel_server");
    CHECK(v.setup.strong[2] && v.setup.strong[3] && !v.setup.strong[0]);
    CHECK_STR(v.big, "");
    CHECK_STR(v.footer, "Get both from Sentinel: Admin > Boards > Pair a board");
    sentinel_model_set_voice(model, false, false);
    sentinel_model_home(model, 0, &v);
    CHECK_STR(v.voice, "OFF");
    CHECK(!v.voice_on);

    /* Pairing with a countdown, the server host in the accent, and the last problem. */
    status = setup_of(SENTINEL_SETUP_PAIRING, "10.0.0.5:8710", "Too many pairing attempts (HTTP 429)", 60000);
    sentinel_model_set_setup(model, &status);
    sentinel_model_home(model, 18200, &v);
    CHECK_STR(v.setup.line[1], "10.0.0.5:8710");
    CHECK(v.setup.strong[1]);
    CHECK_STR(v.setup.line[2], "Retrying in 42 s");
    CHECK_STR(v.footer, "Too many pairing attempts (HTTP 429)");
    CHECK(v.footer_level == SENTINEL_LEVEL_WARN);
    sentinel_model_home(model, 60000, &v);
    CHECK_STR(v.setup.line[2], "Retrying now");

    /* Wi-Fi trouble: the reason, capitalised and cut to fit; control characters dropped. */
    status = setup_of(SENTINEL_SETUP_WIFI_FAILED, "password rejected\x01 by the access point", "", 0);
    sentinel_model_set_setup(model, &status);
    sentinel_model_home(model, 0, &v);
    CHECK(v.setup.visible);
    CHECK_STR(v.setup.line[0], "Password rejected...");
    CHECK_STR(v.setup.line[1], "");
    CHECK_STR(v.chip, "WI-FI FAILED");
    CHECK(v.chip_level == SENTINEL_LEVEL_CRIT);

    /* Rejections are red and say what to do. */
    status = setup_of(SENTINEL_SETUP_CODE_REJECTED, "", "", 0);
    sentinel_model_set_setup(model, &status);
    sentinel_model_home(model, 0, &v);
    CHECK_STR(v.footer, "Code rejected or expired - create a new one in the dashboard");
    CHECK(v.footer_level == SENTINEL_LEVEL_CRIT);
    status = setup_of(SENTINEL_SETUP_TOKEN_REJECTED, "", "", 0);
    sentinel_model_set_setup(model, &status);
    sentinel_model_home(model, 0, &v);
    CHECK_STR(v.setup.title, "PAIR AGAIN");
    CHECK_STR(v.setup.line[3], "sentinel_code");

    /* Every guide line fits the inner ring (gen_home.py's guide layout). */
    for (int state = SENTINEL_SETUP_UNCONFIGURED; state < SENTINEL_SETUP_COUNT; ++state) {
        status = setup_of((sentinel_setup_t)state, "a-very-long-host-name.example.org:8710", "", 1);
        sentinel_model_set_setup(model, &status);
        sentinel_model_home(model, 0, &v);
        CHECK(v.setup.visible && v.conn == SENTINEL_CONN_SETUP);
        CHECK(strlen(v.setup.title) <= 15);
        for (int i = 0; i < SENTINEL_SETUP_LINES; ++i) {
            CHECK(strlen(v.setup.line[i]) <= 22);
        }
    }

    /* Paired, waiting for the first answer: Home itself, with who it is in the footer. */
    status = setup_of(SENTINEL_SETUP_READY, "Paired as lab-board", "", 0);
    sentinel_model_set_setup(model, &status);
    sentinel_model_home(model, 0, &v);
    CHECK(!v.setup.visible && v.conn == SENTINEL_CONN_WAITING);
    CHECK_STR(v.chip, "CONNECTING");
    CHECK_STR(v.footer, "Paired as lab-board - waiting for Sentinel");

    /* Wi-Fi lost after data arrived: no guide; the data goes stale as for any lost link. */
    feed_fixture(model, "warnings", 0); /* poll 5 s, stale 10 s */
    status = setup_of(SENTINEL_SETUP_WIFI_FAILED, "connection lost", "", 2000);
    sentinel_model_set_setup(model, &status);
    sentinel_model_home(model, 1000, &v);
    CHECK(!v.setup.visible && v.conn == SENTINEL_CONN_LIVE);
    sentinel_model_home(model, 11000, &v);
    CHECK(v.conn == SENTINEL_CONN_STALE);
    /* A rejected token takes over even with data: everything grey, the guide in the centre. */
    status = setup_of(SENTINEL_SETUP_TOKEN_REJECTED, "", "", 0);
    sentinel_model_set_setup(model, &status);
    sentinel_model_home(model, 1000, &v);
    CHECK(v.setup.visible && !v.live && v.conn == SENTINEL_CONN_SETUP);
    CHECK(v.host_count == 7 && v.host_level[0] == SENTINEL_LEVEL_NONE);
    CHECK(!v.callout.visible);
    sentinel_model_destroy(model);

    model = sentinel_model_create();
    sentinel_model_set_setup(model, NULL);
    sentinel_model_set_voice(model, true, false);
    sentinel_model_home(model, 0, &v);
    CHECK(!v.setup.visible);
    CHECK_STR(v.voice, "ON - WAITING");
    sentinel_model_set_voice(model, true, true);
    sentinel_model_home(model, 0, &v);
    CHECK_STR(v.voice, "SPEAKING");
    sentinel_model_destroy(model);
}

/* Untrusted replies: wrong version, broken JSON, odd types, oversize and non-ASCII values. */
static void test_untrusted(void)
{
    sentinel_model_t *model = sentinel_model_create();
    CHECK(!feed_text(model, SENTINEL_DOC_SUMMARY, "{\"v\":2}", 0));
    sentinel_home_view_t v;
    sentinel_model_home(model, 0, &v);
    CHECK_STR(v.footer, "Unsupported reply version (this app needs v1)");
    CHECK(!feed_text(model, SENTINEL_DOC_SUMMARY, "{\"v\":1,", 0));
    sentinel_model_home(model, 0, &v);
    CHECK_STR(v.footer, "Unreadable reply from Sentinel");

    /* Only services: an empty host group is not invented; readiness falls back to the list. */
    CHECK(feed_text(model, SENTINEL_DOC_SUMMARY,
                    "{\"v\":1,\"poll_after_s\":1,\"stale_after_s\":\"99999\","
                    "\"services\":{\"total\":3,\"healthy\":\"2\",\"unknown\":1},"
                    "\"readiness\":[{\"verdict\":\"READY\"},{\"verdict\":\"NOT_READY\"},5]}", 0));
    CHECK(sentinel_model_poll_ms(model) == 5000);
    sentinel_model_home(model, 0, &v);
    CHECK_STR(v.readout[SENTINEL_READOUT_HOSTS].text, "-");
    CHECK_STR(v.readout[SENTINEL_READOUT_SERVICES].text, "2/3");
    CHECK(v.readout[SENTINEL_READOUT_SERVICES].level == SENTINEL_LEVEL_NONE);
    CHECK_STR(v.readout[SENTINEL_READOUT_READY].text, "1/2");
    CHECK(v.readout[SENTINEL_READOUT_READY].level == SENTINEL_LEVEL_WARN);
    CHECK_STR(v.chip, "NO INCIDENT DATA");
    /* stale_after_s clamps to 3600 s. */
    sentinel_model_home(model, 3600 * 1000, &v);
    CHECK(v.conn == SENTINEL_CONN_LIVE);
    sentinel_model_home(model, 3600 * 1000 + 1, &v);
    CHECK(v.conn == SENTINEL_CONN_STALE);

    /* 30 hosts: the ring keeps 24; bad ids are skipped; names are cleaned and cut. */
    char systems[8192];
    size_t used = (size_t)snprintf(systems, sizeof(systems),
                                   "{\"v\":1,\"items\":["
                                   "{\"kind\":\"host\",\"id\":\"bad id\",\"state\":\"CRITICAL\"},"
                                   "{\"kind\":\"service\",\"id\":\"svc_1\","
                                   "\"name\":\"caf\\u00e9-a-very-long-service-name\",\"state\":\"WEIRD\"}");
    for (int i = 0; i < 30; ++i) {
        used += (size_t)snprintf(systems + used, sizeof(systems) - used,
                                 ",{\"kind\":\"host\",\"id\":\"h%d\",\"name\":\"h%d\",\"state\":\"HEALTHY\"}", i, i);
    }
    snprintf(systems + used, sizeof(systems) - used, "]}");
    CHECK(feed_text(model, SENTINEL_DOC_SUMMARY, "{\"v\":1,\"hosts\":{\"total\":30}}", 10));
    CHECK(feed_text(model, SENTINEL_DOC_SYSTEMS, systems, 10));
    sentinel_model_home(model, 20, &v);
    CHECK(v.host_count == SENTINEL_RING_MAX && v.service_count == 1);
    CHECK(v.service_level[0] == SENTINEL_LEVEL_NONE);
    CHECK(v.callout.visible && v.callout.name_level == SENTINEL_LEVEL_NONE);
    CHECK_STR(v.callout.name, "CAF?" "?-A-VERY-LONG..."); /* split: "??-" is a trigraph */
    CHECK_STR(v.callout.detail, "UNKNOWN");
    CHECK(v.callout.target_kind == SENTINEL_TARGET_SERVICE);
    sentinel_model_destroy(model);
}

int main(void)
{
    test_critical();
    test_healthy_and_warnings();
    test_stale_and_no_data();
    test_setup_and_voice();
    test_untrusted();
    if (failures != 0) {
        fprintf(stderr, "%d check(s) failed\n", failures);
        return 1;
    }
    printf("sentinel model: all checks passed\n");
    return 0;
}

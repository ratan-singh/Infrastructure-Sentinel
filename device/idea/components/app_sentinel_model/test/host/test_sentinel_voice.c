// SPDX-License-Identifier: Apache-2.0
/* Host tests for spoken alerts and the takeover: the voice state machine (batches,
 * order, confirmation, repeats, failures, on/off, volume, time limits) and the
 * takeover, footer notices and VOICE ALERTS derived by the model. */

#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "sentinel_model.h"
#include "sentinel_voice.h"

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

#define POLL_MS 15000U
#define CLIP_A "/api/v1/device/voice/clips/AAAAAAAAAAAAAAAAAAAAAA.mp3"
#define CLIP_B "/api/v1/device/voice/clips/BBBBBBBBBBBBBBBBBBBBBB.mp3"

static void answer(sentinel_voice_t *v, const char *json, int64_t now_ms)
{
    sentinel_voice_answer(v, 200, json, strlen(json), NULL, POLL_MS, now_ms);
}

/* The next request must be kind (and path, when given); then it is answered with status. */
static void expect_sent(sentinel_voice_t *v, sentinel_voice_req_kind_t kind, const char *path, int status,
                        int64_t now_ms)
{
    sentinel_voice_req_t req;
    CHECK(sentinel_voice_next(v, &req));
    CHECK(req.kind == kind);
    if (path != NULL && req.path != NULL) {
        CHECK_STR(req.path, path);
    }
    sentinel_voice_sent(v, kind, status, status == 0 ? "timed out" : NULL, now_ms);
}

static void expect_report(sentinel_voice_t *v, const char *body)
{
    sentinel_voice_req_t req;
    CHECK(sentinel_voice_next(v, &req));
    CHECK(req.kind == SENTINEL_VOICE_REQ_REPORT);
    if (req.kind == SENTINEL_VOICE_REQ_REPORT) {
        CHECK_STR(req.path, SENTINEL_VOICE_PATH_PLAYED);
        CHECK_STR(req.body, body);
    }
    sentinel_voice_sent(v, SENTINEL_VOICE_REQ_REPORT, 200, NULL, 0);
}

static const char *THREE =
    "{\"v\":1,\"retry_in_s\":0,\"items\":["
    "{\"id\":41,\"event\":\"opened\",\"severity\":\"WARNING\",\"chime\":\"warning\",\"text\":\"WARNING disk 80%\","
    "\"said\":\"A word of caution.\",\"incident\":\"inc_w\",\"clip\":\"" CLIP_A "\"},"
    "{\"id\":42,\"event\":\"opened\",\"severity\":\"CRITICAL\",\"chime\":\"critical\",\"text\":\"CRITICAL board-ping failing\","
    "\"said\":\"Pardon the interruption. Board ping is failing.\",\"incident\":\"inc_c\",\"clip\":\"" CLIP_B "\"},"
    "{\"id\":43,\"event\":\"resolved\",\"severity\":\"WARNING\",\"chime\":\"resolved\",\"text\":\"RESOLVED x\"}]}";

static void test_batch(void)
{
    sentinel_voice_t v;
    sentinel_voice_init(&v, true, 100);
    CHECK(sentinel_voice_poll_due(&v, 0));
    answer(&v, THREE, 1000);
    CHECK(!sentinel_voice_poll_due(&v, 1000 + POLL_MS)); /* Busy with the batch. */

    sentinel_voice_status_t s;
    sentinel_voice_status(&v, &s);
    CHECK(s.speaking);
    CHECK_STR(s.now.key, "41,42,43");
    CHECK_STR(s.now.text, "CRITICAL board-ping failing (+2 more)"); /* The highest chime speaks for it. */
    CHECK_STR(s.now.said, "Pardon the interruption. Board ping is failing.");
    CHECK_STR(s.now.incident, "inc_c");
    CHECK(s.now.level == SENTINEL_LEVEL_CRIT);

    /* Clips in Sentinel's order, each into the next slot; then the batch plays. */
    sentinel_voice_play_t play;
    CHECK(!sentinel_voice_take_play(&v, 1000, &play));
    sentinel_voice_req_t req;
    CHECK(sentinel_voice_next(&v, &req) && req.kind == SENTINEL_VOICE_REQ_CLIP && req.slot == 0);
    expect_sent(&v, SENTINEL_VOICE_REQ_CLIP, CLIP_A, 200, 1100);
    CHECK(sentinel_voice_next(&v, &req) && req.kind == SENTINEL_VOICE_REQ_CLIP && req.slot == 1);
    expect_sent(&v, SENTINEL_VOICE_REQ_CLIP, CLIP_B, 200, 1200);
    CHECK(!sentinel_voice_next(&v, &req));
    CHECK(sentinel_voice_wake_ms(&v, true, 1200) == 1200);
    CHECK(sentinel_voice_take_play(&v, 1300, &play));
    CHECK(play.chime == SENTINEL_CHIME_CRITICAL && play.buzz && play.clips == 2 && play.volume == 100);
    CHECK(!sentinel_voice_take_play(&v, 1300, &play)); /* Once. */
    CHECK(sentinel_voice_wake_ms(&v, true, 1300) == 1300 + SENTINEL_VOICE_PLAY_TIMEOUT_MS);

    sentinel_voice_played(&v, play.id, true, NULL, 9000);
    expect_report(&v, "{\"ids\":[41,42,43],\"ok\":true}");
    sentinel_voice_status(&v, &s);
    CHECK(!s.speaking && s.has_last && s.last_ok && s.last_at_ms == 9000);
    CHECK_STR(s.last.key, "41,42,43");
    CHECK(sentinel_voice_poll_due(&v, 9000)); /* There may be more to say: asked at once. */
}

static void play_through(sentinel_voice_t *v, const char *json, int64_t now_ms, bool ok, const char *error)
{
    answer(v, json, now_ms);
    sentinel_voice_req_t req;
    while (sentinel_voice_next(v, &req) && req.kind == SENTINEL_VOICE_REQ_CLIP) {
        sentinel_voice_sent(v, req.kind, 200, NULL, now_ms);
    }
    sentinel_voice_play_t play;
    CHECK(sentinel_voice_take_play(v, now_ms, &play));
    sentinel_voice_played(v, play.id, ok, error, now_ms + 5000);
}

static void test_repeat_is_confirmed_not_replayed(void)
{
    sentinel_voice_t v;
    sentinel_voice_init(&v, true, 80);
    play_through(&v, THREE, 0, true, NULL);
    expect_report(&v, "{\"ids\":[41,42,43],\"ok\":true}");
    /* The confirmation was lost: Sentinel offers the same items again. */
    answer(&v, THREE, 20000);
    sentinel_voice_play_t play;
    CHECK(!sentinel_voice_take_play(&v, 20000, &play));
    sentinel_voice_status_t s;
    sentinel_voice_status(&v, &s);
    CHECK(!s.speaking);
    expect_report(&v, "{\"ids\":[41,42,43],\"ok\":true}");
    /* A new item beside a repeat: the new one plays, both are confirmed. */
    answer(&v, "{\"v\":1,\"items\":[{\"id\":42,\"chime\":\"critical\",\"severity\":\"CRITICAL\",\"text\":\"CRITICAL a\"},"
           "{\"id\":44,\"chime\":\"warning\",\"severity\":\"WARNING\",\"text\":\"WARNING b\"}]}", 40000);
    sentinel_voice_status(&v, &s);
    CHECK(s.speaking);
    CHECK_STR(s.now.key, "44");
    CHECK_STR(s.now.text, "WARNING b");
    CHECK(sentinel_voice_take_play(&v, 40000, &play));
    CHECK(play.chime == SENTINEL_CHIME_WARNING && !play.buzz && play.clips == 0);
    sentinel_voice_played(&v, play.id, true, NULL, 41000);
    expect_report(&v, "{\"ids\":[44,42],\"ok\":true}");
}

static const char *ONE = "{\"v\":1,\"items\":[{\"id\":50,\"chime\":\"critical\",\"severity\":\"CRITICAL\","
                         "\"text\":\"CRITICAL host down\",\"incident\":\"inc_1\",\"clip\":\"" CLIP_A "\"}]}";

static void test_failures_are_reported_and_retried(void)
{
    sentinel_voice_t v;
    sentinel_voice_init(&v, true, 100);
    play_through(&v, ONE, 0, false, "speaker busy or unavailable: \"app\"\\x");
    expect_report(&v, "{\"ids\":[50],\"ok\":false,\"error\":\"speaker busy or unavailable: 'app''x\"}");
    sentinel_voice_status_t s;
    sentinel_voice_status(&v, &s);
    CHECK(s.has_last && !s.last_ok);
    /* Not remembered: Sentinel retries after 30 s and the board plays it again. */
    play_through(&v, ONE, 30000, true, NULL);
    expect_report(&v, "{\"ids\":[50],\"ok\":true}");

    /* A clip that cannot be fetched: the chime still sounds, the batch is reported failed. */
    sentinel_voice_init(&v, true, 100);
    answer(&v, ONE, 0);
    expect_sent(&v, SENTINEL_VOICE_REQ_CLIP, CLIP_A, 404, 10);
    sentinel_voice_play_t play;
    CHECK(sentinel_voice_take_play(&v, 20, &play));
    CHECK(play.clips == 0 && play.chime == SENTINEL_CHIME_CRITICAL);
    sentinel_voice_played(&v, play.id, true, NULL, 2000);
    expect_report(&v, "{\"ids\":[50],\"ok\":false,\"error\":\"the clip could not be fetched: Not found on Sentinel "
                  "(HTTP 404)\"}");

    /* A long reason is cut to 100 characters. */
    sentinel_voice_init(&v, true, 100);
    char reason[300];
    memset(reason, 'x', sizeof(reason) - 1);
    reason[sizeof(reason) - 1] = '\0';
    play_through(&v, ONE, 0, false, reason);
    sentinel_voice_req_t req;
    CHECK(sentinel_voice_next(&v, &req) && req.kind == SENTINEL_VOICE_REQ_REPORT);
    CHECK(strstr(req.body, "\"error\":\"") != NULL && strlen(strstr(req.body, "\"error\":\"")) == 9 + 100 + 2);

    /* The player never answers: after the time limit the batch is reported failed. */
    sentinel_voice_init(&v, true, 100);
    answer(&v, "{\"v\":1,\"items\":[{\"id\":60,\"chime\":\"critical\",\"severity\":\"CRITICAL\",\"text\":\"CRITICAL x\"}]}",
           0);
    CHECK(sentinel_voice_take_play(&v, 100, &play));
    CHECK(!sentinel_voice_check(&v, 100 + SENTINEL_VOICE_PLAY_TIMEOUT_MS - 1));
    CHECK(sentinel_voice_check(&v, 100 + SENTINEL_VOICE_PLAY_TIMEOUT_MS));
    expect_report(&v, "{\"ids\":[60],\"ok\":false,\"error\":\"the voice player did not finish\"}");
    CHECK(!sentinel_voice_poll_due(&v, 300000)); /* Until the stopped player answers. */
    sentinel_voice_played(&v, play.id, true, NULL, 300000);
    CHECK(sentinel_voice_poll_due(&v, 300000));
    CHECK(!sentinel_voice_next(&v, &req)); /* Its late answer reports nothing. */
}

static void test_on_off_and_volume(void)
{
    sentinel_voice_t v;
    sentinel_voice_init(&v, false, 70);
    sentinel_voice_status_t s;
    sentinel_voice_status(&v, &s);
    CHECK(!s.on && s.volume == SENTINEL_VOICE_DEFAULT_VOLUME);
    CHECK(!sentinel_voice_poll_due(&v, 100000));
    CHECK(sentinel_voice_wake_ms(&v, true, 0) == INT64_MAX);
    CHECK(!sentinel_voice_test(&v));
    answer(&v, ONE, 0); /* An answer while off plays nothing. */
    sentinel_voice_play_t play;
    CHECK(!sentinel_voice_take_play(&v, 0, &play));

    CHECK(!sentinel_voice_set(&v, true, 60, 5000));
    CHECK(sentinel_voice_poll_due(&v, 5000));
    CHECK(!sentinel_voice_set(&v, true, 65, 5000)); /* Not a volume step: kept. */
    sentinel_voice_status(&v, &s);
    CHECK(s.on && s.volume == 60);

    /* Off while fetching: cancelled and reported, nothing to stop yet. */
    answer(&v, ONE, 6000);
    CHECK(sentinel_voice_set(&v, false, 60, 6100));
    expect_report(&v, "{\"ids\":[50],\"ok\":false,\"error\":\"voice turned off on the board\"}");
    sentinel_voice_status(&v, &s);
    CHECK(!s.speaking && !s.has_last);

    /* Off while playing: stopped and reported; the player's late answer is ignored. */
    CHECK(!sentinel_voice_set(&v, true, 80, 7000));
    answer(&v, ONE, 7000);
    sentinel_voice_sent(&v, SENTINEL_VOICE_REQ_CLIP, 200, NULL, 7000);
    CHECK(sentinel_voice_take_play(&v, 7000, &play) && play.volume == 80);
    CHECK(sentinel_voice_set(&v, false, 80, 8000));
    expect_report(&v, "{\"ids\":[50],\"ok\":false,\"error\":\"voice turned off on the board\"}");
    CHECK(!sentinel_voice_set(&v, true, 80, 9000));
    CHECK(!sentinel_voice_poll_due(&v, 9000)); /* The player has not stopped yet. */
    sentinel_voice_played(&v, play.id, true, NULL, 9100);
    sentinel_voice_req_t req;
    CHECK(!sentinel_voice_next(&v, &req));
    CHECK(sentinel_voice_poll_due(&v, 9100));
}

static void test_requests_and_schedule(void)
{
    sentinel_voice_t v;
    sentinel_voice_init(&v, true, 100);
    /* A clip still being made: asked again sooner. */
    answer(&v, "{\"v\":1,\"items\":[],\"retry_in_s\":3}", 1000);
    CHECK(!sentinel_voice_poll_due(&v, 3999) && sentinel_voice_poll_due(&v, 4000));
    CHECK(sentinel_voice_wake_ms(&v, true, 1000) == 4000);
    CHECK(sentinel_voice_wake_ms(&v, false, 1000) == INT64_MAX); /* No summary yet: no poll. */
    /* A failure: asked again on the next poll, and the reason kept. */
    sentinel_voice_answer(&v, 0, NULL, 0, "timed out", POLL_MS, 5000);
    CHECK(!sentinel_voice_poll_due(&v, 5000 + POLL_MS - 1) && sentinel_voice_poll_due(&v, 5000 + POLL_MS));
    sentinel_voice_status_t s;
    sentinel_voice_status(&v, &s);
    CHECK_STR(s.problem, "Cannot reach Sentinel: timed out");
    answer(&v, "{\"v\":2,\"items\":[]}", 30000);
    sentinel_voice_status(&v, &s);
    CHECK_STR(s.problem, "Unreadable answer from Sentinel");
    answer(&v, "{\"v\":1,\"items\":[]}", 40000);
    sentinel_voice_status(&v, &s);
    CHECK_STR(s.problem, "");

    /* A test the owner asked for goes first, then Sentinel is asked at once. */
    CHECK(sentinel_voice_test(&v));
    CHECK(!sentinel_voice_poll_due(&v, 100000));
    expect_sent(&v, SENTINEL_VOICE_REQ_TEST, SENTINEL_VOICE_PATH_TEST, 200, 50000);
    CHECK(sentinel_voice_poll_due(&v, 50000));
    CHECK(sentinel_voice_test(&v));
    expect_sent(&v, SENTINEL_VOICE_REQ_TEST, SENTINEL_VOICE_PATH_TEST, 409, 51000);
    sentinel_voice_status(&v, &s);
    CHECK_STR(s.problem, "Voice alerts are off on Sentinel (dashboard: Notifications)");

    /* Untrusted items: bad ids skipped, odd ids read, text cleaned, bad clips and incidents dropped. */
    sentinel_voice_init(&v, true, 100);
    answer(&v, "{\"v\":1,\"items\":[{\"id\":0},{\"id\":-3},{\"id\":\"abc\"},{\"id\":3e10},"
           "{\"id\":\"77\",\"chime\":\"loud\",\"severity\":\"CRITICAL\",\"text\":\"CRITICAL caf\xc3\xa9\","
           "\"incident\":\"inc 1\",\"clip\":\"/api/v1/device/voice/clips/../x.mp3\"}]}", 0);
    sentinel_voice_status(&v, &s);
    CHECK(s.speaking);
    CHECK_STR(s.now.key, "77");
    CHECK_STR(s.now.text, "CRITICAL caf??");
    CHECK_STR(s.now.incident, "");
    CHECK(s.now.level == SENTINEL_LEVEL_CRIT);
    sentinel_voice_play_t play;
    CHECK(sentinel_voice_take_play(&v, 0, &play));
    CHECK(play.chime == SENTINEL_CHIME_WARNING && play.clips == 0); /* An unknown chime sounds as a warning. */

    /* Remembers the last 64 ids only. */
    sentinel_voice_init(&v, true, 100);
    for (int id = 1; id <= SENTINEL_VOICE_REMEMBERED + 1; ++id) {
        char json[160];
        snprintf(json, sizeof(json), "{\"v\":1,\"items\":[{\"id\":%d,\"chime\":\"test\",\"text\":\"TEST\"}]}", id);
        play_through(&v, json, id * 1000LL, true, NULL);
        sentinel_voice_sent(&v, SENTINEL_VOICE_REQ_REPORT, 200, NULL, 0);
    }
    answer(&v, "{\"v\":1,\"items\":[{\"id\":1,\"chime\":\"test\",\"text\":\"TEST\"}]}", 999000);
    sentinel_voice_status(&v, &s);
    CHECK(s.speaking); /* Forgotten: played again. */
}

/* The model's side: VOICE ALERTS, the takeover and the footer notices. */

static const char *SUMMARY = "{\"v\":1,\"poll_after_s\":15,\"stale_after_s\":60,"
                             "\"hosts\":{\"total\":2,\"healthy\":1,\"critical\":1},\"services\":{\"total\":1,\"healthy\":1},"
                             "\"incidents\":{\"active\":1,\"critical\":1,\"unacknowledged\":1}}";

static sentinel_model_t *live_model(int64_t now_ms)
{
    sentinel_model_t *model = sentinel_model_create();
    const sentinel_reply_t reply = {
        .doc = SENTINEL_DOC_SUMMARY, .http_status = 200, .body = SUMMARY, .body_len = strlen(SUMMARY)
    };
    CHECK(sentinel_model_apply(model, &reply, now_ms));
    return model;
}

static sentinel_voice_status_t speaking(const char *key, const char *text, const char *said, const char *incident)
{
    sentinel_voice_status_t s;
    memset(&s, 0, sizeof(s));
    s.on = true;
    s.volume = 100;
    s.speaking = true;
    snprintf(s.now.key, sizeof(s.now.key), "%s", key);
    snprintf(s.now.text, sizeof(s.now.text), "%s", text);
    snprintf(s.now.said, sizeof(s.now.said), "%s", said);
    snprintf(s.now.incident, sizeof(s.now.incident), "%s", incident);
    s.now.level = SENTINEL_LEVEL_CRIT;
    return s;
}

static void check_heading(const char *text, const char *heading, const char *subject)
{
    sentinel_model_t *model = live_model(0);
    const sentinel_voice_status_t s = speaking("1", text, "", "inc_1");
    sentinel_model_set_voice_status(model, &s);
    sentinel_takeover_view_t t;
    sentinel_model_takeover(model, 0, &t);
    CHECK(t.visible);
    CHECK_STR(t.heading, heading);
    CHECK_STR(t.subject, subject);
    sentinel_model_destroy(model);
}

static void test_takeover_text(void)
{
    check_heading("CRITICAL board-ping failing", "CRITICAL ALERT", "BOARD-PING FAILING");
    check_heading("CRITICAL board-ping failing (escalated)", "ESCALATED TO CRITICAL", "BOARD-PING FAILING");
    check_heading("CRITICAL disk full (again)", "CRITICAL AGAIN", "DISK FULL");
    check_heading("REMINDER lab-server-3 critical - still CRITICAL", "REMINDER - STILL CRITICAL",
                  "LAB-SERVER-3 CRITICAL");
    check_heading("CRITICAL a (+1 more)", "CRITICAL ALERT", "A (+1 MORE)");
    check_heading("CRITICAL x (escalated) (+2 more)", "CRITICAL ALERT", "X (ESCALATED) (+2 MORE)");
    check_heading("board down", "CRITICAL ALERT", "BOARD DOWN");          /* No kind word. */
    check_heading("CRITICAL", "CRITICAL ALERT", "CRITICAL");              /* Nothing after it. */
    check_heading("CRITICAL  ", "CRITICAL ALERT", " ");                   /* %s+ gives one blank to .+ */
    check_heading("REMINDER x - still critical", "REMINDER - STILL CRITICAL", "X - STILL CRITICAL");
    check_heading("CRITICAL x  -  still  WARNING", "CRITICAL ALERT", "X");
    check_heading("CRITICAL x (Escalated)", "CRITICAL ALERT", "X");       /* Matched exactly, stripped anyway. */
    check_heading("CRITICAL a-very-long-host-name-that-goes-on failing", "CRITICAL ALERT", "A-VERY-LONG-HOST-NAME...");

    /* The sentence, wrapped to two lines as on 09-takeover.png. */
    sentinel_model_t *model = live_model(0);
    sentinel_voice_status_t s = speaking("7", "REMINDER lab-server-3 critical - still CRITICAL",
                                         "A gentle reminder: test linux 253 is critical, still critical after 3 hours "
                                         "15 minutes, and no one has acknowledged it yet.", "inc_1");
    sentinel_model_set_voice_status(model, &s);
    sentinel_takeover_view_t t;
    sentinel_model_takeover(model, 0, &t);
    CHECK_STR(t.caption[0], "A gentle reminder: test linux 253 is critical, still");
    CHECK_STR(t.caption[1], "critical after 3 hours 15 minutes, and no one has...");
    CHECK_STR(t.state, "SENTINEL IS SPEAKING");
    s = speaking("8", "CRITICAL x", "Short.", "inc_1");
    sentinel_model_set_voice_status(model, &s);
    sentinel_model_takeover(model, 0, &t);
    CHECK_STR(t.caption[0], "Short.");
    CHECK_STR(t.caption[1], "");
    s = speaking("9", "CRITICAL x", "", "inc_1");
    sentinel_model_set_voice_status(model, &s);
    sentinel_model_takeover(model, 0, &t);
    CHECK_STR(t.caption[0], "");
    sentinel_model_destroy(model);
}

static void test_takeover_lifetime(void)
{
    sentinel_model_t *model = live_model(0);
    sentinel_takeover_view_t t;
    sentinel_model_takeover(model, 0, &t);
    CHECK(!t.visible);

    /* Spoken: shown while speaking, then for 45 s after it played completely. */
    sentinel_voice_status_t s = speaking("12", "CRITICAL host down", "Pardon.", "inc_9");
    sentinel_model_set_voice_status(model, &s);
    sentinel_model_takeover(model, 1000, &t);
    CHECK(t.visible && t.speaking && t.can_ack && t.can_open);
    CHECK_STR(t.close, "LATER");
    CHECK_STR(t.incident, "inc_9");
    CHECK_STR(t.key, "12");
    s.speaking = false;
    s.has_last = true;
    s.last_ok = true;
    s.last_at_ms = 5000;
    s.last = s.now;
    memset(&s.now, 0, sizeof(s.now));
    sentinel_model_set_voice_status(model, &s);
    sentinel_model_takeover(model, 5000 + SENTINEL_TAKEOVER_LINGER_MS - 1, &t);
    CHECK(t.visible && !t.speaking);
    CHECK_STR(t.state, "SENTINEL SAID");
    sentinel_model_takeover(model, 5000 + SENTINEL_TAKEOVER_LINGER_MS, &t);
    CHECK(!t.visible);

    /* A batch that failed does not linger; neither does a warning. */
    s.last_ok = false;
    sentinel_model_set_voice_status(model, &s);
    sentinel_model_takeover(model, 6000, &t);
    CHECK(!t.visible);
    s = speaking("13", "WARNING disk", "", "inc_9");
    s.now.level = SENTINEL_LEVEL_WARN;
    sentinel_model_set_voice_status(model, &s);
    sentinel_model_takeover(model, 6000, &t);
    CHECK(!t.visible);

    /* Later dismisses this batch only; the next critical one shows again. */
    s = speaking("14", "CRITICAL host down", "", "inc_9");
    sentinel_model_set_voice_status(model, &s);
    sentinel_model_takeover(model, 7000, &t);
    CHECK(t.visible);
    sentinel_model_dismiss(model, t.key);
    sentinel_model_takeover(model, 7000, &t);
    CHECK(!t.visible);
    s = speaking("15", "CRITICAL host down (again)", "", "inc_9");
    sentinel_model_set_voice_status(model, &s);
    sentinel_model_takeover(model, 8000, &t);
    CHECK(t.visible);
    CHECK_STR(t.heading, "CRITICAL AGAIN");

    /* Hold to acknowledge needs an incident and live data; otherwise Close. */
    s = speaking("16", "CRITICAL x", "", "");
    sentinel_model_set_voice_status(model, &s);
    sentinel_model_takeover(model, 9000, &t);
    CHECK(t.visible && !t.can_ack && !t.can_open);
    CHECK_STR(t.close, "CLOSE");
    s = speaking("17", "CRITICAL x", "", "inc_2");
    sentinel_model_set_voice_status(model, &s);
    sentinel_model_takeover(model, 61000, &t); /* The summary is 61 s old: stale. */
    CHECK(t.visible && !t.can_ack && t.can_open);
    CHECK_STR(t.close, "CLOSE");

    /* Voice turned off: no speaking batch; nothing invented from bad text. */
    s = speaking("18", "CRITICAL x", "", "../etc");
    s.on = false;
    sentinel_model_set_voice_status(model, &s);
    sentinel_model_takeover(model, 9000, &t);
    CHECK(!t.visible);
    s.on = true;
    sentinel_model_set_voice_status(model, &s);
    sentinel_model_takeover(model, 9000, &t);
    CHECK(t.visible && !t.can_open);
    sentinel_model_destroy(model);
}

static void test_voice_label_and_notices(void)
{
    sentinel_model_t *model = live_model(0);
    const char *voice = "{\"v\":1,\"items\":[]}";
    const sentinel_reply_t heard = {
        .doc = SENTINEL_DOC_VOICE, .http_status = 200, .body = voice, .body_len = strlen(voice)
    };
    CHECK(sentinel_model_apply(model, &heard, 0));
    sentinel_home_view_t v;
    sentinel_voice_status_t s;
    memset(&s, 0, sizeof(s));
    s.on = true;
    sentinel_model_set_voice_status(model, &s);
    sentinel_model_home(model, 1000, &v);
    CHECK_STR(v.voice, "ON - LISTENING");
    s = speaking("1", "CRITICAL x", "", "");
    sentinel_model_set_voice_status(model, &s);
    sentinel_model_home(model, 1000, &v);
    CHECK_STR(v.voice, "SPEAKING");
    s.on = false;
    sentinel_model_set_voice_status(model, &s);
    sentinel_model_home(model, 1000, &v);
    CHECK_STR(v.voice, "OFF");
    CHECK(!v.voice_on);
    s.on = true;
    s.speaking = false;
    sentinel_model_set_voice_status(model, &s);
    sentinel_model_home(model, 200000, &v); /* Not heard for two stale windows. */
    CHECK_STR(v.voice, "ON - WAITING");

    /* Hold to acknowledge: busy, then done or failed, each for 4 s. */
    sentinel_model_ack_sent(model, 1000);
    CHECK(sentinel_model_action_busy(model));
    sentinel_model_home(model, 1000, &v);
    CHECK_STR(v.footer, "Acknowledging...");
    CHECK(v.footer_muted);
    sentinel_model_home(model, 1000 + SENTINEL_NOTICE_MS + 1, &v);
    CHECK_STR(v.footer, "Acknowledging..."); /* Still under way. */
    const char *incident = "{\"v\":1,\"id\":\"inc_1\",\"changed\":true}";
    const sentinel_reply_t done = {
        .doc = SENTINEL_DOC_ACK, .http_status = 200, .body = incident, .body_len = strlen(incident)
    };
    CHECK(sentinel_model_apply(model, &done, 7000));
    CHECK(!sentinel_model_action_busy(model));
    sentinel_model_home(model, 7000, &v);
    CHECK_STR(v.footer, "Acknowledged");
    CHECK(v.footer_level == SENTINEL_LEVEL_OK && !v.footer_muted);
    sentinel_model_home(model, 7000 + SENTINEL_NOTICE_MS, &v);
    CHECK(strncmp(v.footer, "Updated ", 8) == 0);

    sentinel_model_ack_sent(model, 20000);
    const sentinel_reply_t refused = {.doc = SENTINEL_DOC_ACK, .http_status = 409};
    CHECK(!sentinel_model_apply(model, &refused, 21000));
    sentinel_model_home(model, 21000, &v);
    CHECK_STR(v.footer, "Acknowledge failed: Already done or resolved (HTTP 409)");
    CHECK(v.footer_level == SENTINEL_LEVEL_CRIT);
    sentinel_model_destroy(model);
}

int main(void)
{
    test_batch();
    test_repeat_is_confirmed_not_replayed();
    test_failures_are_reported_and_retried();
    test_on_off_and_volume();
    test_requests_and_schedule();
    test_takeover_text();
    test_takeover_lifetime();
    test_voice_label_and_notices();
    if (failures > 0) {
        fprintf(stderr, "%d check(s) failed\n", failures);
        return 1;
    }
    printf("sentinel voice and takeover: all checks passed\n");
    return 0;
}

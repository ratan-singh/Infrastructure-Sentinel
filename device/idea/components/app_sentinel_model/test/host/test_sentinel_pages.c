// SPDX-License-Identifier: Apache-2.0
/* Host tests for the screens behind Home: navigation (main.lua set_view/back/TAB_OF/
 * view_path), parse_metric and wrap (sentinel_base.lua), the documents (host, service,
 * incidents, incident, readiness, a re-check) from the committed synthetic fixtures and
 * hand-made replies, and the views derived from them (sentinel_lab.lua, sentinel_ops.lua). */

#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "sentinel_version.h"
#include "sentinel_model.h"
#include "sentinel_pages.h"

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

static bool feed(sentinel_model_t *model, sentinel_doc_t doc, const char *variant, const char *file,
                 const char *subject, int64_t now_ms)
{
    size_t len = 0;
    char *body = read_file(variant, file, &len);
    const sentinel_reply_t reply = {.doc = doc, .http_status = 200, .body = body, .body_len = len, .subject = subject};
    const bool ok = sentinel_model_apply(model, &reply, now_ms);
    free(body);
    return ok;
}

static bool feed_text(sentinel_model_t *model, sentinel_doc_t doc, const char *json, const char *subject,
                      int64_t now_ms)
{
    const sentinel_reply_t reply = {.doc = doc, .http_status = 200, .body = json, .body_len = strlen(json),
                                    .subject = subject
                                   };
    return sentinel_model_apply(model, &reply, now_ms);
}

static sentinel_model_t *live_model(const char *variant, int64_t now_ms)
{
    sentinel_model_t *model = sentinel_model_create();
    CHECK(model != NULL);
    CHECK(feed(model, SENTINEL_DOC_SUMMARY, variant, "summary.json", NULL, now_ms));
    CHECK(feed(model, SENTINEL_DOC_SYSTEMS, variant, "systems.json", NULL, now_ms));
    return model;
}

/* Navigation ------------------------------------------------------------------------- */

static void test_navigation(void)
{
    sentinel_nav_t nav;
    sentinel_nav_init(&nav);
    CHECK(nav.view == SENTINEL_VIEW_HOME);
    CHECK(sentinel_nav_tab(&nav) == SENTINEL_TAB_HOME);
    CHECK(!sentinel_nav_back(&nav)); /* Home's back leaves the app: nothing changes here. */
    CHECK(nav.view == SENTINEL_VIEW_HOME);

    sentinel_want_t want;
    sentinel_nav_want(&nav, &want);
    CHECK(want.doc == SENTINEL_DOC_SYSTEMS); /* Home and Systems show the systems list. */

    CHECK(sentinel_nav_go(&nav, SENTINEL_VIEW_SYSTEM, SENTINEL_TARGET_HOST, "host_1a2b0002"));
    CHECK(sentinel_nav_tab(&nav) == SENTINEL_TAB_SYSTEMS);
    sentinel_nav_want(&nav, &want);
    CHECK(want.doc == SENTINEL_DOC_SYSTEM);
    CHECK_STR(want.subject, "host/host_1a2b0002");
    CHECK(sentinel_nav_back(&nav));
    CHECK(nav.view == SENTINEL_VIEW_SYSTEMS);
    CHECK(sentinel_nav_back(&nav));
    CHECK(nav.view == SENTINEL_VIEW_HOME);

    CHECK(sentinel_nav_go(&nav, SENTINEL_VIEW_SYSTEM, SENTINEL_TARGET_SERVICE, "chk_5c6d000a"));
    sentinel_nav_want(&nav, &want);
    CHECK_STR(want.subject, "service/chk_5c6d000a");

    /* Unsafe or missing ids are refused and change nothing. */
    const sentinel_nav_t before = nav;
    CHECK(!sentinel_nav_go(&nav, SENTINEL_VIEW_SYSTEM, SENTINEL_TARGET_HOST, "../etc"));
    CHECK(!sentinel_nav_go(&nav, SENTINEL_VIEW_SYSTEM, SENTINEL_TARGET_NONE, "host_1"));
    CHECK(!sentinel_nav_go(&nav, SENTINEL_VIEW_INCIDENT, SENTINEL_TARGET_NONE, NULL));
    CHECK(!sentinel_nav_go(&nav, SENTINEL_VIEW_INCIDENT, SENTINEL_TARGET_NONE, "inc 1"));
    CHECK(!sentinel_nav_go(&nav, SENTINEL_VIEW_PROFILE, SENTINEL_TARGET_NONE, "has space"));
    CHECK(sentinel_nav_same(&nav, &before));

    CHECK(sentinel_nav_go(&nav, SENTINEL_VIEW_INCIDENT, SENTINEL_TARGET_NONE, "inc_7e8f9a01"));
    CHECK(sentinel_nav_tab(&nav) == SENTINEL_TAB_ALERTS);
    sentinel_nav_want(&nav, &want);
    CHECK(want.doc == SENTINEL_DOC_INCIDENT);
    CHECK_STR(want.subject, "inc_7e8f9a01");
    CHECK(sentinel_nav_back(&nav));
    CHECK(nav.view == SENTINEL_VIEW_INCIDENTS);
    sentinel_nav_want(&nav, &want);
    CHECK(want.doc == SENTINEL_DOC_INCIDENTS);

    CHECK(sentinel_nav_go(&nav, SENTINEL_VIEW_PROFILE, SENTINEL_TARGET_NONE, "lab-server-1"));
    CHECK(sentinel_nav_tab(&nav) == SENTINEL_TAB_READY);
    sentinel_nav_want(&nav, &want);
    CHECK(want.doc == SENTINEL_DOC_READINESS); /* A profile is read from the list. */
    CHECK(sentinel_nav_back(&nav));
    CHECK(nav.view == SENTINEL_VIEW_READINESS);

    CHECK(sentinel_nav_go(&nav, SENTINEL_VIEW_SETTINGS, SENTINEL_TARGET_NONE, NULL));
    CHECK(sentinel_nav_tab(&nav) == SENTINEL_TAB_MORE);
    sentinel_nav_want(&nav, &want);
    CHECK(want.doc == SENTINEL_DOC_COUNT); /* More uses the summary. */
    CHECK(sentinel_nav_back(&nav));
    CHECK(nav.view == SENTINEL_VIEW_HOME);
    CHECK(nav.id[0] == '\0');
}

/* parse_metric and wrap ---------------------------------------------------------------------- */

static void test_parse_metric(void)
{
    char value[16], clear[16], name[32];
    double v = 0, c = 0;
    CHECK(sentinel_parse_metric("swap 99.4% (expected < 95% to clear)", value, sizeof(value), &v, clear, sizeof(clear),
                                &c, name, sizeof(name)));
    CHECK_STR(value, "99.4");
    CHECK_STR(clear, "95");
    CHECK_STR(name, "swap");
    CHECK(v > 99.39 && v < 99.41 && c == 95);

    /* The leftmost name followed by a percentage, the first "< N%" as the clear line. */
    CHECK(sentinel_parse_metric("temperature 90 C (expected < 87 C to clear); swap 99.4% (expected < 95% to clear)",
                                value, sizeof(value), &v, clear, sizeof(clear), &c, name, sizeof(name)));
    CHECK_STR(name, "swap");
    CHECK_STR(value, "99.4");
    CHECK_STR(clear, "95");

    /* No name before the number (disk:/): value only; the name is empty ("VALUE" on screen). */
    CHECK(sentinel_parse_metric("disk:/ 91% (expected < 90% to clear)", value, sizeof(value), &v, clear,
                                sizeof(clear), &c, name, sizeof(name)));
    CHECK_STR(value, "91");
    CHECK_STR(name, "");
    CHECK_STR(clear, "90");

    /* A name of several words. */
    CHECK(sentinel_parse_metric("free memory 5%", value, sizeof(value), &v, clear, sizeof(clear), &c, name,
                                sizeof(name)));
    CHECK_STR(name, "free memory");
    CHECK_STR(clear, "");
    CHECK(c < 0);

    /* No percentage at all: not a metric. */
    CHECK(!sentinel_parse_metric("temperature 90 C (expected < 87 C to clear)", value, sizeof(value), &v, clear,
                                 sizeof(clear), &c, name, sizeof(name)));
    CHECK(!sentinel_parse_metric(NULL, NULL, 0, NULL, NULL, 0, NULL, NULL, 0));
    CHECK(!sentinel_parse_metric("50 %", value, sizeof(value), &v, NULL, 0, NULL, NULL, 0)); /* % must follow */
    CHECK(sentinel_parse_metric("12.%", value, sizeof(value), &v, NULL, 0, NULL, NULL, 0));
    CHECK_STR(value, "12.");
}

static void test_wrap(void)
{
    char lines[4][SENTINEL_TEXT_MAX];
    CHECK(sentinel_wrap("one two three four", 9, 4, lines) == 3); /* "three four" is 10 > 9 */
    CHECK_STR(lines[0], "one two");
    CHECK_STR(lines[1], "three");
    CHECK_STR(lines[2], "four");

    CHECK(sentinel_wrap("abcdefghijkl", 5, 4, lines) == 3); /* A long word is cut into pieces. */
    CHECK_STR(lines[0], "abcde");
    CHECK_STR(lines[1], "fghij");
    CHECK_STR(lines[2], "kl");

    CHECK(sentinel_wrap("a\n\nb\n\n", 10, 4, lines) == 3); /* Paragraphs; trailing empty lines go. */
    CHECK_STR(lines[0], "a");
    CHECK_STR(lines[1], "");
    CHECK_STR(lines[2], "b");

    /* Cut to max lines: the last ends in " ..." within the width. */
    CHECK(sentinel_wrap("aaa bbb ccc ddd eee", 7, 2, lines) == 2);
    CHECK_STR(lines[0], "aaa bbb");
    CHECK_STR(lines[1], "ccc ...");

    CHECK(sentinel_wrap("", 10, 3, lines) == 1);
    CHECK_STR(lines[0], "");
    CHECK(sentinel_wrap("caf\xc3\xa9", 10, 3, lines) == 1); /* Non-ASCII becomes '?'. */
    CHECK_STR(lines[0], "caf??");
}

/* Systems ------------------------------------------------------------------------------- */

static void test_systems(void)
{
    sentinel_model_t *model = live_model("critical", 1000);
    sentinel_systems_view_t *view = calloc(1, sizeof(*view));
    sentinel_model_systems(model, 2000, view);
    CHECK(!view->message.visible);
    CHECK(view->hosts == 7 && view->services == 11);
    CHECK_STR(view->host_title, "HOSTS   6/7 HEALTHY");
    CHECK_STR(view->service_title, "SERVICES   11/11 UP");
    CHECK_STR(view->host[0].name, "lab-server-3");
    CHECK_STR(view->host[0].sub, "temperature 90 C");
    CHECK_STR(view->host[0].right, "5 s ago");
    CHECK(view->host[0].level == SENTINEL_LEVEL_CRIT);
    CHECK(view->host[0].kind == SENTINEL_TARGET_HOST);
    CHECK_STR(view->host[0].id, "host_1a2b0002");
    CHECK(view->host[1].level == SENTINEL_LEVEL_OK);
    CHECK_STR(view->service[0].right, "UP  14 ms");
    CHECK(view->service[0].kind == SENTINEL_TARGET_SERVICE);

    /* Not live (the summary is stale): every level grey, the rows stay. */
    sentinel_model_systems(model, 1000 + 61000, view);
    CHECK(view->host[0].level == SENTINEL_LEVEL_NONE);
    CHECK(view->hosts == 7);

    /* Before any list: Loading...; a failure: its reason in red. */
    sentinel_model_t *empty = sentinel_model_create();
    sentinel_model_systems(empty, 0, view);
    CHECK(view->message.visible && view->message.tone == SENTINEL_LEVEL_NONE);
    CHECK_STR(view->message.line[0], "Loading...");
    const sentinel_reply_t failed = {.doc = SENTINEL_DOC_SYSTEMS, .http_status = 503};
    CHECK(!sentinel_model_apply(empty, &failed, 10));
    sentinel_model_systems(empty, 20, view);
    CHECK(view->message.tone == SENTINEL_LEVEL_CRIT);
    CHECK_STR(view->message.line[0], "Sentinel cannot read its database (HTTP 503)");
    CHECK(feed_text(empty, SENTINEL_DOC_SYSTEMS, "{\"v\":1,\"items\":[]}", NULL, 30));
    sentinel_model_systems(empty, 40, view);
    CHECK_STR(view->message.line[0], "No hosts or services monitored yet.");
    sentinel_model_destroy(empty);
    free(view);
    sentinel_model_destroy(model);
}

/* A host and a service ----------------------------------------------------------------- */

static void test_host(void)
{
    sentinel_model_t *model = live_model("critical", 1000);
    sentinel_nav_t nav;
    sentinel_nav_init(&nav);
    CHECK(sentinel_nav_go(&nav, SENTINEL_VIEW_SYSTEM, SENTINEL_TARGET_HOST, "host_1a2b0002"));
    sentinel_system_view_t *view = calloc(1, sizeof(*view));
    sentinel_model_system(model, &nav, 1500, view);
    CHECK(view->message.visible); /* Not fetched yet. */
    CHECK_STR(view->message.line[0], "Loading...");
    CHECK(feed(model, SENTINEL_DOC_SYSTEM, "critical", "system-host-host_1a2b0002.json", "host/host_1a2b0002", 2000));
    sentinel_model_system(model, &nav, 2500, view);
    CHECK(!view->message.visible && view->doc && view->host && view->live);
    CHECK_STR(view->state.text, "CRITICAL  1 D 1 H");
    CHECK(view->state.level == SENTINEL_LEVEL_CRIT);
    CHECK_STR(view->when, "reported 5 s ago");
    CHECK(!view->when_warn);
    CHECK_STR(view->gauge[0].text, "16%");
    CHECK_STR(view->gauge[0].label, "CPU");
    CHECK_STR(view->gauge[0].sub, "8 cores");
    CHECK(view->gauge[0].has_value && view->gauge[0].value == 16 && !view->gauge[0].has_limit);
    CHECK_STR(view->gauge[3].text, "90 C");
    CHECK(view->gauge[3].has_limit && view->gauge[3].limit == 90);
    CHECK(view->gauge[3].level == SENTINEL_LEVEL_WARN);
    CHECK(view->reasons == 2);
    CHECK(!view->reason[0].metric); /* "temperature 90 C": no percentage, a line of text. */
    CHECK_STR(view->reason[0].text, "temperature 90 C (expected < 87 C to clear)");
    CHECK(view->reason[0].level == SENTINEL_LEVEL_WARN);
    CHECK(view->reason[1].metric);
    CHECK_STR(view->reason[1].name, "SWAP");
    CHECK_STR(view->reason[1].value, "99.4%");
    CHECK_STR(view->reason[1].clears, "clears below 95%");
    CHECK(view->reason[1].value_pct == 99 && view->reason[1].has_clear && view->reason[1].clear_pct == 95);
    CHECK(view->reason[1].level == SENTINEL_LEVEL_CRIT);
    CHECK(view->history.visible && view->history.host && view->history.has[0] && view->history.has[1]);
    CHECK(strncmp(view->history.legend[0], "CPU avg ", 8) == 0);
    CHECK(view->rows == 7);
    CHECK_STR(view->row[0].name, "Containers");
    CHECK(view->facts == 6);
    CHECK_STR(view->fact[0].name, "Last report");

    /* Another host's copy is not shown for this one. */
    sentinel_nav_t other = nav;
    CHECK(sentinel_nav_go(&other, SENTINEL_VIEW_SYSTEM, SENTINEL_TARGET_HOST, "host_1a2b0005"));
    sentinel_model_system(model, &other, 2600, view);
    CHECK(view->message.visible);

    /* Not live: grey, and since when. */
    sentinel_model_system(model, &nav, 2000 + 61000, view);
    CHECK(!view->live && view->when_warn);
    CHECK_STR(view->when, "not live: as of 1 min ago");
    CHECK(view->state.level == SENTINEL_LEVEL_NONE && view->gauge[3].level == SENTINEL_LEVEL_NONE);
    free(view);
    sentinel_model_destroy(model);
}

static void test_service(void)
{
    sentinel_model_t *model = live_model("warnings", 1000);
    sentinel_nav_t nav;
    sentinel_nav_init(&nav);
    CHECK(sentinel_nav_go(&nav, SENTINEL_VIEW_SYSTEM, SENTINEL_TARGET_SERVICE, "chk_5c6d0009"));
    CHECK(feed(model, SENTINEL_DOC_SYSTEM, "warnings", "system-service-chk_5c6d0009.json", "service/chk_5c6d0009",
               2000));
    sentinel_system_view_t *view = calloc(1, sizeof(*view));
    sentinel_model_system(model, &nav, 2500, view);
    CHECK(view->doc && !view->host);
    CHECK_STR(view->state.text, "WARN  4 H 23 MIN");
    CHECK_STR(view->word.text, "WARN");
    CHECK(view->word.level == SENTINEL_LEVEL_WARN);
    CHECK_STR(view->checked, "checked 19 s ago");
    CHECK_STR(view->latency, "14 ms");
    CHECK_STR(view->stats, "avg 54 ms, max 31 ms");
    CHECK_STR(view->share, "100% of the last 30 runs");
    CHECK(view->cell[0] == SENTINEL_CELL_OK && view->cell[23] == SENTINEL_CELL_WARN);
    CHECK(view->observed == 2);
    CHECK_STR(view->obs[0], "HTTP 200 in 1450 ms");
    CHECK_STR(view->obs[1], "expected: HTTP 200 within 1000 ms");
    CHECK(view->history.visible && !view->history.host && view->history.has[0]);
    CHECK(strncmp(view->history.legend[0], "Latency avg ", 12) == 0);
    CHECK(view->facts == 2 && view->jenkins == 0);

    /* A short strip fills the newest cells; unknown results stay empty. */
    CHECK(feed_text(model, SENTINEL_DOC_SYSTEM,
                    "{\"v\":1,\"kind\":\"service\",\"id\":\"chk_5c6d0009\",\"name\":\"x\",\"state\":\"CRITICAL\","
                    "\"strip\":\"PUF\",\"type\":\"jenkins\",\"lines\":[\"Executors: 1/2 busy\",\"Queue: 0\"]}",
                    "service/chk_5c6d0009", 3000));
    sentinel_model_system(model, &nav, 3100, view);
    CHECK(view->cell[20] == SENTINEL_CELL_TRACK && view->cell[21] == SENTINEL_CELL_OK);
    CHECK(view->cell[22] == SENTINEL_CELL_TRACK && view->cell[23] == SENTINEL_CELL_CRIT);
    CHECK_STR(view->latency, "-");
    CHECK_STR(view->share, "no runs yet");
    CHECK(view->jenkins == 2);
    CHECK_STR(view->jenkins_line[0], "Executors: 1/2 busy");
    free(view);
    sentinel_model_destroy(model);
}

/* Alerts and an incident --------------------------------------------------------------- */

static void test_incidents(void)
{
    sentinel_model_t *model = live_model("critical", 1000);
    CHECK(feed(model, SENTINEL_DOC_INCIDENTS, "critical", "incidents.json", NULL, 2000));
    sentinel_incidents_view_t *view = calloc(1, sizeof(*view));
    sentinel_model_incidents(model, 2500, view);
    CHECK(view->open == 1 && view->resolved == 3);
    CHECK_STR(view->open_title, "OPEN   1");
    CHECK_STR(view->card[0].id, "inc_7e8f9a01");
    CHECK_STR(view->card[0].title, "lab-server-3 CRITICAL");
    CHECK_STR(view->card[0].status, "CRITICAL - for 1 d 2 h - acknowledged");
    CHECK(view->card[0].level == SENTINEL_LEVEL_CRIT && view->card[0].ack);
    CHECK_STR(view->card[0].summary, "temperature 90 C (expected < 87 C to clear)...");
    CHECK_STR(view->row[0].title, "build-mac-1-ping failing");
    CHECK_STR(view->row[0].when, "resolved 5 min ago");
    CHECK(view->row[0].critical && !view->row[2].critical);
    CHECK(feed_text(model, SENTINEL_DOC_INCIDENTS, "{\"v\":1,\"active\":0,\"items\":[]}", NULL, 3000));
    sentinel_model_incidents(model, 3100, view);
    CHECK(view->message.visible && view->message.lines == 2);
    CHECK_STR(view->message.line[0], "No incidents. A problem that lasts opens one");
    free(view);
    sentinel_model_destroy(model);
}

static void test_incident(void)
{
    sentinel_model_t *model = live_model("critical", 1000);
    sentinel_nav_t nav;
    sentinel_nav_init(&nav);
    CHECK(sentinel_nav_go(&nav, SENTINEL_VIEW_INCIDENT, SENTINEL_TARGET_NONE, "inc_7e8f9a01"));
    CHECK(feed(model, SENTINEL_DOC_INCIDENT, "critical", "incident-inc_7e8f9a01.json", "inc_7e8f9a01", 2000));
    sentinel_incident_view_t *view = calloc(1, sizeof(*view));
    sentinel_model_incident(model, &nav, 2500, view);
    CHECK(view->doc && view->metric);
    CHECK_STR(view->value, "99.4%");
    CHECK_STR(view->name, "SWAP");
    CHECK_STR(view->clears, "CLEARS < 95");
    CHECK(view->value_pct == 99 && view->clear_pct == 95 && view->level == SENTINEL_LEVEL_CRIT);
    CHECK_STR(view->chip.text, "CRITICAL  FOR 1 D 2 H");
    CHECK(view->title_lines == 1);
    CHECK_STR(view->title[0], "lab-server-3 CRITICAL");
    CHECK_STR(view->sub, "temperature 90 C (expected < 87 ...");
    CHECK_STR(view->ack, "acknowledged by device:lab-board");
    CHECK(!view->ack_warn);
    CHECK(view->timeline == 4);
    CHECK_STR(view->event[0].what, "Acknowledged");
    CHECK_STR(view->event[0].when, "2 h 27 min");
    CHECK(view->event[0].dot == SENTINEL_DOT_ACCENT && view->event[1].dot == SENTINEL_DOT_FAINT);
    CHECK(view->event[2].dot == SENTINEL_DOT_CRIT && view->event[3].dot == SENTINEL_DOT_CRIT);
    CHECK(view->fix_lines == 1);
    CHECK_STR(view->fix[0], "$ free -h; ps aux --sort=-%mem | head");
    CHECK(view->action == SENTINEL_INCIDENT_ACKED);
    CHECK_STR(view->acked_by, "by device:lab-board - reminders stopped");
    CHECK(view->evidence_lines >= 3);
    CHECK_STR(view->evidence[0], "Resource: lab-server-3 (host)");

    /* An open, unacknowledged incident: hold to acknowledge only while live. */
    CHECK(feed_text(model, SENTINEL_DOC_INCIDENT,
                    "{\"v\":1,\"id\":\"inc_7e8f9a01\",\"title\":\"t\",\"severity\":\"WARNING\",\"status\":\"ACTIVE\","
                    "\"summary\":\"no number here\",\"can_ack\":true,\"when\":\"for 2 min\",\"ack_by\":null,"
                    "\"ai\":{\"t\":\"The disk fills up.\",\"older\":true,\"when\":\"1 min ago\"},\"lines\":[]}",
                    "inc_7e8f9a01", 3000));
    sentinel_model_incident(model, &nav, 3100, view);
    CHECK(!view->metric && view->level == SENTINEL_LEVEL_WARN);
    CHECK(view->action == SENTINEL_INCIDENT_HOLD);
    CHECK_STR(view->ack, "not acknowledged");
    CHECK(view->ack_warn);
    CHECK(view->ai && view->ai_lines == 1);
    CHECK_STR(view->ai_head, "AI, ADVISORY - written before the latest change ...");
    sentinel_model_incident(model, &nav, 3000 + 61000, view);
    CHECK(view->action == SENTINEL_INCIDENT_NEED_LIVE && view->level == SENTINEL_LEVEL_NONE);

    /* Hold to acknowledge: busy until the answer, which is kept as the incident. */
    sentinel_model_ack_sent(model, 4000);
    CHECK(sentinel_model_action_busy(model));
    size_t len = 0;
    char *body = NULL;
    {
        char path[512];
        snprintf(path, sizeof(path), "%s/critical/incident-inc_7e8f9a01.json", FIXTURES_DIR);
        FILE *file = fopen(path, "rb");
        CHECK(file != NULL);
        body = calloc(1, 8192);
        len = fread(body, 1, 8191, file);
        fclose(file);
    }
    const sentinel_reply_t ack = {.doc = SENTINEL_DOC_ACK, .http_status = 200, .body = body, .body_len = len,
                                  .subject = "inc_7e8f9a01"
                                 };
    CHECK(sentinel_model_apply(model, &ack, 4500));
    free(body);
    CHECK(!sentinel_model_action_busy(model));
    sentinel_model_incident(model, &nav, 4600, view);
    CHECK(view->action == SENTINEL_INCIDENT_ACKED);
    sentinel_chrome_view_t chrome;
    sentinel_model_chrome(model, &nav, 4600, &chrome);
    CHECK_STR(chrome.footer, "Acknowledged");
    CHECK(chrome.footer_level == SENTINEL_LEVEL_OK);
    free(view);
    sentinel_model_destroy(model);
}

/* Ready and a profile ------------------------------------------------------------------- */

static void test_readiness(void)
{
    sentinel_model_t *model = live_model("critical", 1000);
    CHECK(feed(model, SENTINEL_DOC_READINESS, "critical", "readiness.json", NULL, 2000));
    sentinel_readiness_view_t *view = calloc(1, sizeof(*view));
    sentinel_model_readiness(model, 2500, view);
    CHECK(view->rows == 5);
    CHECK_STR(view->section, "4 READY   1 NEED ATTENTION");
    CHECK(view->section_warn);
    CHECK_STR(view->row[0].name, "lab-server-2");
    CHECK_STR(view->row[0].verdict, "READY, WITH WARNINGS");
    CHECK(view->row[0].level == SENTINEL_LEVEL_WARN);
    CHECK(view->row[0].segments == 4);
    CHECK(view->row[0].seg[0] == SENTINEL_LEVEL_OK && view->row[0].seg[1] == SENTINEL_LEVEL_WARN);
    CHECK_STR(view->row[0].count, "4");
    CHECK_STR(view->row[0].sub, "3 pass - 1 warn - evaluated 6 min ago");
    CHECK(view->row[1].segments == 7);

    sentinel_nav_t nav;
    sentinel_nav_init(&nav);
    CHECK(sentinel_nav_go(&nav, SENTINEL_VIEW_PROFILE, SENTINEL_TARGET_NONE, "lab-server-2"));
    sentinel_profile_view_t *profile = calloc(1, sizeof(*profile));
    sentinel_model_profile(model, &nav, 2500, profile);
    CHECK(profile->doc && profile->recheck);
    CHECK_STR(profile->count, "3/4");
    CHECK_STR(profile->short_word.text, "CHECK");
    CHECK_STR(profile->verdict.text, "READY, WITH WARNINGS");
    CHECK_STR(profile->when, "EVALUATED 6 MIN AGO");
    CHECK(profile->requirements == 4);
    CHECK(profile->req[1].level == SENTINEL_LEVEL_WARN && profile->req[1].lines == 2);
    CHECK(profile->req[1].fix_lines == 1);
    CHECK_STR(profile->req[1].fix[0], "fix: free memory on the host");

    /* A re-check's answer is newer than the list: it is shown until the list is fetched again. */
    CHECK(feed_text(model, SENTINEL_DOC_RECHECK,
                    "{\"v\":1,\"items\":[{\"name\":\"lab-server-2\",\"title\":\"x\",\"verdict\":\"READY\","
                    "\"when\":\"0 s ago\",\"counts\":{\"pass\":1},\"lines\":[{\"state\":\"PASS\",\"text\":\"ok\"}]}]}",
                    "lab-server-2", 3000));
    sentinel_model_profile(model, &nav, 3100, profile);
    CHECK_STR(profile->count, "1/1");
    CHECK_STR(profile->short_word.text, "PASS");
    sentinel_chrome_view_t chrome;
    sentinel_model_chrome(model, &nav, 3100, &chrome);
    CHECK_STR(chrome.footer, "Re-checked");
    CHECK(feed(model, SENTINEL_DOC_READINESS, "critical", "readiness.json", NULL, 4000));
    sentinel_model_profile(model, &nav, 4100, profile);
    CHECK_STR(profile->count, "3/4");

    /* An unknown profile, and not live. */
    CHECK(sentinel_nav_go(&nav, SENTINEL_VIEW_PROFILE, SENTINEL_TARGET_NONE, "gone"));
    sentinel_model_profile(model, &nav, 4100, profile);
    CHECK(profile->message.visible);
    CHECK_STR(profile->message.line[0], "Profile not found.");
    CHECK(sentinel_nav_go(&nav, SENTINEL_VIEW_PROFILE, SENTINEL_TARGET_NONE, "lab-server-1"));
    sentinel_model_profile(model, &nav, 4000 + 61000, profile);
    CHECK(!profile->recheck && profile->when_warn);
    CHECK_STR(profile->short_word.text, "NOT LIVE");
    free(profile);
    free(view);
    sentinel_model_destroy(model);
}

/* Chrome and More --------------------------------------------------------------------------- */

static void test_chrome(void)
{
    sentinel_model_t *model = live_model("critical", 1000);
    sentinel_nav_t nav;
    sentinel_nav_init(&nav);
    sentinel_chrome_view_t chrome;
    sentinel_model_chrome(model, &nav, 1500, &chrome);
    CHECK_STR(chrome.title, "SENTINEL");
    CHECK_STR(chrome.sub, "LAB OPS");
    CHECK(!chrome.strip_visible);
    CHECK(sentinel_nav_go(&nav, SENTINEL_VIEW_SYSTEMS, SENTINEL_TARGET_NONE, NULL));
    sentinel_model_chrome(model, &nav, 1500, &chrome);
    CHECK_STR(chrome.title, "SYSTEMS");
    CHECK_STR(chrome.sub, "WORST FIRST");
    CHECK(chrome.strip_visible);
    CHECK_STR(chrome.strip, "1 open incident - tap to see");
    CHECK(chrome.strip_box == SENTINEL_STRIP_WARN && chrome.strip_target == SENTINEL_VIEW_INCIDENTS);
    CHECK(chrome.tab == SENTINEL_TAB_SYSTEMS);

    /* Stale: the strip says since when; critical and not acknowledged comes first. */
    sentinel_model_chrome(model, &nav, 1000 + 61000, &chrome);
    CHECK_STR(chrome.strip, "STALE - last update 1 min ago");
    sentinel_model_t *crit = sentinel_model_create();
    CHECK(feed_text(crit, SENTINEL_DOC_SUMMARY,
                    "{\"v\":1,\"hosts\":{\"total\":1,\"healthy\":0,\"critical\":1},\"incidents\":{\"active\":1,"
                    "\"critical\":1,\"unacknowledged\":1,\"list\":[{\"name\":\"h\",\"severity\":\"CRITICAL\","
                    "\"ack\":false}]}}", NULL, 1000));
    sentinel_model_chrome(crit, &nav, 1100, &chrome);
    CHECK_STR(chrome.strip, "! 1 CRITICAL, not acknowledged - tap");
    CHECK(chrome.strip_box == SENTINEL_STRIP_ALERT && chrome.strip_tone == SENTINEL_TONE_ALERT_TEXT);
    CHECK(feed_text(crit, SENTINEL_DOC_SUMMARY, "{\"v\":1,\"hosts\":{\"total\":2,\"healthy\":2}}", NULL, 2000));
    sentinel_model_chrome(crit, &nav, 2100, &chrome);
    CHECK_STR(chrome.strip, "HOSTS 2/2 OK");
    CHECK(chrome.strip_box == SENTINEL_STRIP_PLAIN && chrome.strip_target == SENTINEL_VIEW_HOME);
    sentinel_model_destroy(crit);

    /* A host's page is titled by the host. */
    CHECK(sentinel_nav_go(&nav, SENTINEL_VIEW_SYSTEM, SENTINEL_TARGET_HOST, "host_1a2b0002"));
    CHECK(feed(model, SENTINEL_DOC_SYSTEM, "critical", "system-host-host_1a2b0002.json", "host/host_1a2b0002", 2000));
    sentinel_model_chrome(model, &nav, 2100, &chrome);
    CHECK_STR(chrome.title, "LAB-SERVER-3");
    CHECK_STR(chrome.sub, "LAB TEST HOST - LAB-SERVER-3 -...");

    /* The screen's document failed: the footer says so. */
    const sentinel_reply_t failed = {.doc = SENTINEL_DOC_SYSTEM, .http_status = 0, .transport_error = "timed out",
                                     .subject = "host/host_1a2b0002"
                                    };
    CHECK(!sentinel_model_apply(model, &failed, 2200));
    sentinel_model_chrome(model, &nav, 2300, &chrome);
    CHECK_STR(chrome.footer, "Last try failed: Cannot reach Sentinel: timed out");
    CHECK(chrome.footer_level == SENTINEL_LEVEL_WARN);
    sentinel_model_destroy(model);
}

static void test_settings(void)
{
    sentinel_model_t *model = live_model("critical", 1000);
    sentinel_setup_status_t setup = {.state = SENTINEL_SETUP_READY};
    snprintf(setup.server, sizeof(setup.server), "10.0.0.5:8710");
    snprintf(setup.board, sizeof(setup.board), "lab-board");
    sentinel_model_set_setup(model, &setup);
    sentinel_settings_view_t view;
    sentinel_model_settings(model, 7000, &view);
    CHECK_STR(view.conn.text, "LIVE");
    CHECK(view.conn.level == SENTINEL_LEVEL_OK && view.poll_visible);
    CHECK(view.poll_deg == 144); /* 6 s of 15 */
    CHECK_STR(view.secs, "6s");
    CHECK_STR(view.conn_detail, "updated 6 s ago - every 15 ...");
    CHECK_STR(view.server, "10.0.0.5:8710");
    CHECK(view.server_set);
    CHECK_STR(view.about, "BOARD lab-board - CONSOLE v" SENTINEL_CONSOLE_VERSION);
    CHECK(view.voice_on && view.volume == 100);
    CHECK_STR(view.voice_state, "On - waiting for Sentinel");
    CHECK(view.problem_lines == 0);

    sentinel_model_set_voice(model, false, false);
    const sentinel_reply_t failed = {.doc = SENTINEL_DOC_SUMMARY, .http_status = 401};
    CHECK(!sentinel_model_apply(model, &failed, 8000));
    sentinel_model_settings(model, 8000, &view);
    CHECK_STR(view.voice_state, "Off");
    CHECK_STR(view.voice_detail, "Alerts are still shown here and sent to the other ...");
    CHECK(view.problem_lines == 2);
    CHECK_STR(view.problem[0], "Device token rejected (HTTP 401) - pair the");

    sentinel_model_t *fresh = sentinel_model_create();
    sentinel_model_settings(fresh, 0, &view);
    CHECK_STR(view.conn.text, "WAITING");
    CHECK(!view.poll_visible && !view.server_set);
    CHECK_STR(view.server, "not configured");
    CHECK_STR(view.about, "CONSOLE v" SENTINEL_CONSOLE_VERSION);
    sentinel_model_destroy(fresh);
    sentinel_model_destroy(model);
}

/* Untrusted documents ------------------------------------------------------------------- */

static void test_untrusted(void)
{
    sentinel_model_t *model = live_model("critical", 1000);
    /* Wrong types, unsafe ids and oversized lists are bounded, never trusted. */
    CHECK(feed_text(model, SENTINEL_DOC_INCIDENTS,
                    "{\"v\":1,\"items\":[{\"id\":\"../x\",\"title\":\"bad\"},{\"id\":5},{\"id\":\"inc_1\",\"title\":7,"
                    "\"status\":\"ACTIVE\",\"severity\":[]}]}", NULL, 2000));
    sentinel_incidents_view_t *view = calloc(1, sizeof(*view));
    sentinel_model_incidents(model, 2100, view);
    CHECK(view->open == 1);
    CHECK_STR(view->card[0].title, "-");
    CHECK(view->card[0].level == SENTINEL_LEVEL_WARN);
    free(view);
    CHECK(!feed_text(model, SENTINEL_DOC_READINESS, "{\"v\":2,\"items\":[]}", NULL, 2000));
    CHECK(!feed_text(model, SENTINEL_DOC_READINESS, "[1,2]", NULL, 2000));
    CHECK(feed_text(model, SENTINEL_DOC_READINESS,
                    "{\"v\":1,\"items\":[{\"name\":\"a b/c\",\"verdict\":\"WHAT\",\"counts\":{\"fail\":99,"
                    "\"pass\":99},\"lines\":[]}]}", NULL, 2000));
    sentinel_readiness_view_t *ready = calloc(1, sizeof(*ready));
    sentinel_model_readiness(model, 2100, ready);
    CHECK_STR(ready->row[0].name, "abc");
    CHECK_STR(ready->row[0].verdict, "UNKNOWN");
    CHECK(ready->row[0].segments == SENTINEL_SEGMENTS); /* 14 at most */
    CHECK(ready->row[0].seg[0] == SENTINEL_LEVEL_CRIT);
    CHECK_STR(ready->section, "0 READY   1 NEED ATTENTION");
    free(ready);
    sentinel_model_destroy(model);
}

int main(void)
{
    test_navigation();
    test_parse_metric();
    test_wrap();
    test_systems();
    test_host();
    test_service();
    test_incidents();
    test_incident();
    test_readiness();
    test_chrome();
    test_settings();
    test_untrusted();
    if (failures > 0) {
        fprintf(stderr, "%d check(s) failed\n", failures);
        return 1;
    }
    printf("sentinel pages: all checks passed\n");
    return 0;
}

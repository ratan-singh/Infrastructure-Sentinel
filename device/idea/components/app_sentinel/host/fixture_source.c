// SPDX-License-Identifier: Apache-2.0
/* Fixture player for the Host simulator. Schedule follows main.lua's schedule(): the
 * summary when due, then the shown screen's document when due (at once after the screen
 * changed); what to say is asked for by the voice stand-in (sim_link.c) through
 * fixture_source_answer(). */

#include "fixture_source.h"

#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define MAX_BODY (16 * 1024) /* The server refuses device replies above 16 KiB. */
#define LINK_DOWN_REASON "connection refused (simulated)"
#define DIR_MAX 768

typedef struct {
    char *body; /* NULL: the file is missing and the endpoint answers 404. */
    size_t len;
} fixture_doc_t;

struct fixture_source {
    fixture_link_t link;
    uint32_t drop_after_ms;
    bool started;
    int64_t start_ms;
    char dir[DIR_MAX];
    fixture_doc_t summary, voice;
    int64_t summary_next_ms;
    int64_t summary_last_ms; /* -1: never asked */
    sentinel_want_t want; /* The screen's document last asked for. */
    int64_t view_next_ms;
    char *view_body; /* The last answer for it (valid until the next). */
    size_t view_len;
    char view_subject[SENTINEL_SUBJECT_MAX];
};

/* dir/name, or name alone when dir is NULL. */
static char *read_file(const char *dir, const char *name, size_t *out_len)
{
    char path[1024];
    if (snprintf(path, sizeof(path), "%s%s%s", dir != NULL ? dir : "", dir != NULL ? "/" : "", name) >=
            (int)sizeof(path)) {
        return NULL;
    }
    FILE *file = fopen(path, "rb");
    if (file == NULL) {
        return NULL;
    }
    char *body = malloc(MAX_BODY + 1);
    const size_t len = body != NULL ? fread(body, 1, MAX_BODY + 1, file) : 0;
    fclose(file);
    if (body == NULL || len > MAX_BODY) {
        fprintf(stderr, "sentinel fixtures: cannot load %s (no memory, or above 16 KiB)\n", path);
        free(body);
        return NULL;
    }
    body[len] = '\0';
    *out_len = len;
    return body;
}

fixture_source_t *fixture_source_create(const char *dir, const char *voice_file, fixture_link_t link,
                                        uint32_t drop_after_ms)
{
    if (dir == NULL || strlen(dir) >= DIR_MAX) {
        return NULL;
    }
    fixture_source_t *source = calloc(1, sizeof(*source));
    if (source == NULL) {
        return NULL;
    }
    source->link = link;
    source->drop_after_ms = drop_after_ms;
    snprintf(source->dir, sizeof(source->dir), "%s", dir);
    source->want.doc = SENTINEL_DOC_COUNT;
    source->summary_last_ms = -1;
    /* Short names, or the endpoint's name as saved from a real server. */
    source->summary.body = read_file(dir, "summary.json", &source->summary.len);
    if (source->summary.body == NULL) {
        source->summary.body = read_file(dir, "device-summary.json", &source->summary.len);
    }
    if (voice_file != NULL) {
        source->voice.body = read_file(NULL, voice_file, &source->voice.len);
        if (source->voice.body == NULL) {
            fprintf(stderr, "sentinel fixtures: cannot read %s\n", voice_file);
        }
    } else {
        source->voice.body = read_file(dir, "voice.json", &source->voice.len);
        if (source->voice.body == NULL) {
            source->voice.body = read_file(dir, "device-voice.json", &source->voice.len);
        }
    }
    if (source->summary.body == NULL && source->voice.body == NULL) {
        fprintf(stderr, "sentinel fixtures: no summary/voice JSON in %s\n", dir);
        fixture_source_destroy(source);
        return NULL;
    }
    return source;
}

static void started(fixture_source_t *source, int64_t now_ms)
{
    if (!source->started) {
        source->started = true;
        source->start_ms = now_ms;
    }
}

bool fixture_source_up(const fixture_source_t *source, int64_t now_ms)
{
    return source->link == FIXTURE_LINK_UP ||
           (source->link == FIXTURE_LINK_DROP && now_ms - source->start_ms < source->drop_after_ms);
}

static void answer(const fixture_source_t *source, sentinel_doc_t doc, const char *body, size_t len, int64_t now_ms,
                   sentinel_reply_t *out)
{
    *out = (sentinel_reply_t) {
        .doc = doc
    };
    if (!fixture_source_up(source, now_ms)) {
        out->http_status = 0;
        out->transport_error = LINK_DOWN_REASON;
    } else if (body == NULL) {
        out->http_status = 404;
    } else {
        out->http_status = 200;
        out->body = body;
        out->body_len = len;
    }
}

char *fixture_source_load(const fixture_source_t *source, const char *name, size_t *out_len)
{
    return source != NULL ? read_file(source->dir, name, out_len) : NULL;
}

/* The file behind a screen's document (api-v1.md paths as file names). */
static char *load_view(const fixture_source_t *source, const sentinel_want_t *want, size_t *len)
{
    char name[SENTINEL_SUBJECT_MAX + 32];
    switch (want->doc) {
    case SENTINEL_DOC_SYSTEMS: {
        char *body = read_file(source->dir, "systems.json", len);
        return body != NULL ? body : read_file(source->dir, "device-systems.json", len);
    }
    case SENTINEL_DOC_SYSTEM: {
        const char *slash = strchr(want->subject, '/');
        if (slash == NULL) {
            return NULL;
        }
        snprintf(name, sizeof(name), "system-%.*s-%s.json", (int)(slash - want->subject), want->subject, slash + 1);
        return read_file(source->dir, name, len);
    }
    case SENTINEL_DOC_INCIDENTS:
        return read_file(source->dir, "incidents.json", len);
    case SENTINEL_DOC_INCIDENT:
        snprintf(name, sizeof(name), "incident-%s.json", want->subject);
        return read_file(source->dir, name, len);
    case SENTINEL_DOC_READINESS:
        return read_file(source->dir, "readiness.json", len);
    default:
        return NULL;
    }
}

/* SENTINEL_TRACE=1: each answer on stderr (when, which document, the status). */
static void trace(const sentinel_reply_t *reply, int64_t now_ms)
{
    static int on = -1;
    if (on < 0) {
        const char *value = getenv("SENTINEL_TRACE");
        on = value != NULL && value[0] == '1';
    }
    if (on) {
        fprintf(stderr, "sentinel_backend: trace %lld doc=%d status=%d %s\n", (long long)now_ms, (int)reply->doc,
                reply->http_status, reply->subject != NULL ? reply->subject : "");
    }
}

bool fixture_source_poll(void *ctx, const app_sentinel_poll_t *poll, sentinel_reply_t *out)
{
    fixture_source_t *source = ctx;
    if (source == NULL || poll == NULL || out == NULL) {
        return false;
    }
    started(source, poll->now_ms);
    if (source->summary_last_ms >= 0 && source->summary_last_ms + poll->poll_ms < source->summary_next_ms) {
        /* A shorter interval applies from the last request (link_core_set_poll_ms). */
        source->summary_next_ms = source->summary_last_ms + poll->poll_ms;
    }
    if (poll->now_ms >= source->summary_next_ms) {
        /* Also after a failure: asked again on the next poll. */
        source->summary_last_ms = poll->now_ms;
        source->summary_next_ms = poll->now_ms + poll->poll_ms;
        answer(source, SENTINEL_DOC_SUMMARY, source->summary.body, source->summary.len, poll->now_ms, out);
        trace(out, poll->now_ms);
        return true;
    }
    if (poll->want.doc != source->want.doc || strcmp(poll->want.subject, source->want.subject) != 0) {
        source->want = poll->want; /* set_view(): the new screen's document at once. */
        source->view_next_ms = 0;
    }
    if (source->want.doc >= SENTINEL_DOC_COUNT || poll->now_ms < source->view_next_ms) {
        return false;
    }
    source->view_next_ms = poll->now_ms + poll->poll_ms;
    free(source->view_body);
    source->view_body = load_view(source, &source->want, &source->view_len);
    snprintf(source->view_subject, sizeof(source->view_subject), "%s", source->want.subject);
    answer(source, source->want.doc, source->view_body, source->view_len, poll->now_ms, out);
    out->subject = source->view_subject[0] != '\0' ? source->view_subject : NULL;
    trace(out, poll->now_ms);
    return true;
}

void fixture_source_refresh(fixture_source_t *source)
{
    if (source != NULL) {
        source->summary_next_ms = 0;
    }
}

void fixture_source_answer(fixture_source_t *source, sentinel_doc_t doc, int64_t now_ms, sentinel_reply_t *out)
{
    started(source, now_ms);
    const fixture_doc_t *d = doc == SENTINEL_DOC_VOICE ? &source->voice : doc == SENTINEL_DOC_SUMMARY
                             ? &source->summary : NULL;
    answer(source, doc, d != NULL ? d->body : NULL, d != NULL ? d->len : 0, now_ms, out);
}

void fixture_source_destroy(fixture_source_t *source)
{
    if (source == NULL) {
        return;
    }
    free(source->summary.body);
    free(source->voice.body);
    free(source->view_body);
    free(source);
}

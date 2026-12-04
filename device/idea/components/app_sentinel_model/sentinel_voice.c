// SPDX-License-Identifier: Apache-2.0
/* Spoken alerts: a port of sentinel_voice.lua (finish_voice, check, toggle, urgent).
 * Up to three new announcements play as one batch with one chime (the highest), their
 * clips in Sentinel's order; then the board confirms them all at once. An id played
 * before is confirmed again, not replayed (its confirmation was lost). A failure is
 * reported and Sentinel offers the item again later (30 s, 2 min, 10 min, then FAILED).
 * Text from the network is cleaned to printable ASCII before it is kept. */

#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "cJSON.h"
#include "sentinel_model_priv.h"

#define TEXT_LIMIT 80     /* clean_text(it.text, 80) */
#define SAID_LIMIT 200    /* clean_text(it.said, 200) */
#define ERROR_LIMIT 100   /* clean_text(outcome.error, 100) */
#define RETRY_MAX_S 60    /* retry_in_s: 0..60 */
#define CLIPS_PREFIX "/api/v1/device/voice/clips/"
#define CLIPS_SUFFIX ".mp3"

#define PROBLEM_UNREADABLE "Unreadable answer from Sentinel"
#define PROBLEM_OFF "voice turned off on the board"
#define PROBLEM_TIMEOUT "the voice player did not finish"
#define PROBLEM_UNKNOWN "unknown problem"

enum { PHASE_IDLE = 0, PHASE_FETCHING, PHASE_PLAYING };

static const struct {
    const char *name;
    sentinel_chime_t chime;
} CHIMES[] = {
    {"test", SENTINEL_CHIME_TEST},
    {"resolved", SENTINEL_CHIME_RESOLVED},
    {"warning", SENTINEL_CHIME_WARNING},
    {"critical", SENTINEL_CHIME_CRITICAL},
};

static bool valid_volume(uint8_t volume)
{
    return volume == 60 || volume == 80 || volume == 100;
}

static void clean(char *dst, size_t size, const char *src, size_t limit)
{
    sentinel_clean_text(dst, size, src, SIZE_MAX, limit < size ? limit : size - 1);
}

/* B.clamp_int(it.id, 1, 2147483647, nil), but an id out of range is refused rather than
 * clamped: confirming a different id would be worse than not confirming. */
static int32_t id_of(const cJSON *item)
{
    double n;
    if (cJSON_IsNumber(item)) {
        n = item->valuedouble;
    } else if (cJSON_IsString(item) && item->valuestring[0] != '\0') {
        char *end = NULL;
        n = strtod(item->valuestring, &end);
        if (end == NULL || *end != '\0') {
            return 0;
        }
    } else {
        return 0;
    }
    if (isnan(n)) {
        return 0;
    }
    n = floor(n);
    return n >= 1 && n <= (double)INT32_MAX ? (int32_t)n : 0;
}

static sentinel_chime_t chime_of(const char *name)
{
    for (size_t i = 0; name != NULL && i < sizeof(CHIMES) / sizeof(CHIMES[0]); ++i) {
        if (strcmp(name, CHIMES[i].name) == 0) {
            return CHIMES[i].chime;
        }
    }
    return SENTINEL_CHIME_WARNING; /* CHIME_RANK[it.chime] and it.chime or "warning" */
}

/* level_of(severity, chime) */
static sentinel_level_t level_of(const char *severity, sentinel_chime_t chime)
{
    if (chime == SENTINEL_CHIME_RESOLVED || chime == SENTINEL_CHIME_TEST) {
        return SENTINEL_LEVEL_OK;
    }
    return severity != NULL && strcmp(severity, "CRITICAL") == 0 ? SENTINEL_LEVEL_CRIT : SENTINEL_LEVEL_WARN;
}

/* B.safe_id: 1..64 of [A-Za-z0-9_.-]. */
static bool safe_id(const char *id)
{
    const size_t len = id != NULL ? strlen(id) : 0;
    if (len == 0 || len >= SENTINEL_ID_MAX) {
        return false;
    }
    for (size_t i = 0; i < len; ++i) {
        const char c = id[i];
        if (!((c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9') || c == '_' || c == '-' ||
                c == '.')) {
            return false;
        }
    }
    return true;
}

/* ^/api/v1/device/voice/clips/[%w_%-]+%.mp3$ */
static bool clip_path(const char *path)
{
    const size_t prefix = sizeof(CLIPS_PREFIX) - 1, suffix = sizeof(CLIPS_SUFFIX) - 1;
    const size_t len = path != NULL ? strlen(path) : 0;
    if (len <= prefix + suffix || len >= SENTINEL_VOICE_PATH_MAX || strncmp(path, CLIPS_PREFIX, prefix) != 0 ||
            strcmp(path + len - suffix, CLIPS_SUFFIX) != 0) {
        return false;
    }
    for (size_t i = prefix; i < len - suffix; ++i) {
        const char c = path[i];
        if (!((c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9') || c == '_' || c == '-')) {
            return false;
        }
    }
    return true;
}

static const char *string_of(const cJSON *object, const char *key)
{
    const cJSON *item = cJSON_GetObjectItemCaseSensitive(object, key);
    return cJSON_IsString(item) ? item->valuestring : NULL;
}

static bool played_before(const sentinel_voice_t *v, int32_t id)
{
    for (uint8_t i = 0; i < v->played_count; ++i) {
        if (v->played[i] == id) {
            return true;
        }
    }
    return false;
}

/* remember(id): the last SENTINEL_VOICE_REMEMBERED ids, oldest forgotten first. */
static void remember(sentinel_voice_t *v, int32_t id)
{
    if (played_before(v, id)) {
        return;
    }
    v->played[v->played_next] = id;
    v->played_next = (uint8_t)((v->played_next + 1) % SENTINEL_VOICE_REMEMBERED);
    if (v->played_count < SENTINEL_VOICE_REMEMBERED) {
        v->played_count++;
    }
}

static bool append(char *dst, size_t size, size_t *used, const char *text)
{
    const size_t len = strlen(text);
    if (*used + len >= size) {
        return false;
    }
    memcpy(dst + *used, text, len + 1);
    *used += len;
    return true;
}

/* {"ids":[...],"ok":...,"error":"..."}: ids then the ones confirmed again (merge). */
static void queue_report(sentinel_voice_t *v, const int32_t *ids, uint8_t id_count, const int32_t *again,
                         uint8_t again_count, bool ok, const char *error)
{
    char *body = v->report;
    size_t used = 0;
    bool fits = append(body, sizeof(v->report), &used, "{\"ids\":[");
    for (uint8_t i = 0; fits && i < id_count + again_count && i < SENTINEL_VOICE_IDS; ++i) {
        char id[16];
        snprintf(id, sizeof(id), "%s%ld", i > 0 ? "," : "", (long)(i < id_count ? ids[i] : again[i - id_count]));
        fits = append(body, sizeof(v->report), &used, id);
    }
    fits = fits && append(body, sizeof(v->report), &used, ok ? "],\"ok\":true" : "],\"ok\":false");
    if (fits && !ok && error != NULL && error[0] != '\0') {
        char why[ERROR_LIMIT + 1];
        clean(why, sizeof(why), error, ERROR_LIMIT);
        for (char *c = why; *c != '\0'; ++c) {
            *c = *c == '"' || *c == '\\' || *c == '\n' ? '\'' : *c; /* Nothing that needs escaping. */
        }
        fits = append(body, sizeof(v->report), &used, ",\"error\":\"") &&
               append(body, sizeof(v->report), &used, why) && append(body, sizeof(v->report), &used, "\"");
    }
    fits = fits && append(body, sizeof(v->report), &used, "}");
    v->report_pending = fits && id_count + again_count > 0;
}

/* The batch ends: confirm it, remember what played, keep it for the takeover. */
static void finish(sentinel_voice_t *v, bool good, const char *why, int64_t now_ms)
{
    if (good) {
        for (uint8_t i = 0; i < v->id_count; ++i) {
            remember(v, v->ids[i]);
        }
    }
    queue_report(v, v->ids, v->id_count, v->again, v->again_count, good, good ? NULL : why);
    v->last = v->alert;
    v->last_ok = good;
    v->last_at_ms = now_ms;
    v->has_last = true;
    v->phase = PHASE_IDLE;
    v->next_ms = now_ms; /* There may be more to say. */
}

void sentinel_voice_init(sentinel_voice_t *v, bool on, uint8_t volume)
{
    memset(v, 0, sizeof(*v));
    v->answered_ms = -1;
    v->on = on;
    v->volume = valid_volume(volume) ? volume : SENTINEL_VOICE_DEFAULT_VOLUME;
}

bool sentinel_voice_set(sentinel_voice_t *v, bool on, uint8_t volume, int64_t now_ms)
{
    if (valid_volume(volume)) {
        v->volume = volume;
    }
    if (on == v->on) {
        return false;
    }
    v->on = on;
    v->next_ms = now_ms;
    v->test_wanted = v->test_wanted && on;
    if (on || v->phase == PHASE_IDLE) {
        return false;
    }
    /* Off while speaking: stop, and say why (Sentinel offers it again later). */
    queue_report(v, v->ids, v->id_count, v->again, v->again_count, false, PROBLEM_OFF);
    v->phase = PHASE_IDLE;
    return true;
}

bool sentinel_voice_test(sentinel_voice_t *v)
{
    if (!v->on) {
        return false;
    }
    v->test_wanted = true;
    return true;
}

bool sentinel_voice_next(const sentinel_voice_t *v, sentinel_voice_req_t *out)
{
    memset(out, 0, sizeof(*out));
    if (v->report_pending) {
        *out = (sentinel_voice_req_t) {
            .kind = SENTINEL_VOICE_REQ_REPORT, .path = SENTINEL_VOICE_PATH_PLAYED, .body = v->report
        };
    } else if (v->test_wanted) {
        *out = (sentinel_voice_req_t) {
            .kind = SENTINEL_VOICE_REQ_TEST, .path = SENTINEL_VOICE_PATH_TEST
        };
    } else if (v->phase == PHASE_FETCHING && v->clips_asked < v->clip_count) {
        *out = (sentinel_voice_req_t) {
            .kind = SENTINEL_VOICE_REQ_CLIP, .path = v->clips[v->clips_asked], .slot = v->clips_ok
        };
    }
    return out->kind != SENTINEL_VOICE_REQ_NONE;
}

void sentinel_voice_sent(sentinel_voice_t *v, sentinel_voice_req_kind_t kind, int status, const char *error,
                         int64_t now_ms)
{
    switch (kind) {
    case SENTINEL_VOICE_REQ_REPORT:
        /* Sent once: a lost confirmation is made again when Sentinel offers the item again. */
        v->report_pending = false;
        break;
    case SENTINEL_VOICE_REQ_TEST:
        v->test_wanted = false;
        if (status == 200) {
            v->next_ms = now_ms; /* Ask for it at once. */
        } else if (status == 409) {
            clean(v->problem, sizeof(v->problem), "Voice alerts are off on Sentinel (dashboard: Notifications)",
                  sizeof(v->problem) - 1);
        } else {
            sentinel_http_problem(v->problem, sizeof(v->problem), status, error);
        }
        break;
    case SENTINEL_VOICE_REQ_CLIP:
        if (v->phase != PHASE_FETCHING || v->clips_asked >= v->clip_count) {
            break;
        }
        v->clips_asked++;
        if (status == 200 && (error == NULL || error[0] == '\0')) {
            v->clips_ok++;
        } else if (v->fetch_problem[0] == '\0') {
            char why[SENTINEL_VOICE_PROBLEM_MAX];
            if (status == 200) {
                clean(why, sizeof(why), error, sizeof(why) - 1);
            } else {
                sentinel_http_problem(why, sizeof(why), status, error);
            }
            char text[2 * SENTINEL_VOICE_PROBLEM_MAX];
            snprintf(text, sizeof(text), "the clip could not be fetched: %s", why);
            clean(v->fetch_problem, sizeof(v->fetch_problem), text, ERROR_LIMIT);
        }
        break;
    default:
        break;
    }
}

bool sentinel_voice_poll_due(const sentinel_voice_t *v, int64_t now_ms)
{
    return v->on && v->phase == PHASE_IDLE && !v->player_busy && !v->report_pending && !v->test_wanted &&
           now_ms >= v->next_ms;
}

/* finish_voice: who is new, who is a repeat, and what the batch is about. */
static void start_batch(sentinel_voice_t *v, const cJSON *items)
{
    v->id_count = v->again_count = v->clip_count = 0;
    v->chime = 0;
    memset(&v->alert, 0, sizeof(v->alert));
    const cJSON *item;
    cJSON_ArrayForEach(item, items) {
        if (v->id_count + v->again_count >= SENTINEL_VOICE_ITEMS) {
            break; /* Sentinel sends at most three; any more come on the next request. */
        }
        const int32_t id = cJSON_IsObject(item) ? id_of(cJSON_GetObjectItemCaseSensitive(item, "id")) : 0;
        if (id == 0) {
            continue;
        }
        if (played_before(v, id)) {
            v->again[v->again_count++] = id; /* Spoken already; its confirmation was lost. */
            continue;
        }
        v->ids[v->id_count++] = id;
        const char *clip = string_of(item, "clip");
        if (clip_path(clip)) {
            snprintf(v->clips[v->clip_count++], SENTINEL_VOICE_PATH_MAX, "%s", clip);
        }
        const sentinel_chime_t chime = chime_of(string_of(item, "chime"));
        if (v->chime == 0 || chime > v->chime) {
            v->chime = chime;
            const char *text = string_of(item, "text");
            clean(v->alert.text, sizeof(v->alert.text), text != NULL ? text : "-", TEXT_LIMIT);
            const char *said = string_of(item, "said");
            v->alert.said[0] = '\0';
            if (said != NULL) {
                clean(v->alert.said, sizeof(v->alert.said), said, SAID_LIMIT);
            }
            const char *incident = string_of(item, "incident");
            snprintf(v->alert.incident, sizeof(v->alert.incident), "%s", safe_id(incident) ? incident : "");
            v->alert.level = level_of(string_of(item, "severity"), chime);
        }
    }
    if (v->id_count == 0) {
        if (v->again_count > 0) {
            queue_report(v, v->ids, 0, v->again, v->again_count, true, NULL);
        }
        return;
    }
    if (v->id_count > 1) {
        char more[24];
        snprintf(more, sizeof(more), " (+%u more)", (unsigned)(v->id_count - 1));
        strncat(v->alert.text, more, sizeof(v->alert.text) - strlen(v->alert.text) - 1);
    }
    size_t used = 0;
    v->alert.key[0] = '\0';
    for (uint8_t i = 0; i < v->id_count; ++i) {
        char id[16];
        snprintf(id, sizeof(id), "%s%ld", i > 0 ? "," : "", (long)v->ids[i]);
        (void)append(v->alert.key, sizeof(v->alert.key), &used, id);
    }
    v->clips_asked = v->clips_ok = 0;
    v->fetch_problem[0] = '\0';
    v->phase = PHASE_FETCHING;
}

void sentinel_voice_answer(sentinel_voice_t *v, int status, const char *body, size_t body_len, const char *error,
                           uint32_t poll_ms, int64_t now_ms)
{
    v->next_ms = now_ms + poll_ms; /* Also when it fails: asked again on the next poll. */
    v->answered_ms = now_ms;
    if (status != 200) {
        sentinel_http_problem(v->problem, sizeof(v->problem), status, error);
        return;
    }
    cJSON *root = body != NULL ? cJSON_ParseWithLength(body, body_len) : NULL;
    const cJSON *version = cJSON_GetObjectItemCaseSensitive(root, "v");
    const cJSON *items = cJSON_GetObjectItemCaseSensitive(root, "items");
    const bool v1 = (cJSON_IsNumber(version) && version->valuedouble == SENTINEL_SCHEMA_VERSION) ||
                    (cJSON_IsString(version) && strcmp(version->valuestring, "1") == 0);
    if (!cJSON_IsObject(root) || !v1 || !cJSON_IsArray(items)) {
        cJSON_Delete(root);
        clean(v->problem, sizeof(v->problem), PROBLEM_UNREADABLE, sizeof(v->problem) - 1);
        return;
    }
    v->problem[0] = '\0';
    const cJSON *retry = cJSON_GetObjectItemCaseSensitive(root, "retry_in_s");
    if (cJSON_IsNumber(retry) && retry->valuedouble >= 1) {
        const double s = retry->valuedouble > RETRY_MAX_S ? RETRY_MAX_S : floor(retry->valuedouble);
        v->next_ms = now_ms + (int64_t)s * 1000; /* A clip is still being made. */
    }
    if (v->on && v->phase == PHASE_IDLE && !v->player_busy && !v->report_pending) {
        start_batch(v, items);
    }
    cJSON_Delete(root);
}

void sentinel_voice_set_poll_ms(sentinel_voice_t *v, uint32_t poll_ms)
{
    if (v->answered_ms >= 0 && v->answered_ms + (int64_t)poll_ms < v->next_ms) {
        v->next_ms = v->answered_ms + poll_ms;
    }
}

bool sentinel_voice_take_play(sentinel_voice_t *v, int64_t now_ms, sentinel_voice_play_t *out)
{
    if (v->phase != PHASE_FETCHING || v->clips_asked < v->clip_count || v->player_busy) {
        return false;
    }
    v->phase = PHASE_PLAYING;
    v->play_id++;
    v->player_busy = true;
    v->started_ms = now_ms;
    *out = (sentinel_voice_play_t) {
        .id = v->play_id, .chime = v->chime, .volume = v->volume, .buzz = v->chime == SENTINEL_CHIME_CRITICAL,
        .clips = v->clips_ok,
    };
    return true;
}

void sentinel_voice_played(sentinel_voice_t *v, uint32_t id, bool ok, const char *error, int64_t now_ms)
{
    if (id != v->play_id) {
        return; /* Not ours (an old batch). */
    }
    v->player_busy = false;
    if (v->phase != PHASE_PLAYING) {
        return; /* Already reported (turned off, or timed out). */
    }
    const bool good = ok && v->fetch_problem[0] == '\0';
    char why[SENTINEL_VOICE_PROBLEM_MAX];
    clean(why, sizeof(why), !ok ? (error != NULL && error[0] != '\0' ? error : PROBLEM_UNKNOWN) : v->fetch_problem,
          ERROR_LIMIT);
    finish(v, good, why, now_ms);
}

bool sentinel_voice_check(sentinel_voice_t *v, int64_t now_ms)
{
    if (v->phase != PHASE_PLAYING || now_ms - v->started_ms < SENTINEL_VOICE_PLAY_TIMEOUT_MS) {
        return false;
    }
    finish(v, false, PROBLEM_TIMEOUT, now_ms);
    return true; /* Stop the player; its late answer is ignored. */
}

int64_t sentinel_voice_wake_ms(const sentinel_voice_t *v, bool may_poll, int64_t now_ms)
{
    sentinel_voice_req_t req;
    if (sentinel_voice_next(v, &req) ||
            (v->phase == PHASE_FETCHING && v->clips_asked >= v->clip_count && !v->player_busy)) {
        return now_ms;
    }
    if (v->phase == PHASE_PLAYING) {
        return v->started_ms + SENTINEL_VOICE_PLAY_TIMEOUT_MS;
    }
    if (may_poll && v->on && v->phase == PHASE_IDLE && !v->player_busy) {
        return v->next_ms > now_ms ? v->next_ms : now_ms;
    }
    return INT64_MAX;
}

void sentinel_voice_status(const sentinel_voice_t *v, sentinel_voice_status_t *out)
{
    memset(out, 0, sizeof(*out));
    out->on = v->on;
    out->volume = v->volume;
    out->speaking = v->phase != PHASE_IDLE;
    if (out->speaking) {
        out->now = v->alert;
    }
    out->has_last = v->has_last;
    out->last_ok = v->last_ok;
    out->last_at_ms = v->last_at_ms;
    out->last = v->last;
    if (v->on) {
        memcpy(out->problem, v->problem, sizeof(out->problem));
    }
}

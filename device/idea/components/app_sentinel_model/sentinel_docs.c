// SPDX-License-Identifier: Apache-2.0
/* The documents behind the screens (api-v1.md, console endpoints): the systems list
 * items, a host or a service, the incidents, an incident, the readiness profiles and a
 * re-check's answer. Replies are untrusted: every field is optional, type-checked,
 * bounded as the server bounds it and reduced to printable ASCII. A port of what
 * sentinel_lab.lua and sentinel_ops.lua read from app.docs. */

#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "cJSON.h"
#include "sentinel_model_priv.h"

#define RECHECK_DONE "Re-checked"

static const cJSON *item_of(const cJSON *object, const char *key)
{
    return cJSON_GetObjectItemCaseSensitive(object, key);
}

/* The array at key, or NULL (cJSON_ArrayForEach then visits nothing). */
static const cJSON *array_of(const cJSON *object, const char *key)
{
    const cJSON *item = cJSON_GetObjectItemCaseSensitive(object, key);
    return cJSON_IsArray(item) ? item : NULL;
}

static const char *string_of(const cJSON *object, const char *key)
{
    const cJSON *item = item_of(object, key);
    return cJSON_IsString(item) ? item->valuestring : NULL;
}

/* clean_text(value or fallback): printable ASCII, cut with "..." beyond limit. */
static void text_of(char *dst, size_t size, const cJSON *object, const char *key, const char *fallback)
{
    const char *value = string_of(object, key);
    sentinel_clean_text(dst, size, value != NULL ? value : fallback, SIZE_MAX, size - 1);
}

/* tonumber(): a number, or a numeric string. */
static bool number_of(const cJSON *item, double *out)
{
    if (cJSON_IsNumber(item)) {
        *out = item->valuedouble;
        return !isnan(*out) && !isinf(*out);
    }
    if (cJSON_IsString(item) && item->valuestring[0] != '\0') {
        char *end = NULL;
        const double n = strtod(item->valuestring, &end);
        if (end != NULL && *end == '\0' && !isnan(n) && !isinf(n)) {
            *out = n;
            return true;
        }
    }
    return false;
}

static long clamp_long(double n, long lo, long hi)
{
    n = floor(n);
    return n < (double)lo ? lo : n > (double)hi ? hi : (long)n;
}

static sentinel_state_t state_of(const char *text)
{
    static const struct {
        const char *name;
        sentinel_state_t state;
    } KNOWN[] = {
        {"HEALTHY", SENTINEL_STATE_HEALTHY}, {"DEGRADED", SENTINEL_STATE_DEGRADED},
        {"CRITICAL", SENTINEL_STATE_CRITICAL}, {"OFFLINE", SENTINEL_STATE_OFFLINE},
    };
    for (size_t i = 0; text != NULL && i < sizeof(KNOWN) / sizeof(KNOWN[0]); ++i) {
        if (strcmp(text, KNOWN[i].name) == 0) {
            return KNOWN[i].state;
        }
    }
    return SENTINEL_STATE_UNKNOWN;
}

/* safe_level: ok, warn, crit, else none. */
static sentinel_level_t level_of(const char *text)
{
    if (text == NULL) {
        return SENTINEL_LEVEL_NONE;
    }
    if (strcmp(text, "ok") == 0) {
        return SENTINEL_LEVEL_OK;
    }
    if (strcmp(text, "warn") == 0) {
        return SENTINEL_LEVEL_WARN;
    }
    return strcmp(text, "crit") == 0 ? SENTINEL_LEVEL_CRIT : SENTINEL_LEVEL_NONE;
}

/* STATE_LEVEL for a readiness requirement's state. */
static sentinel_level_t requirement_level(const char *state)
{
    static const struct {
        const char *name;
        sentinel_level_t level;
    } KNOWN[] = {
        {"HEALTHY", SENTINEL_LEVEL_OK}, {"DEGRADED", SENTINEL_LEVEL_WARN}, {"CRITICAL", SENTINEL_LEVEL_CRIT},
        {"OFFLINE", SENTINEL_LEVEL_CRIT}, {"PASS", SENTINEL_LEVEL_OK}, {"WARN", SENTINEL_LEVEL_WARN},
        {"FAIL", SENTINEL_LEVEL_CRIT}, {"WARNING", SENTINEL_LEVEL_WARN}, {"READY", SENTINEL_LEVEL_OK},
        {"READY_WITH_WARNINGS", SENTINEL_LEVEL_WARN}, {"NOT_READY", SENTINEL_LEVEL_CRIT},
    };
    for (size_t i = 0; state != NULL && i < sizeof(KNOWN) / sizeof(KNOWN[0]); ++i) {
        if (strcmp(state, KNOWN[i].name) == 0) {
            return KNOWN[i].level;
        }
    }
    return SENTINEL_LEVEL_NONE;
}

static sentinel_verdict_t verdict_of(const char *text)
{
    if (text == NULL) {
        return SENTINEL_VERDICT_UNKNOWN;
    }
    if (strcmp(text, "READY") == 0) {
        return SENTINEL_VERDICT_READY;
    }
    if (strcmp(text, "READY_WITH_WARNINGS") == 0) {
        return SENTINEL_VERDICT_WARNINGS;
    }
    return strcmp(text, "NOT_READY") == 0 ? SENTINEL_VERDICT_NOT_READY : SENTINEL_VERDICT_UNKNOWN;
}

/* Systems list ------------------------------------------------------------------- */

void sentinel_docs_system_list(const cJSON *root, sentinel_system_list_t *out)
{
    memset(out, 0, sizeof(*out));
    const cJSON *item;
    cJSON_ArrayForEach(item, array_of(root, "items")) {
        const char *id = cJSON_IsObject(item) ? string_of(item, "id") : NULL;
        if (!sentinel_safe_id(id)) {
            continue;
        }
        if (out->count >= SENTINEL_LIST_MAX) {
            break;
        }
        sentinel_system_item_t *it = &out->item[out->count++];
        const char *kind = string_of(item, "kind");
        it->is_host = kind != NULL && strcmp(kind, "host") == 0;
        it->state = state_of(string_of(item, "state"));
        snprintf(it->id, sizeof(it->id), "%s", id);
        text_of(it->name, sizeof(it->name), item, "name", "-");
        text_of(it->line, sizeof(it->line), item, "line", "-");
        text_of(it->seen, sizeof(it->seen), item, "seen", "");
        double lat;
        it->has_lat = number_of(item_of(item, "lat"), &lat);
        it->lat = it->has_lat ? clamp_long(lat, -999999, 999999) : 0;
    }
}

/* A host or a service ------------------------------------------------------------ */

static void parse_series(const cJSON *values, int32_t *out, uint8_t *count)
{
    *count = 0;
    const cJSON *array = cJSON_IsArray(values) ? values : NULL;
    const cJSON *v;
    cJSON_ArrayForEach(v, array) {
        if (*count >= SENTINEL_SERIES_POINTS) {
            break;
        }
        double n = 0;
        (void)number_of(v, &n); /* tonumber(v) or 0 */
        out[(*count)++] = (int32_t)clamp_long(n, -1000000, 1000000);
    }
}

static void parse_system(const cJSON *root, sentinel_system_doc_t *out)
{
    memset(out, 0, sizeof(*out));
    const char *kind = string_of(root, "kind");
    out->is_host = kind != NULL && strcmp(kind, "host") == 0;
    const char *id = string_of(root, "id");
    snprintf(out->id, sizeof(out->id), "%s", sentinel_safe_id(id) ? id : "");
    text_of(out->name, sizeof(out->name), root, "name", "SYSTEM");
    out->state = state_of(string_of(root, "state"));
    text_of(out->sub, sizeof(out->sub), root, "sub", "");

    /* "State: CRITICAL since 1 d 1 h ago": the chip says for how long. */
    const cJSON *lines = item_of(root, "lines");
    const cJSON *first = cJSON_IsArray(lines) ? cJSON_GetArrayItem(lines, 0) : NULL;
    if (cJSON_IsString(first)) {
        const char *since = strstr(first->valuestring, "since ");
        const char *ago = since != NULL ? strstr(since + 6, " ago") : NULL;
        if (ago != NULL) {
            out->has_since = true;
            sentinel_clean_text(out->since, sizeof(out->since), since + 6, (size_t)(ago - since - 6),
                                sizeof(out->since) - 1);
        }
    }

    const cJSON *item;
    cJSON_ArrayForEach(item, array_of(root, "tiles")) {
        if (out->tiles >= SENTINEL_GAUGES) {
            break;
        }
        sentinel_tile_t *t = &out->tile[out->tiles++];
        if (!cJSON_IsObject(item)) {
            continue; /* An empty tile: "-" and no value. */
        }
        t->has_value = number_of(item_of(item, "v"), &t->value);
        text_of(t->k, sizeof(t->k), item, "k", "");
        text_of(t->t, sizeof(t->t), item, "t", "-");
        text_of(t->s, sizeof(t->s), item, "s", "");
        t->l = level_of(string_of(item, "l"));
    }
    cJSON_ArrayForEach(item, array_of(root, "reasons")) {
        if (out->reasons >= SENTINEL_REASONS) {
            break;
        }
        if (cJSON_IsObject(item)) {
            text_of(out->reason[out->reasons].t, sizeof(out->reason[0].t), item, "t", "-");
            out->reason[out->reasons].l = level_of(string_of(item, "l"));
            out->reasons++;
        }
    }
    cJSON_ArrayForEach(item, array_of(root, "rows")) {
        if (out->rows >= SENTINEL_FACT_ROWS) {
            break;
        }
        if (cJSON_IsObject(item)) {
            text_of(out->row[out->rows].t, sizeof(out->row[0].t), item, "t", "-");
            text_of(out->row[out->rows].v, sizeof(out->row[0].v), item, "v", "-");
            out->row[out->rows].l = level_of(string_of(item, "l"));
            out->rows++;
        }
    }
    cJSON_ArrayForEach(item, array_of(root, "facts")) {
        if (out->facts >= SENTINEL_FACT_ROWS) {
            break;
        }
        if (cJSON_IsArray(item)) {
            const cJSON *k = cJSON_GetArrayItem(item, 0);
            const cJSON *v = cJSON_GetArrayItem(item, 1);
            sentinel_clean_text(out->fact[out->facts].k, sizeof(out->fact[0].k),
                                cJSON_IsString(k) ? k->valuestring : "-", SIZE_MAX, sizeof(out->fact[0].k) - 1);
            sentinel_clean_text(out->fact[out->facts].v, sizeof(out->fact[0].v),
                                cJSON_IsString(v) ? v->valuestring : "-", SIZE_MAX, sizeof(out->fact[0].v) - 1);
            out->facts++;
        }
    }
    const cJSON *series = item_of(root, "series");
    static const char *const SERIES[SENTINEL_SERIES_COUNT] = {"cpu", "mem", "lat"};
    for (size_t i = 0; cJSON_IsObject(series) && i < SENTINEL_SERIES_COUNT; ++i) {
        parse_series(item_of(series, SERIES[i]), out->series[i], &out->series_n[i]);
    }

    double n;
    out->has_lat = number_of(item_of(root, "lat"), &n);
    out->lat = out->has_lat ? clamp_long(n, -999999, 999999) : 0;
    out->has_avg = number_of(item_of(root, "avg"), &n);
    out->avg = out->has_avg ? clamp_long(n, -999999, 999999) : 0;
    out->has_max = number_of(item_of(root, "max"), &n);
    out->max = out->has_max ? clamp_long(n, -999999, 999999) : 0;
    out->has_pct = number_of(item_of(root, "pct"), &n);
    out->pct = out->has_pct ? clamp_long(n, -999, 999) : 0;
    out->runs = number_of(item_of(root, "runs"), &n) ? clamp_long(n, 0, 99999) : 0;
    const char *strip = string_of(root, "strip");
    if (strip != NULL) {
        /* The last cells, oldest first (the board shows SENTINEL_STRIP_CELLS). */
        const size_t len = strlen(strip);
        const size_t from = len > SENTINEL_STRIP_CELLS ? len - SENTINEL_STRIP_CELLS : 0;
        snprintf(out->strip, sizeof(out->strip), "%s", strip + from);
    }
    text_of(out->obs, sizeof(out->obs), root, "obs", "");
    text_of(out->exp, sizeof(out->exp), root, "exp", "");
    out->has_seen = string_of(root, "seen") != NULL;
    text_of(out->seen, sizeof(out->seen), root, "seen", "?");
    const char *type = string_of(root, "type");
    out->jenkins = type != NULL && strcmp(type, "jenkins") == 0;
    if (out->jenkins) {
        cJSON_ArrayForEach(item, array_of(root, "lines")) {
            if (out->lines >= SENTINEL_JENKINS_LINES) {
                break;
            }
            sentinel_clean_text(out->line[out->lines], sizeof(out->line[0]),
                                cJSON_IsString(item) ? item->valuestring : "-", SIZE_MAX, 100);
            out->lines++;
        }
    }
}

/* Incidents ----------------------------------------------------------------------- */

static void parse_incident_list(const cJSON *root, sentinel_incident_list_t *out)
{
    memset(out, 0, sizeof(*out));
    const cJSON *item;
    cJSON_ArrayForEach(item, array_of(root, "items")) {
        if (out->count >= SENTINEL_INCIDENT_ITEMS) {
            break;
        }
        const char *id = cJSON_IsObject(item) ? string_of(item, "id") : NULL;
        if (!sentinel_safe_id(id)) {
            continue;
        }
        sentinel_incident_item_t *it = &out->item[out->count++];
        snprintf(it->id, sizeof(it->id), "%s", id);
        text_of(it->title, sizeof(it->title), item, "title", "-");
        const char *severity = string_of(item, "severity");
        it->critical = severity != NULL && strcmp(severity, "CRITICAL") == 0;
        const char *status = string_of(item, "status");
        it->active = status != NULL && strcmp(status, "ACTIVE") == 0;
        it->ack = cJSON_IsTrue(item_of(item, "ack"));
        text_of(it->when, sizeof(it->when), item, "when", "-");
        text_of(it->summary, sizeof(it->summary), item, "summary", "");
    }
}

static void parse_incident(const cJSON *root, sentinel_incident_doc_t *out)
{
    memset(out, 0, sizeof(*out));
    const char *id = string_of(root, "id");
    snprintf(out->id, sizeof(out->id), "%s", sentinel_safe_id(id) ? id : "");
    text_of(out->title, sizeof(out->title), root, "title", "-");
    const char *severity = string_of(root, "severity");
    out->critical = severity != NULL && strcmp(severity, "CRITICAL") == 0;
    const char *status = string_of(root, "status");
    out->active = status != NULL && strcmp(status, "ACTIVE") == 0;
    text_of(out->summary, sizeof(out->summary), root, "summary", "-");
    out->can_ack = cJSON_IsTrue(item_of(root, "can_ack"));
    text_of(out->when, sizeof(out->when), root, "when", "-");
    out->has_ack_by = cJSON_IsString(item_of(root, "ack_by"));
    text_of(out->ack_by, sizeof(out->ack_by), root, "ack_by", "");
    const cJSON *ai = item_of(root, "ai");
    out->has_ai = cJSON_IsObject(ai) && cJSON_IsString(item_of(ai, "t"));
    if (out->has_ai) {
        text_of(out->ai_t, sizeof(out->ai_t), ai, "t", "");
        out->ai_older = cJSON_IsTrue(item_of(ai, "older"));
        text_of(out->ai_when, sizeof(out->ai_when), ai, "when", "-");
    }
    const cJSON *item;
    cJSON_ArrayForEach(item, array_of(root, "lines")) {
        if (out->lines >= SENTINEL_INCIDENT_LINES) {
            break;
        }
        sentinel_clean_text(out->line[out->lines], sizeof(out->line[0]),
                            cJSON_IsString(item) ? item->valuestring : "-", SIZE_MAX, 160);
        out->lines++;
    }
}

/* Readiness ----------------------------------------------------------------------- */

static void parse_profile(const cJSON *item, sentinel_profile_doc_t *out)
{
    memset(out, 0, sizeof(*out));
    sentinel_safe_name(out->name, sizeof(out->name), string_of(item, "name"));
    const char *title = string_of(item, "title");
    sentinel_clean_text(out->title, sizeof(out->title), title != NULL ? title : string_of(item, "name"), SIZE_MAX,
                        60);
    const char *verdict = string_of(item, "verdict");
    out->has_verdict = verdict != NULL;
    out->verdict = verdict_of(verdict);
    text_of(out->when, sizeof(out->when), item, "when", "-");
    const cJSON *counts = item_of(item, "counts");
    out->has_counts = cJSON_IsObject(counts);
    double n;
    out->pass = out->has_counts && number_of(item_of(counts, "pass"), &n) ? clamp_long(n, 0, 9999) : 0;
    out->warn = out->has_counts && number_of(item_of(counts, "warn"), &n) ? clamp_long(n, 0, 9999) : 0;
    out->fail = out->has_counts && number_of(item_of(counts, "fail"), &n) ? clamp_long(n, 0, 9999) : 0;
    out->unknown = out->has_counts && number_of(item_of(counts, "unknown"), &n) ? clamp_long(n, 0, 9999) : 0;
    const cJSON *line;
    cJSON_ArrayForEach(line, array_of(item, "lines")) {
        if (out->lines >= SENTINEL_REQUIREMENTS) {
            break;
        }
        if (!cJSON_IsObject(line)) {
            continue;
        }
        out->line[out->lines].level = requirement_level(string_of(line, "state"));
        text_of(out->line[out->lines].text, sizeof(out->line[0].text), line, "text", "-");
        out->line[out->lines].has_fix = string_of(line, "fix") != NULL;
        text_of(out->line[out->lines].fix, sizeof(out->line[0].fix), line, "fix", "");
        out->lines++;
    }
}

static void parse_readiness(const cJSON *root, sentinel_profile_list_t *out)
{
    memset(out, 0, sizeof(*out));
    const cJSON *item;
    cJSON_ArrayForEach(item, array_of(root, "items")) {
        if (out->count >= SENTINEL_PROFILE_ROWS) {
            break;
        }
        if (cJSON_IsObject(item)) {
            parse_profile(item, &out->item[out->count++]);
        }
    }
}

/* Applying ------------------------------------------------------------------------ */

static void copy_subject(char *dst, const char *subject)
{
    snprintf(dst, SENTINEL_SUBJECT_MAX, "%s", subject != NULL ? subject : "");
}

/* finish_doc: a good copy replaces the last one; a failure is kept beside it. A per-item
 * document about another item replaces it (its error is about the new one). */
static cJSON *begin(sentinel_doc_state_t *state, const sentinel_reply_t *reply)
{
    const char *subject = reply->subject != NULL ? reply->subject : "";
    if (strncmp(state->subject, subject, sizeof(state->subject)) != 0) {
        memset(state, 0, sizeof(*state));
        copy_subject(state->subject, subject);
    }
    cJSON *root = sentinel_parse_doc(reply, state->error);
    state->has_error = root == NULL;
    if (root == NULL) {
        return NULL;
    }
    state->error[0] = '\0';
    return root;
}

static bool done(sentinel_doc_state_t *state, cJSON *root, int64_t now_ms)
{
    cJSON_Delete(root);
    state->has_doc = true;
    state->at_ms = now_ms;
    return true;
}

/* finish_action for a re-check: the profile as just evaluated, or why not. */
static bool apply_recheck(sentinel_model_t *model, const sentinel_reply_t *reply, int64_t now_ms)
{
    sentinel_doc_state_t *state = &model->recheck_state;
    model->action_busy = false;
    cJSON *root = begin(state, reply);
    const cJSON *items = root != NULL ? item_of(root, "items") : NULL;
    const cJSON *first = cJSON_IsArray(items) ? cJSON_GetArrayItem(items, 0) : NULL;
    if (!cJSON_IsObject(first)) {
        char text[2 * SENTINEL_PROBLEM_MAX];
        snprintf(text, sizeof(text), "Re-check failed: %s", root == NULL ? state->error : "Unreadable reply from Sentinel");
        sentinel_model_notice(model, text, SENTINEL_LEVEL_CRIT, false, now_ms);
        cJSON_Delete(root);
        state->has_doc = false;
        return false;
    }
    parse_profile(first, &model->recheck);
    sentinel_model_notice(model, RECHECK_DONE, SENTINEL_LEVEL_OK, false, now_ms);
    return done(state, root, now_ms);
}

bool sentinel_docs_apply(sentinel_model_t *model, const sentinel_reply_t *reply, int64_t now_ms)
{
    cJSON *root;
    switch (reply->doc) {
    case SENTINEL_DOC_SYSTEM:
        if ((root = begin(&model->system_state, reply)) == NULL) {
            return false;
        }
        parse_system(root, &model->system);
        return done(&model->system_state, root, now_ms);
    case SENTINEL_DOC_INCIDENTS:
        if ((root = begin(&model->incidents_state, reply)) == NULL) {
            return false;
        }
        parse_incident_list(root, &model->incidents);
        return done(&model->incidents_state, root, now_ms);
    case SENTINEL_DOC_INCIDENT:
        if ((root = begin(&model->incident_state, reply)) == NULL) {
            return false;
        }
        parse_incident(root, &model->incident);
        return done(&model->incident_state, root, now_ms);
    case SENTINEL_DOC_READINESS:
        if ((root = begin(&model->readiness_state, reply)) == NULL) {
            return false;
        }
        parse_readiness(root, &model->readiness);
        return done(&model->readiness_state, root, now_ms);
    case SENTINEL_DOC_RECHECK:
        return apply_recheck(model, reply, now_ms);
    default:
        return false;
    }
}

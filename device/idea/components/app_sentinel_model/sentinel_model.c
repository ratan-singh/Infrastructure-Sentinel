// SPDX-License-Identifier: Apache-2.0
/* Parsing of the device API replies and the connection state; a port of
 * sentinel_base.lua (parse_*) and main.lua (finish_*). Replies are untrusted:
 * every field is optional, bounded and type-checked. */

#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "cJSON.h"
#include "sentinel_model_priv.h"

#define MIN_POLL_S 5
#define MAX_POLL_S 300
#define MIN_STALE_S 10
#define MAX_STALE_S 3600
#define MAX_COUNT 9999
#define STALE_POLLS 2 /* Never treat data as live for less than two poll intervals. */

#define PROBLEM_UNREADABLE "Unreadable reply from Sentinel"
#define ACK_BUSY "Acknowledging..."
#define ACK_DONE "Acknowledged"
#define RECHECK_BUSY "Re-checking (up to a minute)..."
#define PROBLEM_VERSION "Unsupported reply version (this app needs v1)"

/* tonumber + floor + clamp (clamp_int); numeric strings count as numbers. */
static long clamp_int(const cJSON *item, long lo, long hi, long fallback)
{
    double n;
    if (cJSON_IsNumber(item)) {
        n = item->valuedouble;
    } else if (cJSON_IsString(item) && item->valuestring[0] != '\0') {
        char *end = NULL;
        n = strtod(item->valuestring, &end);
        if (end == NULL || *end != '\0') {
            return fallback;
        }
    } else {
        return fallback;
    }
    if (isnan(n)) {
        return fallback;
    }
    n = floor(n);
    if (n < (double)lo) {
        return lo;
    }
    if (n > (double)hi) {
        return hi;
    }
    return (long)n;
}

static const char *string_of(const cJSON *object, const char *key)
{
    const cJSON *item = cJSON_GetObjectItemCaseSensitive(object, key);
    return cJSON_IsString(item) ? item->valuestring : NULL;
}

static bool string_is(const cJSON *object, const char *key, const char *expected)
{
    const char *value = string_of(object, key);
    return value != NULL && strcmp(value, expected) == 0;
}

static sentinel_state_t state_of(const char *text)
{
    static const struct {
        const char *name;
        sentinel_state_t state;
    } known[] = {
        {"HEALTHY", SENTINEL_STATE_HEALTHY},
        {"DEGRADED", SENTINEL_STATE_DEGRADED},
        {"CRITICAL", SENTINEL_STATE_CRITICAL},
        {"OFFLINE", SENTINEL_STATE_OFFLINE},
    };
    for (size_t i = 0; text != NULL && i < sizeof(known) / sizeof(known[0]); ++i) {
        if (strcmp(text, known[i].name) == 0) {
            return known[i].state;
        }
    }
    return SENTINEL_STATE_UNKNOWN;
}

/* safe_id: 1..64 bytes of [A-Za-z0-9_.-]. */
bool sentinel_safe_id(const char *id)
{
    if (id == NULL) {
        return false;
    }
    const size_t len = strlen(id);
    if (len == 0 || len >= SENTINEL_ID_MAX) {
        return false;
    }
    for (size_t i = 0; i < len; ++i) {
        const char c = id[i];
        const bool ok = (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9') ||
                        c == '_' || c == '-' || c == '.';
        if (!ok) {
            return false;
        }
    }
    return true;
}

/* safe_name: the characters of [A-Za-z0-9._-], at most 24 ("?" for nothing). */
void sentinel_safe_name(char *dst, size_t dst_size, const char *value)
{
    if (dst_size == 0) {
        return;
    }
    size_t n = 0;
    for (const char *c = value != NULL ? value : "?"; *c != '\0' && n < 24 && n + 1 < dst_size; ++c) {
        const bool ok = (*c >= 'a' && *c <= 'z') || (*c >= 'A' && *c <= 'Z') || (*c >= '0' && *c <= '9') ||
                        *c == '_' || *c == '-' || *c == '.';
        if (ok) {
            dst[n++] = *c;
        }
    }
    dst[n] = '\0';
}

static void set_problem(char *dst, const char *text)
{
    sentinel_clean_text(dst, SENTINEL_PROBLEM_MAX, text, SIZE_MAX, SENTINEL_PROBLEM_MAX - 1);
}

/* Parse a reply as a v1 JSON object (parse_doc); NULL with a problem otherwise. */
cJSON *sentinel_parse_doc(const sentinel_reply_t *reply, char *problem)
{
    if (reply->http_status != 200) {
        sentinel_http_problem(problem, SENTINEL_PROBLEM_MAX, reply->http_status, reply->transport_error);
        return NULL;
    }
    cJSON *root = reply->body != NULL ? cJSON_ParseWithLength(reply->body, reply->body_len) : NULL;
    if (!cJSON_IsObject(root)) {
        cJSON_Delete(root);
        set_problem(problem, PROBLEM_UNREADABLE);
        return NULL;
    }
    const cJSON *version = cJSON_GetObjectItemCaseSensitive(root, "v");
    const bool v1 = (cJSON_IsNumber(version) && version->valuedouble == SENTINEL_SCHEMA_VERSION) ||
                    (cJSON_IsString(version) && strcmp(version->valuestring, "1") == 0);
    if (!v1) {
        cJSON_Delete(root);
        set_problem(problem, PROBLEM_VERSION);
        return NULL;
    }
    return root;
}

static sentinel_counts_t parse_counts(const cJSON *counts)
{
    sentinel_counts_t out = {0};
    if (!cJSON_IsObject(counts)) {
        return out;
    }
    out.present = true;
    out.total = (uint16_t)clamp_int(cJSON_GetObjectItemCaseSensitive(counts, "total"), 0, MAX_COUNT, 0);
    out.healthy = (uint16_t)clamp_int(cJSON_GetObjectItemCaseSensitive(counts, "healthy"), 0, MAX_COUNT, 0);
    out.degraded = (uint16_t)clamp_int(cJSON_GetObjectItemCaseSensitive(counts, "degraded"), 0, MAX_COUNT, 0);
    out.critical = (uint16_t)clamp_int(cJSON_GetObjectItemCaseSensitive(counts, "critical"), 0, MAX_COUNT, 0);
    out.offline = (uint16_t)clamp_int(cJSON_GetObjectItemCaseSensitive(counts, "offline"), 0, MAX_COUNT, 0);
    out.unknown = (uint16_t)clamp_int(cJSON_GetObjectItemCaseSensitive(counts, "unknown"), 0, MAX_COUNT, 0);
    return out;
}

/* Open incidents: counts and up to four, critical and unacknowledged first. */
static sentinel_incidents_t parse_incidents(const cJSON *inc)
{
    sentinel_incidents_t out = {0};
    if (!cJSON_IsObject(inc)) {
        return out;
    }
    out.present = true;
    out.active = (uint16_t)clamp_int(cJSON_GetObjectItemCaseSensitive(inc, "active"), 0, MAX_COUNT, 0);
    out.critical = (uint16_t)clamp_int(cJSON_GetObjectItemCaseSensitive(inc, "critical"), 0, MAX_COUNT, 0);
    out.unacked = (uint16_t)clamp_int(cJSON_GetObjectItemCaseSensitive(inc, "unacknowledged"), 0, MAX_COUNT, 0);
    const cJSON *list = cJSON_GetObjectItemCaseSensitive(inc, "list");
    if (!cJSON_IsArray(list)) {
        return out;
    }
    int index = 0;
    const cJSON *item;
    cJSON_ArrayForEach(item, list) {
        if (index++ >= SENTINEL_INCIDENT_LIST) {
            break;
        }
        if (cJSON_IsObject(item) && string_is(item, "severity", "CRITICAL") &&
                !cJSON_IsTrue(cJSON_GetObjectItemCaseSensitive(item, "ack"))) {
            out.critical_unacked++;
        }
    }
    return out;
}

static sentinel_ready_counts_t parse_ready_counts(const cJSON *counts)
{
    sentinel_ready_counts_t out = {0};
    if (!cJSON_IsObject(counts)) {
        return out;
    }
    out.present = true;
    out.total = (uint16_t)clamp_int(cJSON_GetObjectItemCaseSensitive(counts, "total"), 0, MAX_COUNT, 0);
    out.ready = (uint16_t)clamp_int(cJSON_GetObjectItemCaseSensitive(counts, "ready"), 0, MAX_COUNT, 0);
    out.warnings = (uint16_t)clamp_int(cJSON_GetObjectItemCaseSensitive(counts, "warnings"), 0, MAX_COUNT, 0);
    out.not_ready = (uint16_t)clamp_int(cJSON_GetObjectItemCaseSensitive(counts, "not_ready"), 0, MAX_COUNT, 0);
    out.unknown = (uint16_t)clamp_int(cJSON_GetObjectItemCaseSensitive(counts, "unknown"), 0, MAX_COUNT, 0);
    return out;
}

static void parse_summary(const cJSON *root, sentinel_summary_t *out)
{
    *out = (sentinel_summary_t) {
        0
    };
    out->poll_s = (uint32_t)clamp_int(cJSON_GetObjectItemCaseSensitive(root, "poll_after_s"), MIN_POLL_S,
                                      MAX_POLL_S, SENTINEL_DEFAULT_POLL_S);
    out->stale_s = (uint32_t)clamp_int(cJSON_GetObjectItemCaseSensitive(root, "stale_after_s"), MIN_STALE_S,
                                       MAX_STALE_S, SENTINEL_DEFAULT_STALE_S);
    out->hosts = parse_counts(cJSON_GetObjectItemCaseSensitive(root, "hosts"));
    out->services = parse_counts(cJSON_GetObjectItemCaseSensitive(root, "services"));
    out->incidents = parse_incidents(cJSON_GetObjectItemCaseSensitive(root, "incidents"));
    const cJSON *readiness = cJSON_GetObjectItemCaseSensitive(root, "readiness");
    if (cJSON_IsArray(readiness)) {
        const cJSON *item;
        cJSON_ArrayForEach(item, readiness) {
            if (out->readiness_count >= SENTINEL_READINESS_LIST) {
                break;
            }
            if (cJSON_IsObject(item)) {
                out->readiness_count++;
                if (string_is(item, "verdict", "READY")) {
                    out->readiness_ready++;
                }
            }
        }
    }
    out->ready = parse_ready_counts(cJSON_GetObjectItemCaseSensitive(root, "readiness_counts"));
}

/* The systems list: ring items in the server's order (worst first) and the worst one. */
static void parse_systems(const cJSON *root, sentinel_systems_t *out)
{
    memset(out, 0, sizeof(*out));
    const cJSON *items = cJSON_GetObjectItemCaseSensitive(root, "items");
    if (!cJSON_IsArray(items)) {
        return;
    }
    const cJSON *item;
    cJSON_ArrayForEach(item, items) {
        const char *id = cJSON_IsObject(item) ? string_of(item, "id") : NULL;
        if (!sentinel_safe_id(id)) {
            continue;
        }
        const char *state_text = string_of(item, "state");
        const bool is_host = string_is(item, "kind", "host");
        const sentinel_ring_item_t ring = {
            .is_host = is_host,
            .state = state_of(state_text),
            .healthy = state_text != NULL && strcmp(state_text, "HEALTHY") == 0,
        };
        if (is_host && out->host_count < SENTINEL_RING_MAX) {
            out->hosts[out->host_count++] = ring;
        } else if (!is_host && out->service_count < SENTINEL_RING_MAX) {
            out->services[out->service_count++] = ring;
        }
        if (!out->has_worst && !ring.healthy) {
            out->has_worst = true;
            out->worst_is_host = is_host;
            out->worst_state = ring.state;
            snprintf(out->worst_id, sizeof(out->worst_id), "%s", id);
            const cJSON *name = cJSON_GetObjectItemCaseSensitive(item, "name");
            sentinel_clean_text(out->worst_name, sizeof(out->worst_name),
                                cJSON_IsString(name) ? name->valuestring : "?", SIZE_MAX, SENTINEL_NAME_MAX - 1);
            const char *line = string_of(item, "line");
            out->worst_has_line = line != NULL;
            if (line != NULL) {
                sentinel_clean_text(out->worst_line, sizeof(out->worst_line), line, SIZE_MAX,
                                    SENTINEL_LINE_MAX - 1);
            }
        }
    }
}

static bool apply_summary(sentinel_model_t *model, const sentinel_reply_t *reply, int64_t now_ms)
{
    char problem[SENTINEL_PROBLEM_MAX];
    cJSON *root = sentinel_parse_doc(reply, problem);
    if (root == NULL) {
        model->has_error = true;
        memcpy(model->last_error, problem, sizeof(problem));
        return false;
    }
    parse_summary(root, &model->summary);
    cJSON_Delete(root);
    model->has_summary = true;
    model->last_ok_ms = now_ms;
    model->has_error = false;
    model->last_error[0] = '\0';
    model->poll_ms = model->summary.poll_s * 1000U;
    const uint32_t stale_s = model->summary.stale_s > STALE_POLLS * model->summary.poll_s
                             ? model->summary.stale_s : STALE_POLLS * model->summary.poll_s;
    model->stale_ms = stale_s * 1000U;
    return true;
}

static bool apply_systems(sentinel_model_t *model, const sentinel_reply_t *reply, int64_t now_ms)
{
    sentinel_doc_state_t *state = &model->systems_state;
    cJSON *root = sentinel_parse_doc(reply, state->error);
    if (root == NULL) {
        state->has_error = true;
        return false;
    }
    parse_systems(root, &model->systems);
    sentinel_docs_system_list(root, &model->system_list); /* The same list for the Systems screen. */
    cJSON_Delete(root);
    state->has_doc = true;
    state->at_ms = now_ms;
    state->has_error = false;
    state->error[0] = '\0';
    return true;
}

/* A voice answer only marks the board as listening here; playing is device work. */
static bool apply_voice(sentinel_model_t *model, const sentinel_reply_t *reply, int64_t now_ms)
{
    char problem[SENTINEL_PROBLEM_MAX];
    cJSON *root = sentinel_parse_doc(reply, problem);
    if (root == NULL) {
        return false;
    }
    const bool ok = cJSON_IsArray(cJSON_GetObjectItemCaseSensitive(root, "items"));
    cJSON_Delete(root);
    if (ok) {
        model->voice_heard = true;
        model->voice_heard_ms = now_ms;
    }
    return ok;
}

sentinel_model_t *sentinel_model_create(void)
{
    sentinel_model_t *model = calloc(1, sizeof(*model));
    if (model == NULL) {
        return NULL;
    }
    model->setup.state = SENTINEL_SETUP_READY;
    model->poll_ms = SENTINEL_DEFAULT_POLL_S * 1000U;
    model->stale_ms = SENTINEL_DEFAULT_STALE_S * 1000U;
    model->voice.on = SENTINEL_VOICE_DEFAULT_ON;
    model->voice.volume = SENTINEL_VOICE_DEFAULT_VOLUME;
    return model;
}

void sentinel_model_destroy(sentinel_model_t *model)
{
    free(model);
}

void sentinel_model_set_setup(sentinel_model_t *model, const sentinel_setup_status_t *status)
{
    if (model == NULL) {
        return;
    }
    sentinel_setup_status_t *setup = &model->setup;
    memset(setup, 0, sizeof(*setup));
    if (status == NULL) {
        return;
    }
    setup->state = (unsigned)status->state < SENTINEL_SETUP_COUNT ? status->state : SENTINEL_SETUP_UNCONFIGURED;
    /* The link's text is untrusted in the same way as a reply: bounded, printable ASCII. */
    sentinel_clean_text(setup->detail, sizeof(setup->detail), status->detail,
                        strnlen(status->detail, sizeof(status->detail)), sizeof(setup->detail) - 1);
    sentinel_clean_text(setup->problem, sizeof(setup->problem), status->problem,
                        strnlen(status->problem, sizeof(status->problem)), sizeof(setup->problem) - 1);
    sentinel_clean_text(setup->server, sizeof(setup->server), status->server,
                        strnlen(status->server, sizeof(status->server)), sizeof(setup->server) - 1);
    sentinel_clean_text(setup->board, sizeof(setup->board), status->board,
                        strnlen(status->board, sizeof(status->board)), sizeof(setup->board) - 1);
    setup->retry_at_ms = status->retry_at_ms > 0 ? status->retry_at_ms : 0;
}

void sentinel_model_set_voice(sentinel_model_t *model, bool on, bool speaking)
{
    if (model == NULL) {
        return;
    }
    model->voice.on = on;
    model->voice.speaking = on && speaking;
}

static void clean_alert(sentinel_voice_alert_t *dst, const sentinel_voice_alert_t *src)
{
    sentinel_clean_text(dst->key, sizeof(dst->key), src->key, strnlen(src->key, sizeof(src->key)),
                        sizeof(dst->key) - 1);
    dst->level = (unsigned)src->level <= SENTINEL_LEVEL_CRIT ? src->level : SENTINEL_LEVEL_NONE;
    sentinel_clean_text(dst->text, sizeof(dst->text), src->text, strnlen(src->text, sizeof(src->text)),
                        sizeof(dst->text) - 1);
    sentinel_clean_text(dst->said, sizeof(dst->said), src->said, strnlen(src->said, sizeof(src->said)),
                        sizeof(dst->said) - 1);
    char id[SENTINEL_ID_MAX];
    snprintf(id, sizeof(id), "%.*s", (int)strnlen(src->incident, sizeof(src->incident)), src->incident);
    snprintf(dst->incident, sizeof(dst->incident), "%s", sentinel_safe_id(id) ? id : "");
}

void sentinel_model_set_voice_status(sentinel_model_t *model, const sentinel_voice_status_t *status)
{
    if (model == NULL || status == NULL) {
        return;
    }
    /* The link's text is untrusted like a reply: bounded, printable ASCII, safe ids. */
    sentinel_voice_status_t *v = &model->voice;
    memset(v, 0, sizeof(*v));
    v->on = status->on;
    v->volume = status->volume;
    v->speaking = status->on && status->speaking;
    if (v->speaking) {
        clean_alert(&v->now, &status->now);
    }
    v->has_last = status->has_last;
    v->last_ok = status->last_ok;
    v->last_at_ms = status->last_at_ms;
    if (v->has_last) {
        clean_alert(&v->last, &status->last);
    }
    sentinel_clean_text(v->problem, sizeof(v->problem), status->problem,
                        strnlen(status->problem, sizeof(status->problem)), sizeof(v->problem) - 1);
}

void sentinel_model_dismiss(sentinel_model_t *model, const char *key)
{
    if (model != NULL && key != NULL) {
        snprintf(model->dismissed, sizeof(model->dismissed), "%s", key);
    }
}

void sentinel_model_notice(sentinel_model_t *model, const char *text, sentinel_level_t level, bool muted,
                           int64_t now_ms)
{
    if (model == NULL || text == NULL) {
        return;
    }
    sentinel_clean_text(model->notice, sizeof(model->notice), text, SIZE_MAX, sizeof(model->notice) - 1);
    model->notice_level = level;
    model->notice_muted = muted;
    model->notice_until_ms = now_ms + SENTINEL_NOTICE_MS;
}

void sentinel_model_ack_sent(sentinel_model_t *model, int64_t now_ms)
{
    if (model == NULL) {
        return;
    }
    model->action_busy = true;
    model->action_recheck = false;
    sentinel_model_notice(model, ACK_BUSY, SENTINEL_LEVEL_NONE, true, now_ms);
}

void sentinel_model_recheck_sent(sentinel_model_t *model, int64_t now_ms)
{
    if (model == NULL) {
        return;
    }
    model->action_busy = true;
    model->action_recheck = true;
    sentinel_model_notice(model, RECHECK_BUSY, SENTINEL_LEVEL_NONE, true, now_ms);
}

bool sentinel_model_action_busy(const sentinel_model_t *model)
{
    return model != NULL && model->action_busy;
}

/* finish_action: "Acknowledged", or why not (the takeover is gone by now). The answer is
 * the incident as it is now, kept like a fetched incident (main.lua req.store). */
static bool apply_ack(sentinel_model_t *model, const sentinel_reply_t *reply, int64_t now_ms)
{
    char problem[SENTINEL_PROBLEM_MAX];
    cJSON *root = sentinel_parse_doc(reply, problem);
    model->action_busy = false;
    if (root == NULL) {
        char text[2 * SENTINEL_PROBLEM_MAX];
        snprintf(text, sizeof(text), "Acknowledge failed: %s", problem);
        sentinel_model_notice(model, text, SENTINEL_LEVEL_CRIT, false, now_ms);
        return false;
    }
    cJSON_Delete(root);
    sentinel_model_notice(model, ACK_DONE, SENTINEL_LEVEL_OK, false, now_ms);
    if (reply->subject != NULL) {
        sentinel_reply_t as_incident = *reply;
        as_incident.doc = SENTINEL_DOC_INCIDENT;
        (void)sentinel_docs_apply(model, &as_incident, now_ms);
    }
    return true;
}

bool sentinel_model_apply(sentinel_model_t *model, const sentinel_reply_t *reply, int64_t now_ms)
{
    if (model == NULL || reply == NULL) {
        return false;
    }
    switch (reply->doc) {
    case SENTINEL_DOC_SUMMARY:
        return apply_summary(model, reply, now_ms);
    case SENTINEL_DOC_SYSTEMS:
        return apply_systems(model, reply, now_ms);
    case SENTINEL_DOC_VOICE:
        return apply_voice(model, reply, now_ms);
    case SENTINEL_DOC_ACK:
        return apply_ack(model, reply, now_ms);
    default:
        return sentinel_docs_apply(model, reply, now_ms);
    }
}

uint32_t sentinel_model_poll_ms(const sentinel_model_t *model)
{
    return model != NULL ? model->poll_ms : SENTINEL_DEFAULT_POLL_S * 1000U;
}

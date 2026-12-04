// SPDX-License-Identifier: Apache-2.0
/* What the screens behind Home show, derived from the model at a given time: a port of
 * the builds and binders of sentinel_lab.lua and sentinel_ops.lua and of main.lua's
 * heading(), strip() and footer(). Texts are fitted with the Lua widths (fit, wrapped);
 * levels are Sentinel's, grey unless the screen's document is live. */

#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "sentinel_model_priv.h"

#define CW 432       /* Content width (B.CW). */
#define IN 12        /* Padding inside a panel (B.IN). */
#define TEXT_W (CW - 2 * IN)
#define STRIP_PX (CW - 24)

static const char *const WORD[] = {
    [SENTINEL_STATE_UNKNOWN] = "NO DATA", [SENTINEL_STATE_HEALTHY] = "UP", [SENTINEL_STATE_DEGRADED] = "WARN",
    [SENTINEL_STATE_CRITICAL] = "DOWN",   [SENTINEL_STATE_OFFLINE] = "DOWN",
};

static const char *const STATE_NAME[] = {
    [SENTINEL_STATE_UNKNOWN] = "UNKNOWN",   [SENTINEL_STATE_HEALTHY] = "HEALTHY",
    [SENTINEL_STATE_DEGRADED] = "DEGRADED", [SENTINEL_STATE_CRITICAL] = "CRITICAL",
    [SENTINEL_STATE_OFFLINE] = "OFFLINE",
};

static const char *const VERDICT_WORD[] = {
    [SENTINEL_VERDICT_UNKNOWN] = "UNKNOWN", [SENTINEL_VERDICT_READY] = "READY",
    [SENTINEL_VERDICT_WARNINGS] = "READY, WITH WARNINGS", [SENTINEL_VERDICT_NOT_READY] = "NOT READY",
};

static void fit(char *dst, size_t size, const char *text, unsigned px, unsigned char_w)
{
    sentinel_fit(dst, size, text, px, char_w);
}

/* clean_text(value, limit) into dst. */
static void clean(char *dst, size_t size, const char *text, size_t limit)
{
    sentinel_clean_text(dst, size, text, SIZE_MAX, limit < size - 1 ? limit : size - 1);
}

static uint8_t wrap(const char *text, unsigned px, unsigned char_w, uint8_t max_lines, char lines[][SENTINEL_TEXT_MAX])
{
    return sentinel_wrap(text, sentinel_chars(px, char_w), max_lines, lines);
}

static sentinel_level_t live_level(sentinel_level_t level, bool live)
{
    return live ? level : SENTINEL_LEVEL_NONE;
}

static sentinel_level_t verdict_level(sentinel_verdict_t verdict, bool live)
{
    static const sentinel_level_t LEVELS[] = {
        [SENTINEL_VERDICT_UNKNOWN] = SENTINEL_LEVEL_NONE, [SENTINEL_VERDICT_READY] = SENTINEL_LEVEL_OK,
        [SENTINEL_VERDICT_WARNINGS] = SENTINEL_LEVEL_WARN, [SENTINEL_VERDICT_NOT_READY] = SENTINEL_LEVEL_CRIT,
    };
    return live_level(LEVELS[verdict], live);
}

static void age(char *dst, size_t size, int64_t ms)
{
    sentinel_age_text(dst, size, ms);
}

/* not_ready(): Loading... or the reason, when the screen has no document yet. */
static bool not_ready(const sentinel_doc_state_t *state, bool same, sentinel_message_t *out)
{
    if (same && state->has_doc) {
        return false;
    }
    out->visible = true;
    const bool error = same && state->has_error;
    out->tone = error ? SENTINEL_LEVEL_CRIT : SENTINEL_LEVEL_NONE;
    out->lines = wrap(error ? state->error : "Loading...", TEXT_W, SENTINEL_CHAR_W_MD, SENTINEL_MESSAGE_LINES,
                      out->line);
    return true;
}

static void message(sentinel_message_t *out, const char *text, sentinel_level_t tone)
{
    out->visible = true;
    out->tone = tone;
    out->lines = wrap(text, TEXT_W, SENTINEL_CHAR_W_MD, SENTINEL_MESSAGE_LINES, out->line);
}

static bool same_subject(const sentinel_doc_state_t *state, const char *subject)
{
    return strncmp(state->subject, subject, sizeof(state->subject)) == 0;
}

/* Chrome --------------------------------------------------------------------------- */

static const sentinel_doc_state_t *view_state(const sentinel_model_t *model, const sentinel_nav_t *nav)
{
    sentinel_want_t want;
    sentinel_nav_want(nav, &want);
    switch (want.doc) {
    case SENTINEL_DOC_SYSTEMS:
        return &model->systems_state;
    case SENTINEL_DOC_SYSTEM:
        return same_subject(&model->system_state, want.subject) ? &model->system_state : NULL;
    case SENTINEL_DOC_INCIDENTS:
        return &model->incidents_state;
    case SENTINEL_DOC_INCIDENT:
        return same_subject(&model->incident_state, want.subject) ? &model->incident_state : NULL;
    case SENTINEL_DOC_READINESS:
        return &model->readiness_state;
    default:
        return NULL;
    }
}

static void heading(const sentinel_model_t *model, const sentinel_nav_t *nav, sentinel_chrome_view_t *out)
{
    static const char *const TITLES[SENTINEL_VIEW_COUNT] = {
        [SENTINEL_VIEW_HOME] = "SENTINEL", [SENTINEL_VIEW_SYSTEMS] = "SYSTEMS", [SENTINEL_VIEW_SYSTEM] = "SYSTEM",
        [SENTINEL_VIEW_INCIDENTS] = "ALERTS", [SENTINEL_VIEW_INCIDENT] = "INCIDENT",
        [SENTINEL_VIEW_READINESS] = "READY TO TEST", [SENTINEL_VIEW_PROFILE] = "PROFILE",
        [SENTINEL_VIEW_SETTINGS] = "MORE",
    };
    static const char *const SUB[SENTINEL_VIEW_COUNT] = {
        [SENTINEL_VIEW_HOME] = "LAB OPS", [SENTINEL_VIEW_SYSTEMS] = "WORST FIRST",
        [SENTINEL_VIEW_INCIDENTS] = "OPEN FIRST", [SENTINEL_VIEW_READINESS] = "WORST FIRST",
        [SENTINEL_VIEW_SETTINGS] = "VOICE - CONNECTION",
    };
    const sentinel_view_t view = (unsigned)nav->view < SENTINEL_VIEW_COUNT ? nav->view : SENTINEL_VIEW_HOME;
    snprintf(out->title, sizeof(out->title), "%s", TITLES[view]);
    snprintf(out->sub, sizeof(out->sub), "%s", SUB[view] != NULL ? SUB[view] : "");
    const sentinel_doc_state_t *state = view_state(model, nav);
    char text[SENTINEL_TEXT_MAX];
    if (view == SENTINEL_VIEW_SYSTEM && state != NULL && state->has_doc) {
        snprintf(text, sizeof(text), "%s", model->system.name);
        sentinel_upper(text);
        fit(out->title, sizeof(out->title), text, 270, SENTINEL_CHAR_W_H);
        snprintf(text, sizeof(text), "%s", model->system.sub);
        sentinel_upper(text);
        fit(out->sub, sizeof(out->sub), text, 270, SENTINEL_CHAR_W_LBL);
    } else if (view == SENTINEL_VIEW_INCIDENT && state != NULL && state->has_doc) {
        snprintf(text, sizeof(text), "%s", model->incident.title);
        sentinel_upper(text);
        fit(out->sub, sizeof(out->sub), text, 270, SENTINEL_CHAR_W_LBL);
    } else if (view == SENTINEL_VIEW_PROFILE) {
        snprintf(text, sizeof(text), "%.*s", (int)sizeof(text) - 1, nav->id);
        sentinel_upper(text);
        fit(out->sub, sizeof(out->sub), text, 270, SENTINEL_CHAR_W_LBL);
    }
}

static bool has_lab(const sentinel_model_t *model)
{
    return model->has_summary && (model->summary.hosts.present || model->summary.services.present);
}

static sentinel_level_t counts_level(const sentinel_counts_t *counts)
{
    if (!counts->present || counts->total == 0) {
        return SENTINEL_LEVEL_NONE;
    }
    if (counts->critical + counts->offline > 0) {
        return SENTINEL_LEVEL_CRIT;
    }
    if (counts->degraded > 0) {
        return SENTINEL_LEVEL_WARN;
    }
    return counts->unknown > 0 ? SENTINEL_LEVEL_NONE : SENTINEL_LEVEL_OK;
}

/* lab_counts(): "HOSTS 6/7 OK   SERVICES 11/11 OK" in the worst level's text colour. */
static void lab_counts(const sentinel_model_t *model, char *text, size_t size, sentinel_tone_t *tone)
{
    *tone = SENTINEL_TONE_MUTED;
    if (!has_lab(model)) {
        snprintf(text, size, "Lab monitoring: not set up yet");
        return;
    }
    static const int RANK[] = {[SENTINEL_LEVEL_OK] = 1, [SENTINEL_LEVEL_NONE] = 2, [SENTINEL_LEVEL_WARN] = 3,
                               [SENTINEL_LEVEL_CRIT] = 4
                              };
    const sentinel_counts_t *groups[] = {&model->summary.hosts, &model->summary.services};
    static const char *const NAMES[] = {"HOSTS", "SERVICES"};
    sentinel_level_t worst = SENTINEL_LEVEL_OK;
    size_t used = 0;
    text[0] = '\0';
    for (size_t i = 0; i < 2; ++i) {
        const sentinel_counts_t *c = groups[i];
        if (!c->present || c->total == 0) {
            continue;
        }
        used += (size_t)snprintf(text + used, used < size ? size - used : 0, "%s%s %u/%u OK", used > 0 ? "   " : "",
                                 NAMES[i], (unsigned)c->healthy, (unsigned)c->total);
        used = used < size ? used : size - 1;
        const sentinel_level_t level = counts_level(c);
        worst = RANK[level] > RANK[worst] ? level : worst;
    }
    if (used == 0) {
        snprintf(text, size, "Lab monitoring: nothing added yet");
        return;
    }
    *tone = worst == SENTINEL_LEVEL_CRIT ? SENTINEL_TONE_CRIT_TEXT
            : worst == SENTINEL_LEVEL_WARN ? SENTINEL_TONE_WARN_TEXT : SENTINEL_TONE_MUTED;
}

/* strip(): critical first, then staleness, then the lab in one line. */
static void strip(const sentinel_model_t *model, int64_t now_ms, sentinel_chrome_view_t *out)
{
    char text[2 * SENTINEL_TEXT_MAX];
    out->strip_box = SENTINEL_STRIP_PLAIN;
    out->strip_tone = SENTINEL_TONE_MUTED;
    const sentinel_incidents_t *inc = has_lab(model) && model->summary.incidents.present ? &model->summary.incidents
                                      : NULL;
    out->strip_target = inc != NULL && inc->active > 0 ? SENTINEL_VIEW_INCIDENTS : SENTINEL_VIEW_HOME;
    const char *setup_chip = NULL;
    sentinel_level_t setup_level = SENTINEL_LEVEL_NONE;
    const sentinel_conn_t conn = sentinel_model_conn(model, now_ms);
    if (sentinel_setup_chip(model, &setup_chip, &setup_level)) {
        snprintf(text, sizeof(text), "%s", setup_chip);
        out->strip_box = setup_level == SENTINEL_LEVEL_CRIT ? SENTINEL_STRIP_CRIT
                         : setup_level == SENTINEL_LEVEL_WARN ? SENTINEL_STRIP_WARN : SENTINEL_STRIP_PLAIN;
        out->strip_tone = setup_level == SENTINEL_LEVEL_CRIT ? SENTINEL_TONE_CRIT_TEXT
                          : setup_level == SENTINEL_LEVEL_WARN ? SENTINEL_TONE_WARN_TEXT : SENTINEL_TONE_MUTED;
    } else if (conn == SENTINEL_CONN_WAITING) {
        snprintf(text, sizeof(text), "Connecting to Sentinel...");
    } else if (conn == SENTINEL_CONN_NO_DATA) {
        snprintf(text, sizeof(text), "NO DATA - Sentinel has not answered");
        out->strip_box = SENTINEL_STRIP_CRIT;
        out->strip_tone = SENTINEL_TONE_CRIT_TEXT;
    } else {
        char stale[48] = "";
        if (conn == SENTINEL_CONN_STALE) {
            char ago[16];
            age(ago, sizeof(ago), now_ms - model->last_ok_ms);
            snprintf(stale, sizeof(stale), "STALE - last update %s ago", ago);
        }
        if (inc != NULL && inc->critical_unacked > 0) {
            snprintf(text, sizeof(text), "! %u CRITICAL, not acknowledged - tap%s", (unsigned)inc->critical_unacked,
                     stale[0] != '\0' ? " (stale)" : "");
            if (stale[0] == '\0') {
                out->strip_box = SENTINEL_STRIP_ALERT;
                out->strip_tone = SENTINEL_TONE_ALERT_TEXT;
            }
        } else if (stale[0] != '\0') {
            snprintf(text, sizeof(text), "%s", stale);
            out->strip_box = SENTINEL_STRIP_WARN;
            out->strip_tone = SENTINEL_TONE_WARN_TEXT;
        } else if (inc != NULL && inc->active > 0) {
            snprintf(text, sizeof(text), "%u open incident%s - tap to see", (unsigned)inc->active,
                     inc->active == 1 ? "" : "s");
            out->strip_box = SENTINEL_STRIP_WARN;
            out->strip_tone = SENTINEL_TONE_WARN_TEXT;
        } else {
            lab_counts(model, text, sizeof(text), &out->strip_tone);
        }
    }
    sentinel_clean_text(out->strip, sizeof(out->strip), text, SIZE_MAX, sizeof(out->strip) - 1);
    sentinel_one_line(out->strip, sentinel_chars(STRIP_PX, SENTINEL_CHAR_W_LBL));
}

void sentinel_model_chrome(const sentinel_model_t *model, const sentinel_nav_t *nav, int64_t now_ms,
                           sentinel_chrome_view_t *out)
{
    if (model == NULL || nav == NULL || out == NULL) {
        return;
    }
    memset(out, 0, sizeof(*out));
    out->tab = sentinel_nav_tab(nav);
    heading(model, nav, out);
    out->strip_visible = nav->view != SENTINEL_VIEW_HOME;
    if (out->strip_visible) {
        strip(model, now_ms, out);
    }
    sentinel_model_footer(model, view_state(model, nav), now_ms, out->footer, sizeof(out->footer),
                          &out->footer_level, &out->footer_muted);
}

/* Systems ------------------------------------------------------------------------- */

static void system_row(const sentinel_system_item_t *it, bool live, sentinel_system_row_t *row)
{
    row->level = sentinel_state_level(it->state, live);
    row->kind = it->is_host ? SENTINEL_TARGET_HOST : SENTINEL_TARGET_SERVICE;
    snprintf(row->id, sizeof(row->id), "%s", it->id);
    fit(row->name, sizeof(row->name), it->name, 260, SENTINEL_CHAR_W_MD);
    fit(row->sub, sizeof(row->sub), it->line, CW - 140, SENTINEL_CHAR_W_SM);
    if (it->is_host) {
        clean(row->right, sizeof(row->right), it->seen, 12);
    } else if (it->has_lat) {
        snprintf(row->right, sizeof(row->right), "%s  %ld ms", WORD[it->state], it->lat);
    } else {
        snprintf(row->right, sizeof(row->right), "%s", WORD[it->state]);
    }
}

void sentinel_model_systems(const sentinel_model_t *model, int64_t now_ms, sentinel_systems_view_t *out)
{
    if (model == NULL || out == NULL) {
        return;
    }
    memset(out, 0, sizeof(*out));
    if (not_ready(&model->systems_state, true, &out->message)) {
        return;
    }
    const sentinel_system_list_t *list = &model->system_list;
    if (list->count == 0) {
        message(&out->message, "No hosts or services monitored yet.", SENTINEL_LEVEL_NONE);
        return;
    }
    const bool live = sentinel_doc_live(model, &model->systems_state, now_ms);
    unsigned hosts = 0, services = 0, hosts_ok = 0, services_ok = 0;
    for (uint8_t i = 0; i < list->count; ++i) {
        const sentinel_system_item_t *it = &list->item[i];
        if (it->is_host) {
            hosts_ok += it->state == SENTINEL_STATE_HEALTHY;
            if (hosts++ < SENTINEL_SYSTEMS_ROWS) {
                system_row(it, live, &out->host[out->hosts++]);
            }
        } else {
            services_ok += it->state == SENTINEL_STATE_HEALTHY;
            if (services++ < SENTINEL_SYSTEMS_ROWS) {
                system_row(it, live, &out->service[out->services++]);
            }
        }
    }
    snprintf(out->host_title, sizeof(out->host_title), "HOSTS   %u/%u HEALTHY", hosts_ok, hosts);
    snprintf(out->service_title, sizeof(out->service_title), "SERVICES   %u/%u UP", services_ok, services);
}

/* A host or a service --------------------------------------------------------------- */

/* The chip under the title (set_chip): state and for how long. */
static void state_row(const sentinel_model_t *model, const sentinel_system_doc_t *d, bool live, int64_t at_ms,
                      int64_t now_ms, sentinel_system_view_t *out)
{
    char since[40] = "";
    if (d->has_since) {
        snprintf(since, sizeof(since), "  %s", d->since);
        sentinel_upper(since);
    }
    char text[2 * SENTINEL_TEXT_MAX];
    snprintf(text, sizeof(text), "%s%s", d->is_host ? STATE_NAME[d->state] : WORD[d->state], since);
    clean(out->state.text, sizeof(out->state.text), text, SENTINEL_TEXT_MAX - 1);
    out->state.level = sentinel_state_level(d->state, live);
    if (live) {
        char value[16];
        const char *seen = d->has_seen ? d->seen : "?";
        if (d->is_host) {
            seen = "?";
            for (uint8_t i = 0; i < d->facts; ++i) {
                if (strcmp(d->fact[i].k, "Last report") == 0) {
                    seen = d->fact[i].v;
                }
            }
        }
        clean(value, sizeof(value), seen, 12);
        snprintf(out->when, sizeof(out->when), "%s %s", d->is_host ? "reported" : "checked", value);
    } else {
        char ago[16];
        age(ago, sizeof(ago), now_ms - at_ms);
        snprintf(out->when, sizeof(out->when), "not live: as of %s ago", ago);
        out->when_warn = true;
    }
    (void)model;
}

/* Four arc gauges: the value inside, the detail below, the limit as a tick. */
static void gauges(const sentinel_system_doc_t *d, bool live, sentinel_system_view_t *out)
{
    for (uint8_t i = 0; i < SENTINEL_GAUGES; ++i) {
        sentinel_gauge_t *g = &out->gauge[i];
        const sentinel_tile_t *t = i < d->tiles ? &d->tile[i] : NULL;
        g->level = t != NULL ? live_level(t->l, live) : SENTINEL_LEVEL_NONE;
        if (t != NULL && t->has_value) {
            const double v = t->value < 0 ? 0 : t->value > 100 ? 100 : t->value;
            g->has_value = true;
            g->value = (uint8_t)floor(v);
        }
        clean(g->text, sizeof(g->text), t != NULL ? t->t : "-", 7);
        clean(g->label, sizeof(g->label), t != NULL ? t->k : "", 6);
        fit(g->sub, sizeof(g->sub), t != NULL ? t->s : "", 104, SENTINEL_CHAR_W_SM);
        const char *at = t != NULL ? strstr(t->s, "warns at ") : NULL;
        if (at != NULL && at[9] >= '0' && at[9] <= '9') {
            const long limit = strtol(at + 9, NULL, 10);
            g->has_limit = true;
            g->limit = (uint8_t)(limit < 0 ? 0 : limit > 100 ? 100 : limit);
        }
    }
}

/* Why a system is not healthy: a percentage gets a bar and the line it must drop below. */
static void reasons(const sentinel_system_doc_t *d, sentinel_system_view_t *out)
{
    out->reasons = d->reasons;
    for (uint8_t i = 0; i < d->reasons; ++i) {
        sentinel_reason_t *r = &out->reason[i];
        r->level = d->reason[i].l == SENTINEL_LEVEL_CRIT ? SENTINEL_LEVEL_CRIT : SENTINEL_LEVEL_WARN;
        char value[16], clear[16], name[32];
        double v = 0, c = -1;
        r->metric = sentinel_parse_metric(d->reason[i].t, value, sizeof(value), &v, clear, sizeof(clear), &c, name,
                                          sizeof(name));
        if (!r->metric) {
            fit(r->text, sizeof(r->text), d->reason[i].t, TEXT_W, SENTINEL_CHAR_W_MD);
            continue;
        }
        sentinel_upper(name);
        fit(r->name, sizeof(r->name), name[0] != '\0' ? name : "VALUE", 120, SENTINEL_CHAR_W_LBL);
        char shown[12];
        clean(shown, sizeof(shown), value, 8);
        snprintf(r->value, sizeof(r->value), "%s%%", shown);
        r->value_pct = (uint8_t)floor(v < 0 ? 0 : v > 100 ? 100 : v);
        if (c >= 0) {
            r->has_clear = true;
            r->clear_pct = (uint8_t)floor(c > 100 ? 100 : c);
            snprintf(r->clears, sizeof(r->clears), "clears below %ld%%", (long)floor(c));
        }
    }
}

/* series_stats(): minimum, rounded average and maximum. */
static void series_stats(const int32_t *values, uint8_t n, long *lo, long *avg, long *hi)
{
    double sum = 0;
    *lo = *hi = n > 0 ? values[0] : 0;
    for (uint8_t i = 0; i < n; ++i) {
        *lo = values[i] < *lo ? values[i] : *lo;
        *hi = values[i] > *hi ? values[i] : *hi;
        sum += values[i];
    }
    *avg = (long)floor(sum / (n > 0 ? n : 1) + 0.5);
}

/* set_spark(): values clamped to 0..top, drawn across the chart; resampled to its points. */
static void spark(const int32_t *values, uint8_t n, long top, uint8_t *points)
{
    for (size_t i = 0; i < SENTINEL_SERIES_POINTS; ++i) {
        const double at = n > 1 ? (double)i * (n - 1) / (SENTINEL_SERIES_POINTS - 1) : 0;
        const size_t k = (size_t)floor(at);
        const double f = at - (double)k;
        const double a = values[k];
        const double b = k + 1 < n ? values[k + 1] : a;
        double v = a + (b - a) * f;
        v = v < 0 ? 0 : v > top ? top : v;
        points[i] = (uint8_t)floor(v * 100.0 / (double)top + 0.5);
    }
}

static void history(const sentinel_system_doc_t *d, sentinel_system_view_t *out)
{
    sentinel_history_t *h = &out->history;
    static const struct {
        uint8_t series;
        const char *label, *unit;
    } HOST[] = {{SENTINEL_SERIES_CPU, "CPU", "%"}, {SENTINEL_SERIES_MEM, "RAM", "%"}},
    SERVICE[] = {{SENTINEL_SERIES_LAT, "Latency", " ms"}};
    h->host = d->is_host;
    h->visible = d->is_host ? d->series_n[SENTINEL_SERIES_CPU] > 0 || d->series_n[SENTINEL_SERIES_MEM] > 0
                 : d->series_n[SENTINEL_SERIES_LAT] > 0;
    const size_t keys = d->is_host ? 2 : 1;
    for (size_t i = 0; h->visible && i < keys; ++i) {
        const uint8_t s = d->is_host ? HOST[i].series : SERVICE[i].series;
        const uint8_t n = d->series_n[s];
        if (n < 2) {
            continue;
        }
        long lo, avg, hi;
        series_stats(d->series[s], n, &lo, &avg, &hi);
        char legend[96];
        const char *label = d->is_host ? HOST[i].label : SERVICE[i].label;
        const char *unit = d->is_host ? HOST[i].unit : SERVICE[i].unit;
        snprintf(legend, sizeof(legend), "%s avg %ld%s  %ld - %ld%s", label, avg, unit, lo, hi, unit);
        fit(h->legend[i], sizeof(h->legend[i]), legend, TEXT_W / (unsigned)keys - 8, SENTINEL_CHAR_W_SM);
        const long top = d->is_host ? 100 : (long)fmax(10, floor((double)hi * 1.2 + 1));
        spark(d->series[s], n, top, h->point[i]);
        h->has[i] = true;
    }
}

static void service(const sentinel_system_doc_t *d, bool live, sentinel_system_view_t *out)
{
    snprintf(out->word.text, sizeof(out->word.text), "%s", WORD[d->state]);
    out->word.level = sentinel_state_level(d->state, live);
    char seen[16];
    clean(seen, sizeof(seen), d->has_seen ? d->seen : "?", 12);
    snprintf(out->checked, sizeof(out->checked), "checked %s", seen);
    if (d->has_lat) {
        snprintf(out->latency, sizeof(out->latency), "%ld ms", d->lat);
    } else {
        snprintf(out->latency, sizeof(out->latency), "-");
    }
    if (d->has_avg) {
        snprintf(out->stats, sizeof(out->stats), "avg %ld ms, max %ld ms", d->avg, d->has_max ? d->max : 0L);
    }
    if (d->has_pct) {
        snprintf(out->share, sizeof(out->share), "%ld%% of the last %ld runs", d->pct, d->runs);
    } else {
        snprintf(out->share, sizeof(out->share), "no runs yet");
    }
    const size_t len = strlen(d->strip);
    const size_t offset = SENTINEL_STRIP_CELLS - len;
    for (size_t i = 0; i < SENTINEL_STRIP_CELLS; ++i) {
        const char ch = i >= offset ? d->strip[i - offset] : '\0';
        sentinel_level_t lv = ch == 'P' ? SENTINEL_LEVEL_OK : ch == 'W' ? SENTINEL_LEVEL_WARN
                              : ch == 'F' ? SENTINEL_LEVEL_CRIT : (sentinel_level_t) - 1;
        if ((int)lv < 0) {
            out->cell[i] = SENTINEL_CELL_TRACK;
            continue;
        }
        lv = live_level(lv, live);
        out->cell[i] = lv == SENTINEL_LEVEL_OK ? SENTINEL_CELL_OK : lv == SENTINEL_LEVEL_WARN ? SENTINEL_CELL_WARN
                       : lv == SENTINEL_LEVEL_CRIT ? SENTINEL_CELL_CRIT : SENTINEL_CELL_NONE;
    }
    char observed[2 * 160];
    snprintf(observed, sizeof(observed), "%s%s%s", d->obs, d->exp[0] != '\0' ? "\nexpected: " : "", d->exp);
    out->observed = wrap(observed, TEXT_W, SENTINEL_CHAR_W_MD, SENTINEL_OBSERVED_LINES, out->obs);
    out->jenkins = d->jenkins ? d->lines : 0;
    for (uint8_t i = 0; i < out->jenkins; ++i) {
        fit(out->jenkins_line[i], sizeof(out->jenkins_line[i]), d->line[i], TEXT_W, SENTINEL_CHAR_W_MD);
    }
}

void sentinel_model_system(const sentinel_model_t *model, const sentinel_nav_t *nav, int64_t now_ms,
                           sentinel_system_view_t *out)
{
    if (model == NULL || nav == NULL || out == NULL) {
        return;
    }
    memset(out, 0, sizeof(*out));
    sentinel_want_t want;
    sentinel_nav_want(nav, &want);
    const sentinel_doc_state_t *state = &model->system_state;
    if (not_ready(state, same_subject(state, want.subject), &out->message)) {
        return;
    }
    const sentinel_system_doc_t *d = &model->system;
    const bool live = sentinel_doc_live(model, state, now_ms);
    out->doc = true;
    out->live = live;
    out->host = d->is_host;
    state_row(model, d, live, state->at_ms, now_ms, out);
    reasons(d, out);
    history(d, out);
    out->facts = d->facts;
    for (uint8_t i = 0; i < d->facts; ++i) {
        fit(out->fact[i].name, sizeof(out->fact[i].name), d->fact[i].k, 150, SENTINEL_CHAR_W_MD);
        fit(out->fact[i].value, sizeof(out->fact[i].value), d->fact[i].v, TEXT_W - 170, SENTINEL_CHAR_W_MD);
    }
    if (d->is_host) {
        gauges(d, live, out);
        out->rows = d->rows;
        for (uint8_t i = 0; i < d->rows; ++i) {
            out->row[i].level = live_level(d->row[i].l, live);
            fit(out->row[i].name, sizeof(out->row[i].name), d->row[i].t, 160, SENTINEL_CHAR_W_MD);
            fit(out->row[i].value, sizeof(out->row[i].value), d->row[i].v, TEXT_W - 190, SENTINEL_CHAR_W_MD);
        }
    } else {
        service(d, live, out);
    }
}

/* Alerts --------------------------------------------------------------------------- */

void sentinel_model_incidents(const sentinel_model_t *model, int64_t now_ms, sentinel_incidents_view_t *out)
{
    if (model == NULL || out == NULL) {
        return;
    }
    memset(out, 0, sizeof(*out));
    if (not_ready(&model->incidents_state, true, &out->message)) {
        return;
    }
    const sentinel_incident_list_t *list = &model->incidents;
    if (list->count == 0) {
        message(&out->message, "No incidents. A problem that lasts opens one here, and Sentinel alerts by Telegram.",
                SENTINEL_LEVEL_NONE);
        return;
    }
    const bool live = sentinel_doc_live(model, &model->incidents_state, now_ms);
    for (uint8_t i = 0; i < list->count; ++i) {
        const sentinel_incident_item_t *it = &list->item[i];
        if (it->active && out->open < SENTINEL_OPEN_CARDS) {
            sentinel_open_card_t *c = &out->card[out->open++];
            snprintf(c->id, sizeof(c->id), "%s", it->id);
            c->level = live_level(it->critical ? SENTINEL_LEVEL_CRIT : SENTINEL_LEVEL_WARN, live);
            c->ack = it->ack;
            fit(c->title, sizeof(c->title), it->title, CW - 90, SENTINEL_CHAR_W_NM);
            fit(c->summary, sizeof(c->summary), it->summary, CW - 80, SENTINEL_CHAR_W_SM);
            char when[32], status[2 * SENTINEL_TEXT_MAX];
            clean(when, sizeof(when), it->when, 30);
            snprintf(status, sizeof(status), "%s - %s - %s", it->critical ? "CRITICAL" : "WARNING", when,
                     it->ack ? "acknowledged" : "not acknowledged");
            fit(c->status, sizeof(c->status), status, CW - 80, SENTINEL_CHAR_W_SM);
        } else if (!it->active && out->resolved < SENTINEL_RESOLVED_ROWS) {
            sentinel_resolved_row_t *r = &out->row[out->resolved++];
            snprintf(r->id, sizeof(r->id), "%s", it->id);
            r->critical = it->critical;
            fit(r->title, sizeof(r->title), it->title, CW - 150, SENTINEL_CHAR_W_MD);
            char when[48];
            clean(when, sizeof(when), it->when, 40);
            fit(r->when, sizeof(r->when), when, CW - 150, SENTINEL_CHAR_W_SM);
        }
    }
    snprintf(out->open_title, sizeof(out->open_title), "OPEN   %u", (unsigned)out->open);
}

/* An incident ------------------------------------------------------------------------ */

static bool starts(const char *text, const char *prefix)
{
    return strncmp(text, prefix, strlen(prefix)) == 0;
}

static bool contains(const char *text, const char *part)
{
    return strstr(text, part) != NULL;
}

/* incident_parts(): the timeline, the suggested check and the other evidence lines. */
static void incident_parts(const sentinel_incident_doc_t *d, sentinel_incident_view_t *out, bool *has_fix,
                           char *fix, size_t fix_size, char *evidence, size_t evidence_size)
{
    bool timeline = false;
    size_t used = 0;
    evidence[0] = '\0';
    *has_fix = false;
    for (uint8_t i = 0; i < d->lines; ++i) {
        const char *l = d->line[i];
        if (strcmp(l, "Timeline:") == 0) {
            timeline = true;
        } else if (timeline) {
            /* "^%s*(.-) ago: (.+)$" */
            const char *p = l;
            while (*p == ' ' || *p == '\t') {
                ++p;
            }
            const char *ago = strstr(p, " ago: ");
            if (ago == NULL || ago[6] == '\0' || out->timeline >= SENTINEL_TIMELINE) {
                continue;
            }
            char what[SENTINEL_TEXT_MAX * 2];
            snprintf(what, sizeof(what), "%s", ago + 6);
            if (what[0] >= 'a' && what[0] <= 'z') {
                what[0] = (char)(what[0] - 'a' + 'A');
            }
            char when[48];
            snprintf(when, sizeof(when), "%.*s", (int)(ago - p), p);
            fit(out->event[out->timeline].what, sizeof(out->event[0].what), what, 240, SENTINEL_CHAR_W_MD);
            fit(out->event[out->timeline].when, sizeof(out->event[0].when), when, 120, SENTINEL_CHAR_W_MD);
            char lower[SENTINEL_TEXT_MAX * 2];
            snprintf(lower, sizeof(lower), "%s", ago + 6);
            for (char *c = lower; *c != '\0'; ++c) {
                *c = (char)(*c >= 'A' && *c <= 'Z' ? *c - 'A' + 'a' : *c);
            }
            out->event[out->timeline].dot = contains(lower, "ack") ? SENTINEL_DOT_ACCENT
                                            : contains(lower, "escalat") || contains(lower, "open") ? SENTINEL_DOT_CRIT
                                            : contains(lower, "resolv") ? SENTINEL_DOT_ICE : SENTINEL_DOT_FAINT;
            out->timeline++;
        } else if (starts(l, "Fix: ")) {
            const char *try_at = strstr(l, "try: ");
            snprintf(fix, fix_size, "%s", try_at != NULL ? try_at + 5 : l + 5);
            *has_fix = true;
        } else if (!(starts(l, "Severity: ") || starts(l, "Status: ") || starts(l, "Began: ") || starts(l, "Now: ") ||
                     starts(l, "Acknowledged "))) {
            used += (size_t)snprintf(evidence + used, used < evidence_size ? evidence_size - used : 0, "%s%s",
                                     used > 0 ? "\n" : "", l);
            used = used < evidence_size ? used : evidence_size - 1;
        }
    }
}

void sentinel_model_incident(const sentinel_model_t *model, const sentinel_nav_t *nav, int64_t now_ms,
                             sentinel_incident_view_t *out)
{
    if (model == NULL || nav == NULL || out == NULL) {
        return;
    }
    memset(out, 0, sizeof(*out));
    const sentinel_doc_state_t *state = &model->incident_state;
    if (not_ready(state, same_subject(state, nav->id), &out->message)) {
        return;
    }
    const sentinel_incident_doc_t *d = &model->incident;
    const bool live = sentinel_doc_live(model, state, now_ms);
    out->doc = true;
    snprintf(out->id, sizeof(out->id), "%s", nav->id);
    const char *severity = d->critical ? "CRITICAL" : "WARNING";
    out->level = d->active ? live_level(d->critical ? SENTINEL_LEVEL_CRIT : SENTINEL_LEVEL_WARN, live)
                 : SENTINEL_LEVEL_NONE;

    char value[16], clear[16], name[32];
    double v = 0, c = -1;
    out->metric = sentinel_parse_metric(d->summary, value, sizeof(value), &v, clear, sizeof(clear), &c, name,
                                        sizeof(name));
    if (out->metric) {
        out->value_pct = (uint8_t)floor(v > 100 ? 100 : v < 0 ? 0 : v);
        char shown[12];
        clean(shown, sizeof(shown), value, 6);
        snprintf(out->value, sizeof(out->value), "%s%%", shown);
        sentinel_upper(name);
        fit(out->name, sizeof(out->name), name[0] != '\0' ? name : "VALUE", 100, SENTINEL_CHAR_W_LBL);
        if (c >= 0) {
            out->has_clear = true;
            out->clear_pct = (uint8_t)floor(c > 100 ? 100 : c);
            snprintf(out->clears, sizeof(out->clears), "CLEARS < %ld", (long)floor(c));
        }
    }
    char when[24], text[2 * SENTINEL_TEXT_MAX];
    clean(when, sizeof(when), d->when, 20);
    sentinel_upper(when);
    snprintf(text, sizeof(text), "%s  %s", d->active ? severity : "RESOLVED", when);
    clean(out->chip.text, sizeof(out->chip.text), text, SENTINEL_TEXT_MAX - 1);
    out->chip.level = out->level;
    out->title_lines = wrap(d->title, CW - 160, SENTINEL_CHAR_W_NM, 2, out->title);
    out->title_level = d->active;
    fit(out->sub, sizeof(out->sub), d->summary, CW - 160, SENTINEL_CHAR_W_SM);
    if (d->has_ack_by) {
        char by[32];
        clean(by, sizeof(by), d->ack_by, 30);
        snprintf(text, sizeof(text), "acknowledged by %s", by);
    } else {
        snprintf(text, sizeof(text), "%s", d->active ? "not acknowledged" : "");
    }
    fit(out->ack, sizeof(out->ack), text, CW - 160, SENTINEL_CHAR_W_SM);
    out->ack_warn = d->active && !d->has_ack_by;

    const size_t evidence_size = SENTINEL_INCIDENT_LINES * sizeof(d->line[0]);
    char *evidence = malloc(evidence_size); /* Off the UI loop's stack. */
    char fix[200];
    bool has_fix = false;
    if (evidence == NULL) {
        return;
    }
    incident_parts(d, out, &has_fix, fix, sizeof(fix), evidence, evidence_size);
    if (has_fix) {
        char check[sizeof(fix) + 2];
        snprintf(check, sizeof(check), "$ %s", fix);
        out->fix_lines = wrap(check, TEXT_W, SENTINEL_CHAR_W_MD, SENTINEL_FIX_LINES, out->fix);
    }
    if (d->has_ai) {
        out->ai = true;
        char head[2 * SENTINEL_TEXT_MAX], ai_when[24];
        clean(ai_when, sizeof(ai_when), d->ai_when, 20);
        snprintf(head, sizeof(head), "AI, ADVISORY%s - %s", d->ai_older ? " - written before the latest change" : "",
                 ai_when);
        fit(out->ai_head, sizeof(out->ai_head), head, TEXT_W, SENTINEL_CHAR_W_LBL);
        out->ai_lines = wrap(d->ai_t, TEXT_W, SENTINEL_CHAR_W_MD, SENTINEL_AI_LINES, out->ai_line);
    }
    if (d->can_ack && live) {
        out->action = SENTINEL_INCIDENT_HOLD;
    } else if (d->can_ack) {
        out->action = SENTINEL_INCIDENT_NEED_LIVE;
    } else if (d->has_ack_by) {
        out->action = SENTINEL_INCIDENT_ACKED;
        char by[48];
        clean(by, sizeof(by), d->ack_by, 40);
        snprintf(text, sizeof(text), "by %s - reminders stopped", by);
        fit(out->acked_by, sizeof(out->acked_by), text, CW - 70, SENTINEL_CHAR_W_SM);
    }
    if (evidence[0] != '\0') {
        out->evidence_lines = wrap(evidence, TEXT_W, SENTINEL_CHAR_W_MD, SENTINEL_EVIDENCE_LINES, out->evidence);
    }
    free(evidence);
}

/* Ready and a profile --------------------------------------------------------------- */

/* result_levels(): a level per requirement, from its lines or from its counts. */
static uint8_t result_levels(const sentinel_profile_doc_t *p, bool live, uint8_t *levels)
{
    uint8_t n = 0;
    if (p->lines > 0) {
        for (uint8_t i = 0; i < p->lines && n < SENTINEL_SEGMENTS; ++i) {
            levels[n++] = live_level(p->line[i].level, live);
        }
        return n;
    }
    const struct {
        long count;
        sentinel_level_t level;
    } KINDS[] = {{p->fail, SENTINEL_LEVEL_CRIT}, {p->warn, SENTINEL_LEVEL_WARN},
        {p->unknown, SENTINEL_LEVEL_NONE}, {p->pass, SENTINEL_LEVEL_OK}
    };
    for (size_t k = 0; p->has_counts && k < sizeof(KINDS) / sizeof(KINDS[0]); ++k) {
        for (long i = 0; i < KINDS[k].count && i < SENTINEL_SEGMENTS && n < SENTINEL_SEGMENTS; ++i) {
            levels[n++] = live ? KINDS[k].level : SENTINEL_LEVEL_NONE;
        }
    }
    return n;
}

static void counts_text(const sentinel_profile_doc_t *p, char *text, size_t size)
{
    const struct {
        long n;
        const char *key;
    } PARTS[] = {{p->pass, "pass"}, {p->warn, "warn"}, {p->fail, "fail"}, {p->unknown, "unknown"}};
    size_t used = 0;
    text[0] = '\0';
    for (size_t i = 0; p->has_counts && i < sizeof(PARTS) / sizeof(PARTS[0]); ++i) {
        if (PARTS[i].n > 0) {
            used += (size_t)snprintf(text + used, used < size ? size - used : 0, "%s%ld %s", used > 0 ? " - " : "",
                                     PARTS[i].n, PARTS[i].key);
            used = used < size ? used : size - 1;
        }
    }
}

void sentinel_model_readiness(const sentinel_model_t *model, int64_t now_ms, sentinel_readiness_view_t *out)
{
    if (model == NULL || out == NULL) {
        return;
    }
    memset(out, 0, sizeof(*out));
    if (not_ready(&model->readiness_state, true, &out->message)) {
        return;
    }
    const sentinel_profile_list_t *list = &model->readiness;
    if (list->count == 0) {
        message(&out->message, "No readiness profiles yet: add one on the Sentinel dashboard.", SENTINEL_LEVEL_NONE);
        return;
    }
    const bool live = sentinel_doc_live(model, &model->readiness_state, now_ms);
    unsigned ready = 0, warn = 0;
    for (uint8_t i = 0; i < list->count; ++i) {
        const sentinel_profile_doc_t *p = &list->item[i];
        if (p->verdict == SENTINEL_VERDICT_READY) {
            ready++;
        } else if (p->has_verdict) {
            warn++;
        }
        sentinel_profile_row_t *row = &out->row[out->rows++];
        snprintf(row->name, sizeof(row->name), "%s", p->name);
        row->level = verdict_level(p->verdict, live);
        snprintf(row->verdict, sizeof(row->verdict), "%s", VERDICT_WORD[p->verdict]);
        fit(row->title, sizeof(row->title), p->title, CW - 80, SENTINEL_CHAR_W_MD);
        row->segments = result_levels(p, live, row->seg);
        snprintf(row->count, sizeof(row->count), "%u", (unsigned)row->segments);
        char counts[64], when[24], sub[2 * SENTINEL_TEXT_MAX];
        counts_text(p, counts, sizeof(counts));
        clean(when, sizeof(when), p->when, 20);
        snprintf(sub, sizeof(sub), "%s%sevaluated %s", counts, counts[0] != '\0' ? " - " : "", when);
        fit(row->sub, sizeof(row->sub), sub, CW - 80, SENTINEL_CHAR_W_SM);
    }
    if (warn > 0) {
        snprintf(out->section, sizeof(out->section), "%u READY   %u NEED ATTENTION", ready, warn);
    } else {
        snprintf(out->section, sizeof(out->section), "%u READY", ready);
    }
    out->section_warn = warn > 0;
}

/* current_profile(): the list's copy, or a re-check's answer when it is newer. */
static const sentinel_profile_doc_t *current_profile(const sentinel_model_t *model, const char *name,
                                                     const sentinel_doc_state_t **state)
{
    const sentinel_doc_state_t *list = &model->readiness_state;
    const sentinel_doc_state_t *recheck = &model->recheck_state;
    if (recheck->has_doc && same_subject(recheck, name) && strcmp(model->recheck.name, name) == 0 &&
            (!list->has_doc || recheck->at_ms > list->at_ms)) {
        *state = recheck;
        return &model->recheck;
    }
    *state = list;
    for (uint8_t i = 0; list->has_doc && i < model->readiness.count; ++i) {
        if (strcmp(model->readiness.item[i].name, name) == 0) {
            return &model->readiness.item[i];
        }
    }
    return NULL;
}

void sentinel_model_profile(const sentinel_model_t *model, const sentinel_nav_t *nav, int64_t now_ms,
                            sentinel_profile_view_t *out)
{
    if (model == NULL || nav == NULL || out == NULL) {
        return;
    }
    memset(out, 0, sizeof(*out));
    const sentinel_doc_state_t *state = NULL;
    const sentinel_profile_doc_t *p = current_profile(model, nav->id, &state);
    if (p == NULL) {
        message(&out->message, state->has_error ? state->error : state->has_doc ? "Profile not found." : "Loading...",
                SENTINEL_LEVEL_NONE);
        return;
    }
    const bool live = sentinel_doc_live(model, state, now_ms);
    out->doc = true;
    snprintf(out->name, sizeof(out->name), "%s", p->name);
    out->segments = result_levels(p, live, out->seg);
    unsigned passed = 0;
    for (uint8_t i = 0; i < out->segments; ++i) {
        passed += out->seg[i] == SENTINEL_LEVEL_OK;
    }
    snprintf(out->count, sizeof(out->count), "%u/%u", passed, (unsigned)out->segments);
    const sentinel_level_t level = verdict_level(p->verdict, live);
    snprintf(out->short_word.text, sizeof(out->short_word.text), "%s",
             level == SENTINEL_LEVEL_OK ? "PASS" : level == SENTINEL_LEVEL_NONE ? "NOT LIVE" : "CHECK");
    out->short_word.level = level;
    snprintf(out->verdict.text, sizeof(out->verdict.text), "%s", VERDICT_WORD[p->verdict]);
    out->verdict.level = level;
    out->title_lines = wrap(p->title, CW - 130, SENTINEL_CHAR_W_MD, 2, out->title);
    if (live) {
        char when[24];
        clean(when, sizeof(when), p->when, 20);
        sentinel_upper(when);
        snprintf(out->when, sizeof(out->when), "EVALUATED %s", when);
    } else {
        snprintf(out->when, sizeof(out->when), "NOT LIVE");
        out->when_warn = true;
    }
    out->requirements = p->lines;
    for (uint8_t i = 0; i < p->lines; ++i) {
        sentinel_requirement_t *r = &out->req[i];
        r->level = live_level(p->line[i].level, live);
        r->lines = wrap(p->line[i].text, TEXT_W - 34, SENTINEL_CHAR_W_MD, 2, r->text);
        if (p->line[i].has_fix) {
            char fix[128];
            snprintf(fix, sizeof(fix), "fix: %s", p->line[i].fix);
            r->fix_lines = wrap(fix, TEXT_W - 34, SENTINEL_CHAR_W_SM, 2, r->fix);
        }
    }
    out->recheck = live;
}

/* More ----------------------------------------------------------------------------- */

void sentinel_model_settings(const sentinel_model_t *model, int64_t now_ms, sentinel_settings_view_t *out)
{
    if (model == NULL || out == NULL) {
        return;
    }
    memset(out, 0, sizeof(*out));
    const sentinel_voice_status_t *v = &model->voice;
    const bool listening = sentinel_voice_listening(model, now_ms);
    snprintf(out->voice_state, sizeof(out->voice_state), "%s",
             !v->on ? "Off" : v->speaking ? "On - speaking now" : listening ? "On - listening"
             : "On - waiting for Sentinel");
    out->voice_strong = v->on && (listening || v->speaking);
    out->voice_on = v->on;
    out->volume = v->volume;
    char text[2 * SENTINEL_TEXT_MAX + SENTINEL_VOICE_TEXT_MAX];
    snprintf(text, sizeof(text), "Says Sentinel's critical alerts while this app is open");
    if (!v->on) {
        snprintf(text, sizeof(text), "Alerts are still shown here and sent to the other channels");
    } else if (v->problem[0] != '\0') {
        snprintf(text, sizeof(text), "Last try failed: %s", v->problem);
        out->voice_detail_warn = true;
    } else if (v->has_last) {
        char ago[16];
        age(ago, sizeof(ago), now_ms - v->last_at_ms);
        snprintf(text, sizeof(text), "%s%s ago: %s", v->last_ok ? "Said " : "Could not say ", ago, v->last.text);
        out->voice_detail_warn = !v->last_ok;
    }
    fit(out->voice_detail, sizeof(out->voice_detail), text, TEXT_W, SENTINEL_CHAR_W_SM);

    /* The connection without the setup guide (main.lua connection_state). */
    sentinel_conn_t conn = SENTINEL_CONN_WAITING;
    if (model->has_summary) {
        conn = now_ms - model->last_ok_ms > (int64_t)model->stale_ms ? SENTINEL_CONN_STALE : SENTINEL_CONN_LIVE;
    } else if (model->has_error) {
        conn = SENTINEL_CONN_NO_DATA;
    }
    static const char *const CONN[] = {
        [SENTINEL_CONN_SETUP] = "SETUP", [SENTINEL_CONN_WAITING] = "WAITING", [SENTINEL_CONN_NO_DATA] = "NO DATA",
        [SENTINEL_CONN_STALE] = "STALE", [SENTINEL_CONN_LIVE] = "LIVE",
    };
    snprintf(out->conn.text, sizeof(out->conn.text), "%s", CONN[conn]);
    out->conn.level = conn == SENTINEL_CONN_LIVE ? SENTINEL_LEVEL_OK : conn == SENTINEL_CONN_WAITING
                      ? SENTINEL_LEVEL_NONE : SENTINEL_LEVEL_WARN;
    char detail[2 * SENTINEL_TEXT_MAX] = "";
    const uint32_t poll_ms = model->poll_ms > 0 ? model->poll_ms : 1;
    if (model->has_summary) {
        const int64_t since = now_ms - model->last_ok_ms > 0 ? now_ms - model->last_ok_ms : 0;
        const double frac = since >= (int64_t)poll_ms ? 1.0 : (double)since / poll_ms;
        out->poll_visible = true;
        out->poll_deg = (uint16_t)floor(frac * 360);
        const unsigned secs = since >= 99999000 ? 99999u : (unsigned)(since / 1000);
        snprintf(out->secs, sizeof(out->secs), "%us", secs);
        char ago[16];
        age(ago, sizeof(ago), since);
        snprintf(detail, sizeof(detail), "updated %s ago - ", ago);
    } else {
        snprintf(out->secs, sizeof(out->secs), "-");
    }
    const size_t used = strlen(detail);
    snprintf(detail + used, sizeof(detail) - used, "every %u s - stale %u s", (unsigned)(model->poll_ms / 1000),
             (unsigned)(model->stale_ms / 1000));
    fit(out->conn_detail, sizeof(out->conn_detail), detail, CW - 200, SENTINEL_CHAR_W_SM);

    if (model->has_error) {
        out->problem_lines = wrap(model->last_error, TEXT_W, SENTINEL_CHAR_W_MD, SENTINEL_PROBLEM_LINES, out->problem);
    }
    out->server_set = model->setup.server[0] != '\0';
    fit(out->server, sizeof(out->server), out->server_set ? model->setup.server : "not configured", 200,
        SENTINEL_CHAR_W_MD);
    char about[2 * SENTINEL_TEXT_MAX];
    if (model->setup.board[0] != '\0') {
        snprintf(about, sizeof(about), "BOARD %s - CONSOLE v%s", model->setup.board, sentinel_model_version());
    } else {
        snprintf(about, sizeof(about), "CONSOLE v%s", sentinel_model_version());
    }
    fit(out->about, sizeof(out->about), about, CW - 2 * IN - 140, SENTINEL_CHAR_W_LBL);
}

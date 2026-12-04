// SPDX-License-Identifier: Apache-2.0
/* The Home view derived from the model at a given time: a port of the binder in
 * sentinel_home.lua and the Home parts of main.lua (header pill, footer, badge).
 * Levels are shown only while the data is live; otherwise everything is grey. */

#include <stdio.h>
#include <string.h>

#include "sentinel_model_priv.h"
#include "sentinel_version.h"

#define CALLOUT_NAME_PX 200   /* fit(..., 200, "nm") */
#define CALLOUT_DETAIL_PX 156 /* fit(..., 156, "sm") */
#define FOOTER_PX 420         /* one_line(foot, chars(420, "xs")) */
#define VOICE_LISTEN_STALES 2 /* Listening while Sentinel answered within two stale windows. */
#define ACK_BUSY "Acknowledging..."   /* While the acknowledgement is under way (inflight.busy). */
#define RECHECK_BUSY "Re-checking (up to a minute)..."

static sentinel_conn_t connection_state(const sentinel_model_t *model, int64_t now_ms)
{
    if (!model->has_summary) {
        return model->has_error ? SENTINEL_CONN_NO_DATA : SENTINEL_CONN_WAITING;
    }
    if (now_ms - model->last_ok_ms > (int64_t)model->stale_ms) {
        return SENTINEL_CONN_STALE;
    }
    return SENTINEL_CONN_LIVE;
}

static bool is_live(const sentinel_model_t *model, int64_t now_ms)
{
    return connection_state(model, now_ms) == SENTINEL_CONN_LIVE;
}

bool sentinel_doc_live(const sentinel_model_t *model, const sentinel_doc_state_t *state, int64_t now_ms)
{
    return state->has_doc && now_ms - state->at_ms <= (int64_t)model->stale_ms && is_live(model, now_ms);
}

/* Is the systems list fresh? (Fetched within the stale window, and the summary is live.) */
static bool systems_live(const sentinel_model_t *model, int64_t now_ms)
{
    return sentinel_doc_live(model, &model->systems_state, now_ms);
}

static sentinel_level_t state_level(sentinel_state_t state, bool live)
{
    if (!live) {
        return SENTINEL_LEVEL_NONE;
    }
    switch (state) {
    case SENTINEL_STATE_HEALTHY:
        return SENTINEL_LEVEL_OK;
    case SENTINEL_STATE_DEGRADED:
        return SENTINEL_LEVEL_WARN;
    case SENTINEL_STATE_CRITICAL:
    case SENTINEL_STATE_OFFLINE:
        return SENTINEL_LEVEL_CRIT;
    default:
        return SENTINEL_LEVEL_NONE;
    }
}

sentinel_level_t sentinel_state_level(sentinel_state_t state, bool live)
{
    return state_level(state, live);
}

static sentinel_level_t live_level(sentinel_level_t level, bool live)
{
    return live ? level : SENTINEL_LEVEL_NONE;
}

/* The worst level among a group's counts (counts_level). */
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
    if (counts->unknown > 0) {
        return SENTINEL_LEVEL_NONE;
    }
    return SENTINEL_LEVEL_OK;
}

static bool has_lab(const sentinel_model_t *model)
{
    return model->has_summary && (model->summary.hosts.present || model->summary.services.present);
}

static void fit(char *dst, size_t dst_size, const char *text, unsigned px, unsigned char_w_tenths)
{
    sentinel_fit(dst, dst_size, text, px, char_w_tenths);
}

static void upper(char *text)
{
    sentinel_upper(text);
}

static const char *state_word(sentinel_state_t state)
{
    static const char *const words[] = {
        [SENTINEL_STATE_UNKNOWN] = "UNKNOWN",   [SENTINEL_STATE_HEALTHY] = "HEALTHY",
        [SENTINEL_STATE_DEGRADED] = "DEGRADED", [SENTINEL_STATE_CRITICAL] = "CRITICAL",
        [SENTINEL_STATE_OFFLINE] = "OFFLINE",
    };
    return words[state];
}

static void rings(const sentinel_model_t *model, bool live, sentinel_home_view_t *out)
{
    const sentinel_systems_t *systems = &model->systems;
    const bool has = model->systems_state.has_doc;
    out->host_count = has ? systems->host_count : 0;
    out->service_count = has ? systems->service_count : 0;
    for (uint8_t i = 0; i < out->host_count; ++i) {
        out->host_level[i] = state_level(systems->hosts[i].state, live);
    }
    for (uint8_t i = 0; i < out->service_count; ++i) {
        out->service_level[i] = state_level(systems->services[i].state, live);
    }
}

/* How many systems are healthy, in the centre. */
static void centre(const sentinel_model_t *model, bool live, sentinel_home_view_t *out)
{
    const bool lab = has_lab(model);
    const sentinel_counts_t *h = &model->summary.hosts;
    const sentinel_counts_t *s = &model->summary.services;
    const unsigned total = lab ? (unsigned)h->total + s->total : 0;
    const unsigned healthy = lab ? (unsigned)h->healthy + s->healthy : 0;
    if (total > 0) {
        snprintf(out->big, sizeof(out->big), "%u", healthy);
        snprintf(out->of_text, sizeof(out->of_text), "OF %u%s", total, live ? " HEALTHY" : " - LAST KNOWN");
    } else {
        snprintf(out->big, sizeof(out->big), "-");
        out->of_text[0] = '\0';
    }
}

/* The centre chip: open incidents, or the connection when it is not live. */
static void chip(const sentinel_model_t *model, int64_t now_ms, bool live, sentinel_home_view_t *out)
{
    const sentinel_conn_t conn = connection_state(model, now_ms);
    if (conn == SENTINEL_CONN_WAITING) {
        snprintf(out->chip, sizeof(out->chip), "CONNECTING");
        out->chip_level = SENTINEL_LEVEL_NONE;
        return;
    }
    if (conn == SENTINEL_CONN_NO_DATA) {
        snprintf(out->chip, sizeof(out->chip), "NO DATA");
        out->chip_level = SENTINEL_LEVEL_CRIT;
        return;
    }
    if (conn == SENTINEL_CONN_STALE) {
        char age[16];
        sentinel_age_text(age, sizeof(age), now_ms - model->last_ok_ms);
        upper(age);
        snprintf(out->chip, sizeof(out->chip), "STALE %s", age);
        out->chip_level = SENTINEL_LEVEL_WARN;
        return;
    }
    const sentinel_incidents_t *inc = &model->summary.incidents;
    if (!has_lab(model) || !inc->present) {
        snprintf(out->chip, sizeof(out->chip), "NO INCIDENT DATA");
        out->chip_level = SENTINEL_LEVEL_NONE;
    } else if (inc->critical > 0) {
        snprintf(out->chip, sizeof(out->chip), "%u CRITICAL - %s", (unsigned)inc->critical,
                 inc->critical_unacked > 0 ? "NOT ACK" : "ACK");
        out->chip_level = SENTINEL_LEVEL_CRIT;
    } else if (inc->active > 0) {
        snprintf(out->chip, sizeof(out->chip), "%u OPEN", (unsigned)inc->active);
        out->chip_level = SENTINEL_LEVEL_WARN;
    } else {
        snprintf(out->chip, sizeof(out->chip), "%s", live ? "ALL CLEAR" : "NOT LIVE");
        out->chip_level = live ? SENTINEL_LEVEL_OK : SENTINEL_LEVEL_NONE;
    }
}

/* The worst system, called out at two o'clock. */
static void callout(const sentinel_model_t *model, int64_t now_ms, sentinel_home_view_t *out)
{
    const sentinel_systems_t *systems = &model->systems;
    if (!systems_live(model, now_ms) || !systems->has_worst) {
        return;
    }
    const sentinel_level_t level = state_level(systems->worst_state, true);
    out->callout.visible = true;
    out->callout.leader = true;
    out->callout.name_level = level;
    out->callout.leader_level = level;
    char name[SENTINEL_NAME_MAX];
    snprintf(name, sizeof(name), "%s", systems->worst_name);
    upper(name);
    fit(out->callout.name, sizeof(out->callout.name), name, CALLOUT_NAME_PX, SENTINEL_CHAR_W_NM);
    fit(out->callout.detail, sizeof(out->callout.detail),
        systems->worst_has_line ? systems->worst_line : state_word(systems->worst_state), CALLOUT_DETAIL_PX,
        SENTINEL_CHAR_W_SM);
    out->callout.target_kind = systems->worst_is_host ? SENTINEL_TARGET_HOST : SENTINEL_TARGET_SERVICE;
    snprintf(out->callout.target_id, sizeof(out->callout.target_id), "%s", systems->worst_id);
}

/* VOICE ALERTS: off, speaking, listening (Sentinel answered what to say lately) or
 * waiting for its first answer. */
bool sentinel_voice_listening(const sentinel_model_t *model, int64_t now_ms)
{
    return model->voice.on && model->voice_heard &&
           now_ms - model->voice_heard_ms <= VOICE_LISTEN_STALES * (int64_t)model->stale_ms;
}

static void voice(const sentinel_model_t *model, int64_t now_ms, sentinel_home_view_t *out)
{
    const sentinel_voice_status_t *v = &model->voice;
    const bool listening = sentinel_voice_listening(model, now_ms);
    const char *text = !v->on ? "OFF" : v->speaking ? "SPEAKING" : listening ? "ON - LISTENING" : "ON - WAITING";
    snprintf(out->voice, sizeof(out->voice), "%s", text);
    out->voice_on = v->on;
}

static void count_readout(const sentinel_counts_t *counts, bool lab, bool live, char *text, size_t size,
                          sentinel_level_t *level)
{
    if (lab && counts->present) {
        snprintf(text, size, "%u/%u", (unsigned)counts->healthy, (unsigned)counts->total);
    } else {
        snprintf(text, size, "-");
    }
    *level = live_level(lab ? counts_level(counts) : SENTINEL_LEVEL_NONE, live);
}

/* READY x/y: every profile by verdict, or the listed ones from an older server. */
static void ready_readout(const sentinel_model_t *model, bool live, char *text, size_t size,
                          sentinel_level_t *level)
{
    const sentinel_summary_t *summary = &model->summary;
    snprintf(text, size, "-");
    *level = SENTINEL_LEVEL_NONE;
    if (!model->has_summary) {
        return;
    }
    if (!summary->ready.present) {
        if (summary->readiness_count == 0) {
            return;
        }
        snprintf(text, size, "%u/%u", (unsigned)summary->readiness_ready, (unsigned)summary->readiness_count);
        *level = live_level(summary->readiness_ready == summary->readiness_count ? SENTINEL_LEVEL_OK
                            : SENTINEL_LEVEL_WARN, live);
        return;
    }
    const sentinel_ready_counts_t *r = &summary->ready;
    if (r->total == 0) {
        return;
    }
    snprintf(text, size, "%u/%u", (unsigned)r->ready, (unsigned)r->total);
    const sentinel_level_t worst = r->not_ready > 0 ? SENTINEL_LEVEL_CRIT : r->warnings > 0 ? SENTINEL_LEVEL_WARN
                                   : r->unknown > 0 ? SENTINEL_LEVEL_NONE : SENTINEL_LEVEL_OK;
    *level = live_level(worst, live);
}

/* main.lua footer() without notices: the summary's last failure, the screen's document's,
 * when the data was updated. */
static void footer_text(const sentinel_model_t *model, const sentinel_doc_state_t *systems, int64_t now_ms,
                        char *out_text, size_t out_size, sentinel_level_t *out_level)
{
    char text[2 * SENTINEL_TEXT_MAX];
    sentinel_level_t level = SENTINEL_LEVEL_NONE;
    if (model->has_error && model->has_summary) {
        snprintf(text, sizeof(text), "Last try failed: %s", model->last_error);
        level = SENTINEL_LEVEL_WARN;
    } else if (model->has_error) {
        snprintf(text, sizeof(text), "%s", model->last_error);
        level = SENTINEL_LEVEL_CRIT;
    } else if (systems != NULL && systems->has_error && systems->has_doc) {
        snprintf(text, sizeof(text), "Last try failed: %s", systems->error);
        level = SENTINEL_LEVEL_WARN;
    } else if (model->has_summary) {
        char age[16];
        sentinel_age_text(age, sizeof(age), now_ms - model->last_ok_ms);
        snprintf(text, sizeof(text), "Updated %s ago - v%s", age, SENTINEL_CONSOLE_VERSION);
    } else if (model->setup.detail[0] != '\0') {
        /* Paired, nothing heard yet: say with what (the link's "Paired as <name>"). */
        snprintf(text, sizeof(text), "%s - waiting for Sentinel", model->setup.detail);
    } else {
        snprintf(text, sizeof(text), "v%s", SENTINEL_CONSOLE_VERSION);
    }
    sentinel_clean_text(out_text, out_size, text, SIZE_MAX, out_size - 1);
    sentinel_one_line(out_text, sentinel_chars(FOOTER_PX, SENTINEL_CHAR_W_XS));
    *out_level = level;
}

static void footer(const sentinel_model_t *model, int64_t now_ms, sentinel_home_view_t *out)
{
    footer_text(model, &model->systems_state, now_ms, out->footer, sizeof(out->footer), &out->footer_level);
}

/* main.lua footer(): a notice first (4 s), then an action under way. */
static void notice_text(const sentinel_model_t *model, int64_t now_ms, char *out_text, size_t out_size,
                        sentinel_level_t *out_level, bool *out_muted)
{
    const char *text = NULL;
    if (model->notice[0] != '\0' && now_ms < model->notice_until_ms) {
        text = model->notice;
        *out_level = model->notice_level;
        *out_muted = model->notice_muted;
    } else if (model->action_busy) {
        text = model->action_recheck ? RECHECK_BUSY : ACK_BUSY;
        *out_level = SENTINEL_LEVEL_NONE;
        *out_muted = true;
    }
    if (text != NULL) {
        snprintf(out_text, out_size, "%s", text);
        sentinel_one_line(out_text, sentinel_chars(FOOTER_PX, SENTINEL_CHAR_W_XS));
    }
}

static void notice(const sentinel_model_t *model, int64_t now_ms, sentinel_home_view_t *out)
{
    notice_text(model, now_ms, out->footer, sizeof(out->footer), &out->footer_level, &out->footer_muted);
}

void sentinel_model_footer(const sentinel_model_t *model, const sentinel_doc_state_t *state, int64_t now_ms,
                           char *text, size_t size, sentinel_level_t *level, bool *muted)
{
    *muted = false;
    footer_text(model, state, now_ms, text, size, level);
    notice_text(model, now_ms, text, size, level, muted);
}

bool sentinel_model_live(const sentinel_model_t *model, int64_t now_ms)
{
    return !sentinel_setup_shown(model) && is_live(model, now_ms);
}

sentinel_conn_t sentinel_model_conn(const sentinel_model_t *model, int64_t now_ms)
{
    return sentinel_setup_shown(model) ? SENTINEL_CONN_SETUP : connection_state(model, now_ms);
}

void sentinel_model_home(const sentinel_model_t *model, int64_t now_ms, sentinel_home_view_t *out)
{
    if (model == NULL || out == NULL) {
        return;
    }
    memset(out, 0, sizeof(*out));
    /* While the board is being set up, the guide takes the centre and nothing is live. */
    const bool guide = sentinel_setup_shown(model);
    const bool live = !guide && is_live(model, now_ms);
    out->live = live;
    out->conn = guide ? SENTINEL_CONN_SETUP : connection_state(model, now_ms);

    rings(model, !guide && systems_live(model, now_ms), out);
    centre(model, live, out);
    chip(model, now_ms, live, out);
    if (!guide) {
        callout(model, now_ms, out);
    }
    voice(model, now_ms, out);

    const bool lab = has_lab(model);
    count_readout(&model->summary.hosts, lab, live, out->readout[SENTINEL_READOUT_HOSTS].text,
                  sizeof(out->readout[0].text), &out->readout[SENTINEL_READOUT_HOSTS].level);
    count_readout(&model->summary.services, lab, live, out->readout[SENTINEL_READOUT_SERVICES].text,
                  sizeof(out->readout[0].text), &out->readout[SENTINEL_READOUT_SERVICES].level);
    ready_readout(model, live, out->readout[SENTINEL_READOUT_READY].text, sizeof(out->readout[0].text),
                  &out->readout[SENTINEL_READOUT_READY].level);

    footer(model, now_ms, out);
    if (guide) {
        sentinel_setup_view(model, now_ms, out); /* The guide's chip, footer and empty centre. */
    }
    notice(model, now_ms, out);

    const sentinel_incidents_t *inc = &model->summary.incidents;
    const bool incidents = lab && inc->present;
    out->open_incidents = incidents ? inc->active : 0;
    out->badge_level = incidents && inc->critical > 0 ? SENTINEL_LEVEL_CRIT : SENTINEL_LEVEL_WARN;
}

const char *sentinel_model_version(void)
{
    return SENTINEL_CONSOLE_VERSION;
}

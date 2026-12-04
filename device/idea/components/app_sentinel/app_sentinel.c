// SPDX-License-Identifier: Apache-2.0
/* The console controller: one GSP timer pulls replies from the data source and the
 * spoken-alert state into the model, derives the shown screen (Home or a page) and the
 * takeover, and sends their differences to the scene; one event callback turns taps into
 * navigation, dismissals and actions; the pointer observer scrolls a page's column. The
 * same code runs on the device and in the Host simulator (main.lua's loop, without the
 * network job). */

#include "app_sentinel.h"

#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "bundle_gsp.h"
#include "home_view.h"
#include "page_view.h"

#define TICK_MS 50             /* TICK_MS in sentinel_base.lua */
#define REFRESH_MS 250         /* RENDER_EVERY_MS: ages and staleness move on */
#define REPLIES_PER_TICK 4     /* Bounded work per tick. */
#define DEFAULT_UPDATES_PER_TICK 40 /* Below the device's GSP command queue (CONFIG_ESP_GSP_QUEUE_DEPTH 64). */
#define POINTERS_PER_TICK 16   /* Injected pointer samples handled per tick. */
#define OBSERVED_MS 250        /* GSP's observer saw a sample this lately: injected copies are dropped. */
#define DRAG_START_PX 16       /* CONFIG_ESP_GSP_TAP_SLOP_PX: a move this far is a drag, not a tap. */
#define VIEW_X0 24             /* The body (B.X0, B.BODY_Y, B.CW, B.BODY_H). */
#define VIEW_Y0 106
#define VIEW_W 432
#define VIEW_H 290

typedef enum { DRAG_IDLE = 0, DRAG_PRESSED, DRAG_SCROLLING, DRAG_IGNORED } drag_t;

/* Only this implementation can observe or mutate controller state. */
struct app_sentinel {
    esp_gsp_handle_t ui;
    app_sentinel_config_t config;
    sentinel_model_t *model;
    sentinel_setup_status_t setup;  /* Last setup state applied to the model. */
    sentinel_setup_status_t polled; /* Scratch for the setup callback (off the render stack). */
    sentinel_voice_status_t voice;  /* Last voice state applied to the model. */
    sentinel_voice_status_t voice_polled;
    home_view_t *view;
    page_view_t *pages;
    void *timer;
    sentinel_nav_t nav;                /* The screen shown. */
    bool pair_guide;                   /* More: "how to pair again" is open. */
    sentinel_home_view_t state;        /* What Home shows now (targets for taps). */
    sentinel_takeover_view_t takeover; /* What the takeover shows now (over every screen when visible). */
    sentinel_chrome_view_t chrome;
    /* The shown page's view (the binder reads its texts from here: kept until the next refresh). */
    sentinel_systems_view_t systems;
    sentinel_system_view_t system;
    sentinel_incidents_view_t incidents;
    sentinel_incident_view_t incident;
    sentinel_readiness_view_t readiness;
    sentinel_profile_view_t profile;
    sentinel_settings_view_t settings;
    int32_t content_h; /* The shown column's height. */
    int32_t scroll;    /* Its offset. */
    drag_t drag;
    int32_t drag_y0, drag_scroll0;
    int64_t observed_ms; /* When GSP's pointer observer last reported a sample. */
    uint32_t actions;
    int64_t refreshed_ms;
    bool dirty;
    uint32_t replies;
    uint32_t failures;
    size_t pending;
    bool has_nav;
    app_sentinel_nav_t last_nav;
    esp_gsp_err_t last_error;
};

static void remember_error(struct app_sentinel *s, esp_gsp_err_t err)
{
    if (err != ESP_GSP_OK) {
        s->last_error = err;
    }
}

static page_t page_of(sentinel_view_t view)
{
    static const page_t PAGES[SENTINEL_VIEW_COUNT] = {
        [SENTINEL_VIEW_HOME] = PAGE_NONE,          [SENTINEL_VIEW_SYSTEMS] = PAGE_SYSTEMS,
        [SENTINEL_VIEW_SYSTEM] = PAGE_SYSTEM,       [SENTINEL_VIEW_INCIDENTS] = PAGE_INCIDENTS,
        [SENTINEL_VIEW_INCIDENT] = PAGE_INCIDENT,   [SENTINEL_VIEW_READINESS] = PAGE_READINESS,
        [SENTINEL_VIEW_PROFILE] = PAGE_PROFILE,     [SENTINEL_VIEW_SETTINGS] = PAGE_SETTINGS,
    };
    return (unsigned)view < SENTINEL_VIEW_COUNT ? PAGES[view] : PAGE_NONE;
}

static void scroll_to(struct app_sentinel *s, int32_t offset)
{
    const int32_t max = s->content_h > VIEW_H ? s->content_h - VIEW_H : 0;
    offset = offset < 0 ? 0 : offset > max ? max : offset;
    s->scroll = offset;
    remember_error(s, page_view_scroll(s->pages, offset));
}

/* The shown page's view, into the controller. */
static int32_t refresh_page(struct app_sentinel *s, int64_t now_ms)
{
    switch (page_of(s->nav.view)) {
    case PAGE_SYSTEMS:
        sentinel_model_systems(s->model, now_ms, &s->systems);
        return page_view_set_systems(s->pages, &s->systems);
    case PAGE_SYSTEM:
        sentinel_model_system(s->model, &s->nav, now_ms, &s->system);
        return page_view_set_system(s->pages, &s->system);
    case PAGE_INCIDENTS:
        sentinel_model_incidents(s->model, now_ms, &s->incidents);
        return page_view_set_incidents(s->pages, &s->incidents);
    case PAGE_INCIDENT:
        sentinel_model_incident(s->model, &s->nav, now_ms, &s->incident);
        return page_view_set_incident(s->pages, &s->incident);
    case PAGE_READINESS:
        sentinel_model_readiness(s->model, now_ms, &s->readiness);
        return page_view_set_readiness(s->pages, &s->readiness);
    case PAGE_PROFILE:
        sentinel_model_profile(s->model, &s->nav, now_ms, &s->profile);
        return page_view_set_profile(s->pages, &s->profile);
    case PAGE_SETTINGS:
        sentinel_model_settings(s->model, now_ms, &s->settings);
        return page_view_set_settings(s->pages, &s->settings, s->pair_guide);
    default:
        return 0;
    }
}

static void refresh(struct app_sentinel *s, int64_t now_ms)
{
    sentinel_model_home(s->model, now_ms, &s->state);
    sentinel_model_takeover(s->model, now_ms, &s->takeover);
    sentinel_model_chrome(s->model, &s->nav, now_ms, &s->chrome);
    const page_t page = page_of(s->nav.view);
    if (page != PAGE_NONE) {
        /* The footer is the screen's (its document's last failure), not Home's. */
        snprintf(s->state.footer, sizeof(s->state.footer), "%s", s->chrome.footer);
        s->state.footer_level = s->chrome.footer_level;
        s->state.footer_muted = s->chrome.footer_muted;
    }
    home_view_set(s->view, &s->state);
    home_view_set_takeover(s->view, &s->takeover);
    page_view_set_chrome(s->pages, &s->chrome, page);
    s->content_h = refresh_page(s, now_ms);
    if (s->scroll > 0 && s->drag != DRAG_SCROLLING) {
        scroll_to(s, s->scroll); /* A shorter column pulls the offset back. */
    }
    s->refreshed_ms = now_ms;
    s->dirty = false;
}

static void flush(struct app_sentinel *s)
{
    esp_gsp_err_t err = ESP_GSP_OK;
    const size_t budget = s->config.updates_per_tick;
    /* The takeover and Home first (the takeover paints over everything), the page layer
     * with what is left, but never less than half. */
    const size_t home = home_view_flush(s->view, budget / 2, &err);
    remember_error(s, err);
    s->pending = home + page_view_flush(s->pages, budget - budget / 2, &err);
    remember_error(s, err);
}

static bool same_setup(const sentinel_setup_status_t *a, const sentinel_setup_status_t *b)
{
    /* Field by field: padding need not match. */
    return a->state == b->state && a->retry_at_ms == b->retry_at_ms &&
           strncmp(a->detail, b->detail, sizeof(a->detail)) == 0 &&
           strncmp(a->problem, b->problem, sizeof(a->problem)) == 0 &&
           strncmp(a->server, b->server, sizeof(a->server)) == 0 && strncmp(a->board, b->board, sizeof(a->board)) == 0;
}

/* Apply the source's setup state when it changed; true if it did. */
static bool poll_setup(struct app_sentinel *s)
{
    sentinel_setup_status_t *status = &s->polled;
    memset(status, 0, sizeof(*status));
    if (s->config.setup == NULL || !s->config.setup(s->config.setup_ctx, status)) {
        return false;
    }
    if (same_setup(status, &s->setup)) {
        return false;
    }
    s->setup = *status;
    sentinel_model_set_setup(s->model, status);
    return true;
}

/* Apply the link's spoken-alert state when it changed; true if it did. Both copies
 * are whole-struct copies of one zeroed source, so memcmp compares values. */
static bool poll_voice(struct app_sentinel *s)
{
    sentinel_voice_status_t *status = &s->voice_polled;
    memset(status, 0, sizeof(*status));
    if (s->config.voice == NULL || !s->config.voice(s->config.voice_ctx, status)) {
        return false;
    }
    if (memcmp(status, &s->voice, sizeof(*status)) == 0) {
        return false;
    }
    s->voice = *status;
    sentinel_model_set_voice_status(s->model, status);
    return true;
}

static void drag(struct app_sentinel *s, int32_t x, int32_t y, bool pressed);

/* Samples injected outside GSP's touch path. If GSP's own observer reported samples lately,
 * the injected ones reached it too and are dropped here. */
static void poll_pointer(struct app_sentinel *s, int64_t now_ms)
{
    app_sentinel_pointer_t sample;
    for (int n = 0; s->config.pointer != NULL && n < POINTERS_PER_TICK; ++n) {
        if (!s->config.pointer(s->config.pointer_ctx, &sample)) {
            break;
        }
        if (now_ms - s->observed_ms > OBSERVED_MS) {
            drag(s, sample.x, sample.y, sample.pressed);
        }
    }
}

static void tick(esp_gsp_handle_t ui, void *ctx)
{
    (void)ui;
    struct app_sentinel *s = ctx;
    const int64_t now_ms = s->config.clock(s->config.clock_ctx);
    if (poll_setup(s)) {
        s->dirty = true;
    }
    if (poll_voice(s)) {
        s->dirty = true;
    }
    poll_pointer(s, now_ms);
    for (int n = 0; s->config.source != NULL && n < REPLIES_PER_TICK; ++n) {
        app_sentinel_poll_t poll = {.now_ms = now_ms, .poll_ms = sentinel_model_poll_ms(s->model)};
        sentinel_nav_want(&s->nav, &poll.want);
        sentinel_reply_t reply;
        if (!s->config.source(s->config.source_ctx, &poll, &reply)) {
            break;
        }
        if (sentinel_model_apply(s->model, &reply, now_ms)) {
            s->replies++;
        } else {
            s->failures++;
        }
        s->dirty = true;
    }
    if (s->dirty || now_ms - s->refreshed_ms >= REFRESH_MS) {
        refresh(s, now_ms);
    }
    flush(s);
}

/* Navigation ------------------------------------------------------------------------------ */

static void report(struct app_sentinel *s, const app_sentinel_nav_t *nav)
{
    s->has_nav = true;
    s->last_nav = *nav;
    if (s->config.navigate != NULL) {
        s->config.navigate(s->config.navigate_ctx, nav);
    }
}

static app_sentinel_screen_t screen_of(sentinel_view_t view)
{
    static const app_sentinel_screen_t SCREENS[SENTINEL_VIEW_COUNT] = {
        [SENTINEL_VIEW_HOME] = APP_SENTINEL_NAV_HOME,           [SENTINEL_VIEW_SYSTEMS] = APP_SENTINEL_NAV_SYSTEMS,
        [SENTINEL_VIEW_SYSTEM] = APP_SENTINEL_NAV_SYSTEM,       [SENTINEL_VIEW_INCIDENTS] = APP_SENTINEL_NAV_INCIDENTS,
        [SENTINEL_VIEW_INCIDENT] = APP_SENTINEL_NAV_INCIDENT,   [SENTINEL_VIEW_READINESS] = APP_SENTINEL_NAV_READINESS,
        [SENTINEL_VIEW_PROFILE] = APP_SENTINEL_NAV_PROFILE,     [SENTINEL_VIEW_SETTINGS] = APP_SENTINEL_NAV_SETTINGS,
    };
    return (unsigned)view < SENTINEL_VIEW_COUNT ? SCREENS[view] : APP_SENTINEL_NAV_HOME;
}

/* set_view(): show the screen from its top; its document is asked for with the next poll
 * (main.lua: view_next_ms = 0). */
static void show(struct app_sentinel *s, const sentinel_nav_t *next)
{
    const bool moved = !sentinel_nav_same(&s->nav, next);
    s->nav = *next;
    s->drag = s->drag == DRAG_IDLE ? DRAG_IDLE : DRAG_IGNORED; /* A finger still down does not scroll. */
    if (moved) {
        s->pair_guide = false;
        s->content_h = 0;
        scroll_to(s, 0);
    }
    s->dirty = true;
    app_sentinel_nav_t nav = {.screen = screen_of(next->view), .kind = next->kind};
    snprintf(nav.id, sizeof(nav.id), "%s", next->id);
    report(s, &nav);
}

static void go(struct app_sentinel *s, sentinel_view_t view, sentinel_target_kind_t kind, const char *id)
{
    sentinel_nav_t next = s->nav;
    if (sentinel_nav_go(&next, view, kind, id)) {
        show(s, &next);
    }
}

static void back(struct app_sentinel *s)
{
    sentinel_nav_t next = s->nav;
    if (sentinel_nav_back(&next)) {
        show(s, &next);
        return;
    }
    /* Home's back leaves the app on the Lua board; this app is the board's only one. */
    const app_sentinel_nav_t nav = {.screen = APP_SENTINEL_NAV_BACK};
    report(s, &nav);
}

/* Actions ---------------------------------------------------------------------------------- */

static bool act(struct app_sentinel *s, const app_sentinel_action_t *action)
{
    if (s->config.act != NULL && s->config.act(s->config.act_ctx, action)) {
        s->actions++;
        return true;
    }
    return false;
}

/* HOLD TO ACKNOWLEDGE (the takeover's or the incident's): queue the ack and say so. */
static void acknowledge(struct app_sentinel *s, const char *incident)
{
    const int64_t now_ms = s->config.clock(s->config.clock_ctx);
    if (sentinel_model_action_busy(s->model)) {
        sentinel_model_notice(s->model, "Already sending - wait", SENTINEL_LEVEL_NONE, true, now_ms);
        return;
    }
    app_sentinel_action_t action = {.act = APP_SENTINEL_ACT_ACK};
    snprintf(action.id, sizeof(action.id), "%s", incident);
    if (act(s, &action)) {
        sentinel_model_ack_sent(s->model, now_ms);
    } else {
        sentinel_model_notice(s->model, "Acknowledge failed: not sent - try again", SENTINEL_LEVEL_CRIT, false,
                              now_ms);
    }
    s->dirty = true;
}

/* HOLD TO RE-CHECK NOW (a profile). */
static void recheck(struct app_sentinel *s, const char *name)
{
    const int64_t now_ms = s->config.clock(s->config.clock_ctx);
    if (sentinel_model_action_busy(s->model)) {
        sentinel_model_notice(s->model, "Already sending - wait", SENTINEL_LEVEL_NONE, true, now_ms);
        return;
    }
    app_sentinel_action_t action = {.act = APP_SENTINEL_ACT_RECHECK};
    snprintf(action.id, sizeof(action.id), "%s", name);
    if (act(s, &action)) {
        sentinel_model_recheck_sent(s->model, now_ms);
    } else {
        sentinel_model_notice(s->model, "Re-check failed: not sent - try again", SENTINEL_LEVEL_CRIT, false, now_ms);
    }
    s->dirty = true;
}

/* More: voice on/off and volume go to the link (kept in its NVS namespace), or stay local. */
static void set_voice(struct app_sentinel *s, bool on, uint8_t volume)
{
    const app_sentinel_action_t action = {.act = APP_SENTINEL_ACT_VOICE, .on = on, .volume = volume};
    if (s->config.voice == NULL) {
        sentinel_model_set_voice(s->model, on, false);
    } else if (!act(s, &action)) {
        sentinel_model_notice(s->model, "Not changed - try again", SENTINEL_LEVEL_WARN, false,
                              s->config.clock(s->config.clock_ctx));
    }
    s->dirty = true;
}

static void simple_action(struct app_sentinel *s, app_sentinel_act_t kind, const char *done)
{
    const app_sentinel_action_t action = {.act = kind};
    const int64_t now_ms = s->config.clock(s->config.clock_ctx);
    if (act(s, &action)) {
        sentinel_model_notice(s->model, done, SENTINEL_LEVEL_NONE, true, now_ms);
    } else {
        sentinel_model_notice(s->model, "Not sent - try again", SENTINEL_LEVEL_WARN, false, now_ms);
    }
    s->dirty = true;
}

/* Later, Close and acting on it put the screen back; a new critical alert brings it again. */
static void dismiss(struct app_sentinel *s)
{
    sentinel_model_dismiss(s->model, s->takeover.key);
    s->takeover.visible = false; /* The screen takes taps again; the scene follows on the next tick. */
    s->dirty = true;
}

/* The takeover is modal: its root takes every tap its controls do not. */
static void on_takeover_event(struct app_sentinel *s, const esp_gsp_event_t *event)
{
    char incident[SENTINEL_ID_MAX];
    snprintf(incident, sizeof(incident), "%s", s->takeover.incident);
    if (gsp_home_event_is_tap_later(event)) {
        dismiss(s);
    } else if (gsp_home_event_is_tap_subject(event) && s->takeover.can_open) {
        dismiss(s);
        go(s, SENTINEL_VIEW_INCIDENT, SENTINEL_TARGET_NONE, incident);
    } else if (gsp_home_event_is_hold_ack(event) && s->takeover.can_ack) {
        acknowledge(s, incident);
        dismiss(s);
    }
}

static void on_page_tap(struct app_sentinel *s, const page_tap_t *tap)
{
    static const uint8_t VOLUMES[] = {60, 80, 100};
    const bool voice_on = s->settings.voice_on;
    const uint8_t volume = s->settings.volume;
    const uint8_t i = tap->index;
    switch (tap->kind) {
    case PAGE_TAP_STRIP:
        go(s, s->chrome.strip_target, SENTINEL_TARGET_NONE, NULL);
        break;
    case PAGE_TAP_HOST_ROW:
        if (i < s->systems.hosts) {
            go(s, SENTINEL_VIEW_SYSTEM, SENTINEL_TARGET_HOST, s->systems.host[i].id);
        }
        break;
    case PAGE_TAP_SERVICE_ROW:
        if (i < s->systems.services) {
            go(s, SENTINEL_VIEW_SYSTEM, SENTINEL_TARGET_SERVICE, s->systems.service[i].id);
        }
        break;
    case PAGE_TAP_OPEN_CARD:
        if (i < s->incidents.open) {
            go(s, SENTINEL_VIEW_INCIDENT, SENTINEL_TARGET_NONE, s->incidents.card[i].id);
        }
        break;
    case PAGE_TAP_RESOLVED_ROW:
        if (i < s->incidents.resolved) {
            go(s, SENTINEL_VIEW_INCIDENT, SENTINEL_TARGET_NONE, s->incidents.row[i].id);
        }
        break;
    case PAGE_TAP_HOLD_ACK:
        if (s->nav.view == SENTINEL_VIEW_INCIDENT && s->incident.action == SENTINEL_INCIDENT_HOLD) {
            acknowledge(s, s->incident.id);
        }
        break;
    case PAGE_TAP_PROFILE_ROW:
        if (i < s->readiness.rows) {
            go(s, SENTINEL_VIEW_PROFILE, SENTINEL_TARGET_NONE, s->readiness.row[i].name);
        }
        break;
    case PAGE_TAP_HOLD_RECHECK:
        if (s->nav.view == SENTINEL_VIEW_PROFILE && s->profile.recheck) {
            recheck(s, s->profile.name);
        }
        break;
    case PAGE_TAP_VOICE_SWITCH:
        set_voice(s, !voice_on, volume);
        break;
    case PAGE_TAP_VOLUME:
        set_voice(s, voice_on, VOLUMES[i < 3 ? i : 2]);
        break;
    case PAGE_TAP_VOICE_TEST:
        if (voice_on) {
            simple_action(s, APP_SENTINEL_ACT_VOICE_TEST, "Test asked - Sentinel will say it");
        } else {
            sentinel_model_notice(s->model, "Turn voice alerts on first", SENTINEL_LEVEL_NONE, true,
                                  s->config.clock(s->config.clock_ctx));
        }
        break;
    case PAGE_TAP_REFRESH:
        simple_action(s, APP_SENTINEL_ACT_REFRESH, "Updating...");
        break;
    case PAGE_TAP_PAIR:
        s->pair_guide = !s->pair_guide;
        s->dirty = true;
        break;
    default:
        break;
    }
}

/* Every part of Home opens the screen behind it (sentinel_home.lua hotspots), the tabs
 * and back navigate (main.lua), and each page's controls do what its Lua screen does;
 * while the takeover covers the screen, only its controls act. */
static void on_event(esp_gsp_handle_t ui, const esp_gsp_event_t *event, void *ctx)
{
    (void)ui;
    static const struct {
        bool (*is)(const esp_gsp_event_t *);
        sentinel_view_t view;
    } TAPS[] = {
        {gsp_home_event_is_tap_pill, SENTINEL_VIEW_SETTINGS},
        {gsp_home_event_is_tap_ring, SENTINEL_VIEW_SYSTEMS},
        {gsp_home_event_is_tap_chip, SENTINEL_VIEW_INCIDENTS},
        {gsp_home_event_is_tap_hosts, SENTINEL_VIEW_SYSTEMS},
        {gsp_home_event_is_tap_services, SENTINEL_VIEW_SYSTEMS},
        {gsp_home_event_is_tap_ready, SENTINEL_VIEW_READINESS},
        {gsp_home_event_is_tap_nav_home, SENTINEL_VIEW_HOME},
        {gsp_home_event_is_tap_nav_systems, SENTINEL_VIEW_SYSTEMS},
        {gsp_home_event_is_tap_nav_alerts, SENTINEL_VIEW_INCIDENTS},
        {gsp_home_event_is_tap_nav_ready, SENTINEL_VIEW_READINESS},
        {gsp_home_event_is_tap_nav_more, SENTINEL_VIEW_SETTINGS},
    };
    struct app_sentinel *s = ctx;
    if (s->takeover.visible) {
        on_takeover_event(s, event);
        return;
    }
    if (gsp_home_event_is_tap_back(event)) {
        back(s);
        return;
    }
    if (gsp_home_event_is_tap_callout(event)) {
        if (s->nav.view == SENTINEL_VIEW_HOME && s->state.callout.target_kind != SENTINEL_TARGET_NONE) {
            go(s, SENTINEL_VIEW_SYSTEM, s->state.callout.target_kind, s->state.callout.target_id);
        }
        return;
    }
    for (size_t i = 0; i < sizeof(TAPS) / sizeof(TAPS[0]); ++i) {
        if (TAPS[i].is(event)) {
            go(s, TAPS[i].view, SENTINEL_TARGET_NONE, NULL);
            return;
        }
    }
    page_tap_t tap;
    if (page_view_tap(event, &tap)) {
        on_page_tap(s, &tap);
    }
}

/* Scrolling: a vertical drag that starts in the body moves its column (the Lua body
 * scrolls); GSP's own tap slop keeps a drag from also tapping what is under it. */
static void drag(struct app_sentinel *s, int32_t x, int32_t y, bool pressed)
{
    if (!pressed) {
        s->drag = DRAG_IDLE;
        return;
    }
    if (s->drag == DRAG_IDLE) {
        const bool in_body = x >= VIEW_X0 && x < VIEW_X0 + VIEW_W && y >= VIEW_Y0 && y < VIEW_Y0 + VIEW_H;
        const bool page = page_of(s->nav.view) != PAGE_NONE && !s->takeover.visible;
        s->drag = in_body && page ? DRAG_PRESSED : DRAG_IGNORED;
        s->drag_y0 = y;
        s->drag_scroll0 = s->scroll;
        return;
    }
    if (s->drag == DRAG_PRESSED && abs(y - s->drag_y0) >= DRAG_START_PX) {
        s->drag = DRAG_SCROLLING;
    }
    if (s->drag == DRAG_SCROLLING) {
        scroll_to(s, s->drag_scroll0 - (y - s->drag_y0));
    }
}

static void on_pointer(esp_gsp_handle_t ui, int32_t x, int32_t y, bool pressed, void *ctx)
{
    (void)ui;
    struct app_sentinel *s = ctx;
    s->observed_ms = s->config.clock(s->config.clock_ctx);
    drag(s, x, y, pressed);
}

esp_gsp_err_t app_sentinel_pointer(app_sentinel_handle_t handle, int32_t x, int32_t y, bool pressed)
{
    if (handle == NULL) {
        return ESP_GSP_ERR_INVALID_ARG;
    }
    drag(handle, x, y, pressed);
    return ESP_GSP_OK;
}

/* Lifecycle --------------------------------------------------------------------------------- */

static void release(struct app_sentinel *s)
{
    page_view_destroy(s->pages);
    home_view_destroy(s->view);
    sentinel_model_destroy(s->model);
    free(s);
}

esp_gsp_err_t app_sentinel_create(esp_gsp_handle_t ui, const app_sentinel_config_t *config,
                                  app_sentinel_handle_t *out_handle)
{
    if (out_handle == NULL) {
        return ESP_GSP_ERR_INVALID_ARG;
    }
    *out_handle = NULL;
    if (ui == NULL || config == NULL || config->clock == NULL) {
        return ESP_GSP_ERR_INVALID_ARG;
    }
    struct app_sentinel *s = calloc(1, sizeof(*s));
    if (s == NULL) {
        return ESP_GSP_ERR_NO_MEM;
    }
    s->ui = ui;
    s->config = *config;
    if (s->config.updates_per_tick == 0) {
        s->config.updates_per_tick = DEFAULT_UPDATES_PER_TICK;
    }
    sentinel_nav_init(&s->nav);
    s->model = sentinel_model_create();
    s->view = home_view_create(ui);
    s->pages = page_view_create(ui);
    if (s->model == NULL || s->view == NULL || s->pages == NULL) {
        release(s);
        return ESP_GSP_ERR_NO_MEM;
    }
    s->setup.state = SENTINEL_SETUP_READY;
    (void)poll_setup(s);
    sentinel_model_set_voice(s->model, config->voice_on, false);
    (void)poll_voice(s);
    refresh(s, config->clock(config->clock_ctx));
    flush(s);

    /* Allocate the tick before publishing callbacks: no half-started controller. */
    s->timer = esp_gsp_timer_create(ui, TICK_MS, tick, s);
    if (s->timer == NULL) {
        release(s);
        return ESP_GSP_ERR_NO_MEM;
    }
    const esp_gsp_err_t err = esp_gsp_on_event(ui, on_event, s);
    if (err != ESP_GSP_OK) {
        if (esp_gsp_timer_delete(ui, s->timer) == ESP_GSP_OK) {
            release(s);
        }
        /* A timer that cannot be deleted keeps its context: leak rather than dangle. */
        return err;
    }
    /* Without a pointer observer (an older simulator) the pages work but do not scroll. */
    (void)esp_gsp_set_pointer_observer(ui, on_pointer, s);
    *out_handle = s;
    return ESP_GSP_OK;
}

esp_gsp_err_t app_sentinel_set_voice(app_sentinel_handle_t handle, bool on, bool speaking)
{
    if (handle == NULL) {
        return ESP_GSP_ERR_INVALID_ARG;
    }
    sentinel_model_set_voice(handle->model, on, speaking);
    handle->dirty = true;
    return ESP_GSP_OK;
}

esp_gsp_err_t app_sentinel_read(app_sentinel_handle_t handle, app_sentinel_snapshot_t *out_snapshot)
{
    if (handle == NULL || out_snapshot == NULL) {
        return ESP_GSP_ERR_INVALID_ARG;
    }
    *out_snapshot = (app_sentinel_snapshot_t) {
        .conn = handle->state.conn,
        .replies = handle->replies,
        .failures = handle->failures,
        .pending_updates = (uint32_t)handle->pending,
        .has_nav = handle->has_nav,
        .last_nav = handle->last_nav,
        .shown = handle->nav,
        .scroll = handle->scroll,
        .takeover = handle->takeover.visible,
        .actions = handle->actions,
        .last_error = handle->last_error,
    };
    return ESP_GSP_OK;
}

esp_gsp_err_t app_sentinel_destroy(app_sentinel_handle_t *handle)
{
    if (handle == NULL) {
        return ESP_GSP_ERR_INVALID_ARG;
    }
    struct app_sentinel *s = *handle;
    if (s == NULL) {
        return ESP_GSP_OK;
    }
    esp_gsp_err_t err = esp_gsp_on_event(s->ui, NULL, NULL);
    if (err != ESP_GSP_OK) {
        return err;
    }
    (void)esp_gsp_set_pointer_observer(s->ui, NULL, NULL);
    if (s->timer != NULL) {
        err = esp_gsp_timer_delete(s->ui, s->timer);
        if (err != ESP_GSP_OK) {
            return err;
        }
        s->timer = NULL;
    }
    release(s);
    *handle = NULL;
    return ESP_GSP_OK;
}

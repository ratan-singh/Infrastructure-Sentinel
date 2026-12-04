// SPDX-License-Identifier: Apache-2.0
/* PC adapter for the GSP simulator: the same console controller as the device, fed by
 * the fixture player instead of the network. Configured from the environment,
 * because the bridge's main() owns the command line:
 *
 *   SENTINEL_FIXTURES  directory with summary.json, systems.json, voice.json
 *                      (default: the project's fixtures/critical)
 *   SENTINEL_LINK      up (default) | down | drop:<seconds>
 *   SENTINEL_VOICE     on (default) | off
 *   SENTINEL_VOICE_FIXTURE  a voice reply to use instead of the directory's voice.json
 *   SENTINEL_SPEAK_S   how long the stub player speaks a batch (default 8)
 *   SENTINEL_ACK       ok (default) | slow | fail:<HTTP status>: how Sentinel answers
 *                      hold to acknowledge
 *   SENTINEL_SETUP     configured (default) | paired | missing | bad-server | no-code
 *                      | no-wifi | wifi-joining | wifi-failed | pairing | pair-retry
 *                      | code-rejected | token-rejected
 *
 * SENTINEL_SETUP stands in for the device link's setup state (app_sentinel_link):
 * `paired` has a token but no answer yet (the fixtures are not played); the other
 * values show the setup guide, without data. Spoken alerts and acknowledgements go
 * through sim_link.c: the real voice state machine with a stub player.
 */

#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "app_sentinel.h"
#include "fixture_source.h"
#include "gsp_sim_bridge.h"
#include "sim_link.h"

#ifndef SENTINEL_DEFAULT_FIXTURES
#define SENTINEL_DEFAULT_FIXTURES "fixtures/critical"
#endif

/* The bridge ABI has no caller context. Keep only owned handles and values here. */
static struct {
    app_sentinel_handle_t controller;
    fixture_source_t *source;
    sim_link_t *link;
    sentinel_setup_status_t setup; /* What SENTINEL_SETUP asked for. */
    bool retry;                    /* setup.retry_at_ms counts from the first tick. */
} backend;

/* SENTINEL_SETUP values: the link's state with sample details (no real addresses). */
static const struct {
    const char *name;
    sentinel_setup_t state;
    const char *detail;
    const char *problem;
    uint32_t retry_s; /* A retry this far after start; 0 = none. */
} SETUPS[] = {
    {"configured", SENTINEL_SETUP_READY, "", "", 0},
    {"paired", SENTINEL_SETUP_READY, "Paired as lab-board", "", 0},
    {"missing", SENTINEL_SETUP_UNCONFIGURED, "", "", 0},
    {"bad-server", SENTINEL_SETUP_SERVER_INVALID, "", "sentinel_server must start with http://", 0},
    {"no-code", SENTINEL_SETUP_NEED_CODE, "", "", 0},
    {"no-wifi", SENTINEL_SETUP_NO_WIFI, "", "", 0},
    {"wifi-joining", SENTINEL_SETUP_WIFI_JOINING, "", "", 0},
    {"wifi-failed", SENTINEL_SETUP_WIFI_FAILED, "password rejected", "", 30},
    {"pairing", SENTINEL_SETUP_PAIRING, "10.0.0.5:8710", "", 0},
    {"pair-retry", SENTINEL_SETUP_PAIRING, "10.0.0.5:8710", "Too many pairing attempts (HTTP 429)", 60},
    {"code-rejected", SENTINEL_SETUP_CODE_REJECTED, "", "", 0},
    {"token-rejected", SENTINEL_SETUP_TOKEN_REJECTED, "", "", 0},
};

static int64_t clock_ms(void *ctx);

/* app_sentinel_setup_fn: the selected state; a retry counts down from the first call. */
static bool setup_state(void *ctx, sentinel_setup_status_t *out)
{
    (void)ctx;
    if (backend.retry) {
        backend.setup.retry_at_ms += clock_ms(NULL);
        backend.retry = false;
    }
    *out = backend.setup;
    return true;
}

static bool parse_setup(const char *text)
{
    for (size_t i = 0; i < sizeof(SETUPS) / sizeof(SETUPS[0]); ++i) {
        if (strcmp(text, SETUPS[i].name) == 0) {
            backend.setup = (sentinel_setup_status_t) {
                .state = SETUPS[i].state, .retry_at_ms = SETUPS[i].retry_s * 1000LL
            };
            snprintf(backend.setup.detail, sizeof(backend.setup.detail), "%s", SETUPS[i].detail);
            snprintf(backend.setup.problem, sizeof(backend.setup.problem), "%s", SETUPS[i].problem);
            backend.retry = SETUPS[i].retry_s > 0;
            return true;
        }
    }
    return false;
}

static const char *env_or(const char *name, const char *fallback)
{
    const char *value = getenv(name);
    return value != NULL && value[0] != '\0' ? value : fallback;
}

static int64_t clock_ms(void *ctx)
{
    (void)ctx;
    return (int64_t)gsp_sim_bridge_time_ms();
}

static int64_t sim_clock(void)
{
    return clock_ms(NULL);
}

static void navigate(void *ctx, const app_sentinel_nav_t *nav)
{
    (void)ctx;
    static const char *const SCREENS[] = {
        [APP_SENTINEL_NAV_BACK] = "back", [APP_SENTINEL_NAV_HOME] = "home",
        [APP_SENTINEL_NAV_SYSTEMS] = "systems", [APP_SENTINEL_NAV_SYSTEM] = "system",
        [APP_SENTINEL_NAV_INCIDENTS] = "incidents", [APP_SENTINEL_NAV_READINESS] = "readiness",
        [APP_SENTINEL_NAV_SETTINGS] = "settings", [APP_SENTINEL_NAV_INCIDENT] = "incident",
        [APP_SENTINEL_NAV_PROFILE] = "profile",
    };
    /* The controller shows the screen; record it for the tester (tools/sim/capture.py). */
    const bool id = nav->screen == APP_SENTINEL_NAV_SYSTEM || nav->screen == APP_SENTINEL_NAV_INCIDENT ||
                    nav->screen == APP_SENTINEL_NAV_PROFILE;
    fprintf(stderr, "sentinel_backend: navigate %s%s%s\n", SCREENS[nav->screen], id ? " " : "", id ? nav->id : "");
}

static bool parse_link(const char *text, fixture_link_t *link, uint32_t *drop_after_ms)
{
    *drop_after_ms = 0;
    if (strcmp(text, "up") == 0) {
        *link = FIXTURE_LINK_UP;
        return true;
    }
    if (strcmp(text, "down") == 0) {
        *link = FIXTURE_LINK_DOWN;
        return true;
    }
    unsigned seconds = 0;
    char extra = 0;
    if (sscanf(text, "drop:%u%c", &seconds, &extra) == 1 && seconds <= 3600) {
        *link = FIXTURE_LINK_DROP;
        *drop_after_ms = seconds * 1000U;
        return true;
    }
    return false;
}

/* SENTINEL_ACK: ok, slow or fail:<status>. */
static bool parse_ack(const char *text, sim_ack_t *ack, int *status)
{
    *status = 0;
    if (strcmp(text, "ok") == 0 || strcmp(text, "slow") == 0) {
        *ack = text[0] == 'o' ? SIM_ACK_OK : SIM_ACK_SLOW;
        return true;
    }
    char extra = 0;
    if (sscanf(text, "fail:%d%c", status, &extra) == 1 && *status >= 0 && *status <= 599) {
        *ack = SIM_ACK_FAIL;
        return true;
    }
    return false;
}

esp_gsp_err_t gsp_bridge_app_init(esp_gsp_handle_t ui)
{
    const char *dir = env_or("SENTINEL_FIXTURES", SENTINEL_DEFAULT_FIXTURES);
    const char *link_text = env_or("SENTINEL_LINK", "up");
    const char *voice = env_or("SENTINEL_VOICE", "on");
    const char *voice_file = getenv("SENTINEL_VOICE_FIXTURE");
    const char *ack_text = env_or("SENTINEL_ACK", "ok");
    const char *speak = env_or("SENTINEL_SPEAK_S", "8");
    const char *setup = env_or("SENTINEL_SETUP", "configured");
    if (strcmp(voice, "on") != 0 && strcmp(voice, "off") != 0) {
        fprintf(stderr, "sentinel_backend: SENTINEL_VOICE must be on or off\n");
        return ESP_GSP_ERR_INVALID_ARG;
    }
    sim_ack_t ack;
    int ack_status;
    char *speak_end = NULL;
    const long speak_s = strtol(speak, &speak_end, 10);
    if (!parse_ack(ack_text, &ack, &ack_status) || speak_end == NULL || *speak_end != '\0' || speak_s < 0 ||
            speak_s > 3600) {
        fprintf(stderr, "sentinel_backend: SENTINEL_ACK or SENTINEL_SPEAK_S invalid (see platform_pc.c)\n");
        return ESP_GSP_ERR_INVALID_ARG;
    }
    if (!parse_setup(setup)) {
        fprintf(stderr, "sentinel_backend: unknown SENTINEL_SETUP %s (see platform_pc.c)\n", setup);
        return ESP_GSP_ERR_INVALID_ARG;
    }
    /* Only a configured board plays the fixtures; "paired" waits for its first answer. */
    const bool plays = strcmp(setup, "configured") == 0;
    fixture_link_t link;
    uint32_t drop_after_ms;
    if (!parse_link(link_text, &link, &drop_after_ms)) {
        fprintf(stderr, "sentinel_backend: SENTINEL_LINK must be up, down or drop:<seconds>\n");
        return ESP_GSP_ERR_INVALID_ARG;
    }
    const bool voice_on = strcmp(voice, "on") == 0;
    if (plays) {
        backend.source = fixture_source_create(dir, voice_file, link, drop_after_ms);
        backend.link = backend.source != NULL
                       ? sim_link_create(backend.source, sim_clock, voice_on, (uint32_t)speak_s * 1000U, ack, ack_status)
                       : NULL;
        if (backend.link == NULL) {
            fixture_source_destroy(backend.source);
            backend.source = NULL;
            return ESP_GSP_ERR_INVALID_ARG;
        }
    }
    fprintf(stderr, "sentinel_backend: fixtures %s, link %s, voice %s%s%s, setup %s\n", dir, link_text, voice,
            voice_file != NULL ? " from " : "", voice_file != NULL ? voice_file : "", setup);
    const app_sentinel_config_t config = {
        .clock = clock_ms,
        .source = backend.link != NULL ? sim_link_poll : NULL,
        .source_ctx = backend.link,
        .navigate = navigate,
        .setup = setup_state,
        .voice = backend.link != NULL ? sim_link_voice : NULL,
        .voice_ctx = backend.link,
        .act = backend.link != NULL ? sim_link_act : NULL,
        .act_ctx = backend.link,
        .voice_on = voice_on,
    };
    return app_sentinel_create(ui, &config, &backend.controller);
}

void gsp_bridge_app_deinit(esp_gsp_handle_t ui)
{
    (void)ui;
    app_sentinel_snapshot_t snapshot;
    if (app_sentinel_read(backend.controller, &snapshot) == ESP_GSP_OK) {
        fprintf(stderr, "sentinel_backend: conn=%d replies=%u failures=%u takeover=%d actions=%u view=%d scroll=%d "
                "pending=%u last_error=%d\n", (int)snapshot.conn, (unsigned)snapshot.replies,
                (unsigned)snapshot.failures, (int)snapshot.takeover, (unsigned)snapshot.actions,
                (int)snapshot.shown.view, (int)snapshot.scroll, (unsigned)snapshot.pending_updates,
                (int)snapshot.last_error);
    }
    /* The bridge calls deinit after poll exits; no callbacks can use the state. */
    const esp_gsp_err_t err = app_sentinel_destroy(&backend.controller);
    if (err != ESP_GSP_OK) {
        fprintf(stderr, "sentinel_backend: cleanup failed (%d)\n", err);
        return;
    }
    sim_link_destroy(backend.link);
    backend.link = NULL;
    fixture_source_destroy(backend.source);
    backend.source = NULL;
}

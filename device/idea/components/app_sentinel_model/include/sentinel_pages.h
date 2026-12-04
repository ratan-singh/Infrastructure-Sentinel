// SPDX-License-Identifier: Apache-2.0
#pragma once

#include <stdbool.h>
#include <stdint.h>

#include "sentinel_model.h"

#ifdef __cplusplus
extern "C" {
#endif

/* The console screens behind Home (Sentinel ADR-0022): navigation as main.lua's
 * set_view/back, and what each screen shows, derived from the model as plain values.
 * A port of sentinel_lab.lua (Systems, a host, a service), sentinel_ops.lua (Alerts,
 * an incident, Ready, a profile, More) and main.lua's chrome (title, strip, footer).
 * Texts are printable ASCII, already fitted to their place (fit/wrapped in
 * sentinel_base.lua); levels are Sentinel's and grey (NONE) unless the data is live.
 * Contracts: ../README.md#screens. */

/* Navigation ------------------------------------------------------------------------ */

/** Screens (main.lua views). */
typedef enum {
    SENTINEL_VIEW_HOME = 0,
    SENTINEL_VIEW_SYSTEMS,
    SENTINEL_VIEW_SYSTEM,    /**< A host or a service: kind and id. */
    SENTINEL_VIEW_INCIDENTS, /**< Alerts. */
    SENTINEL_VIEW_INCIDENT,  /**< One incident: id. */
    SENTINEL_VIEW_READINESS, /**< Ready. */
    SENTINEL_VIEW_PROFILE,   /**< One readiness profile: its name in id. */
    SENTINEL_VIEW_SETTINGS,  /**< More. */
    SENTINEL_VIEW_COUNT,
} sentinel_view_t;

/** The five tabs (TABS, TAB_OF). */
typedef enum {
    SENTINEL_TAB_HOME = 0,
    SENTINEL_TAB_SYSTEMS,
    SENTINEL_TAB_ALERTS,
    SENTINEL_TAB_READY,
    SENTINEL_TAB_MORE,
    SENTINEL_TAB_COUNT,
} sentinel_tab_t;

typedef struct {
    sentinel_view_t view;
    sentinel_target_kind_t kind; /**< SENTINEL_VIEW_SYSTEM: host or service. */
    char id[SENTINEL_ID_MAX];    /**< SYSTEM, INCIDENT: a safe id; PROFILE: a safe profile name. */
} sentinel_nav_t;

/** The document a screen shows (main.lua view_path), fetched when due. */
typedef struct {
    sentinel_doc_t doc;                 /**< SENTINEL_DOC_COUNT: none (More uses the summary). */
    char subject[SENTINEL_SUBJECT_MAX]; /**< "host/<id>", "service/<id>", an incident id, or "". */
} sentinel_want_t;

/** Start on Home. */
void sentinel_nav_init(sentinel_nav_t *nav);

/** Go to a screen; kind/id only for SYSTEM, INCIDENT and PROFILE (ids are checked). False, and
 * nothing changes, for a missing or unsafe id. Going to the screen already shown is allowed. */
bool sentinel_nav_go(sentinel_nav_t *nav, sentinel_view_t view, sentinel_target_kind_t kind, const char *id);

/** Back (main.lua back()): a detail to its list, a list to Home. False on Home (nothing changes:
 * the board's back leaves the app, which this native app cannot). */
bool sentinel_nav_back(sentinel_nav_t *nav);

/** The tab shown as selected. */
sentinel_tab_t sentinel_nav_tab(const sentinel_nav_t *nav);

/** The document the screen needs. */
void sentinel_nav_want(const sentinel_nav_t *nav, sentinel_want_t *out);

/** Same screen and selection? */
bool sentinel_nav_same(const sentinel_nav_t *a, const sentinel_nav_t *b);

/* Shared parts ---------------------------------------------------------------------- */

#define SENTINEL_MESSAGE_LINES 3 /**< message(): wrapped to the panel, at most 3 lines here. */

/** A panel with a message instead of the screen's data (Loading..., an error, nothing yet). */
typedef struct {
    bool visible;
    sentinel_level_t tone; /**< NONE = muted grey, WARN, CRIT. */
    uint8_t lines;
    char line[SENTINEL_MESSAGE_LINES][SENTINEL_TEXT_MAX];
} sentinel_message_t;

/** The strip under the title (main.lua strip()). */
typedef enum {
    SENTINEL_STRIP_PLAIN = 0, /**< card background, line border */
    SENTINEL_STRIP_WARN,
    SENTINEL_STRIP_CRIT,
    SENTINEL_STRIP_ALERT, /**< critical, not acknowledged */
} sentinel_strip_t;

/** Text colours of the strip. */
typedef enum {
    SENTINEL_TONE_MUTED = 0,
    SENTINEL_TONE_WARN_TEXT,
    SENTINEL_TONE_CRIT_TEXT,
    SENTINEL_TONE_ALERT_TEXT,
} sentinel_tone_t;

/** Everything around a screen: title, the line under it, the strip, the footer, tabs. */
typedef struct {
    char title[32];
    char sub[SENTINEL_TEXT_MAX];
    bool strip_visible; /**< Every screen but Home. */
    char strip[SENTINEL_TEXT_MAX];
    sentinel_strip_t strip_box;
    sentinel_tone_t strip_tone;
    sentinel_view_t strip_target; /**< Alerts while incidents are open, else Home. */
    char footer[SENTINEL_TEXT_MAX];
    sentinel_level_t footer_level; /**< NONE = faint, OK (a done notice), WARN, CRIT. */
    bool footer_muted;
    sentinel_tab_t tab;
} sentinel_chrome_view_t;

/** A gauge, a ring segment or a chip coloured by a level. */
typedef struct {
    char text[SENTINEL_TEXT_MAX];
    sentinel_level_t level;
} sentinel_chip_t;

/* Systems ------------------------------------------------------------------------ */

#define SENTINEL_SYSTEMS_ROWS 15 /**< Rows per list (list_panel). */

typedef struct {
    sentinel_level_t level; /**< The state's level (grey unless live): a problem colours the row. */
    char name[SENTINEL_TEXT_MAX];
    char sub[SENTINEL_TEXT_MAX];
    char right[24]; /**< When a host reported, or a service's word and latency. */
    sentinel_target_kind_t kind;
    char id[SENTINEL_ID_MAX];
} sentinel_system_row_t;

typedef struct {
    sentinel_message_t message;
    uint8_t hosts, services;
    char host_title[48];    /**< "HOSTS   6/7 HEALTHY" */
    char service_title[48]; /**< "SERVICES   11/11 UP" */
    sentinel_system_row_t host[SENTINEL_SYSTEMS_ROWS];
    sentinel_system_row_t service[SENTINEL_SYSTEMS_ROWS];
} sentinel_systems_view_t;

/* A host or a service ------------------------------------------------------------- */

#define SENTINEL_GAUGES 4
#define SENTINEL_REASONS 3
#define SENTINEL_FACT_ROWS 8
#define SENTINEL_SERIES_POINTS 30
#define SENTINEL_STRIP_CELLS 24
#define SENTINEL_OBSERVED_LINES 5
#define SENTINEL_JENKINS_LINES 12

typedef struct {
    bool has_value;
    uint8_t value; /**< 0..100 of the 270-degree arc. */
    char text[12];
    char label[8];
    char sub[SENTINEL_TEXT_MAX];
    sentinel_level_t level;
    bool has_limit;
    uint8_t limit; /**< "warns at N": the amber tick, 0..100. */
} sentinel_gauge_t;

typedef struct {
    bool metric;            /**< A percentage: bar and clear line; else one line of text. */
    sentinel_level_t level; /**< WARN or CRIT. */
    char name[24];          /**< Upper case ("SWAP"). */
    char value[16];         /**< "99.4%" */
    char clears[32];        /**< "clears below 95%" or "". */
    uint8_t value_pct;
    bool has_clear;
    uint8_t clear_pct;
    char text[SENTINEL_TEXT_MAX];
} sentinel_reason_t;

typedef struct {
    char name[SENTINEL_TEXT_MAX];
    char value[SENTINEL_TEXT_MAX];
    sentinel_level_t level; /**< Inventory rows: the dot and value colour (grey unless live). */
} sentinel_fact_row_t;

typedef struct {
    bool visible;
    bool host; /**< CPU and RAM; else latency. */
    bool has[2];
    uint8_t point[2][SENTINEL_SERIES_POINTS]; /**< 0..100 of the chart, resampled to its width. */
    char legend[2][SENTINEL_TEXT_MAX];
} sentinel_history_t;

typedef enum {
    SENTINEL_CELL_TRACK = 0, /**< No result (or unknown). */
    SENTINEL_CELL_OK,
    SENTINEL_CELL_WARN,
    SENTINEL_CELL_CRIT,
    SENTINEL_CELL_NONE, /**< A result, not live. */
} sentinel_cell_t;

typedef struct {
    sentinel_message_t message;
    bool doc;
    bool host;
    bool live;
    sentinel_chip_t state; /**< "CRITICAL  1 D 1 H" */
    char when[SENTINEL_TEXT_MAX];
    bool when_warn; /**< "not live: as of ..." */
    sentinel_gauge_t gauge[SENTINEL_GAUGES];
    uint8_t reasons;
    sentinel_reason_t reason[SENTINEL_REASONS];
    sentinel_history_t history;
    uint8_t rows;
    sentinel_fact_row_t row[SENTINEL_FACT_ROWS]; /**< INVENTORY AND KERNEL (hosts). */
    uint8_t facts;
    sentinel_fact_row_t fact[SENTINEL_FACT_ROWS];
    /* A service. */
    sentinel_chip_t word;  /**< UP, WARN, DOWN, NO DATA */
    char checked[SENTINEL_TEXT_MAX];
    char latency[16];
    char stats[SENTINEL_TEXT_MAX];
    char share[SENTINEL_TEXT_MAX];
    uint8_t cell[SENTINEL_STRIP_CELLS]; /**< sentinel_cell_t, oldest first. */
    uint8_t observed;
    char obs[SENTINEL_OBSERVED_LINES][SENTINEL_TEXT_MAX];
    uint8_t jenkins;
    char jenkins_line[SENTINEL_JENKINS_LINES][SENTINEL_TEXT_MAX];
} sentinel_system_view_t;

/* Alerts and an incident ------------------------------------------------------------ */

#define SENTINEL_OPEN_CARDS 15
#define SENTINEL_RESOLVED_ROWS 5
#define SENTINEL_TIMELINE 5
#define SENTINEL_FIX_LINES 3
#define SENTINEL_AI_LINES 6
#define SENTINEL_EVIDENCE_LINES 10

typedef struct {
    char id[SENTINEL_ID_MAX];
    sentinel_level_t level; /**< CRIT or WARN (grey unless live). */
    char title[SENTINEL_TEXT_MAX];
    char summary[SENTINEL_TEXT_MAX];
    char status[SENTINEL_TEXT_MAX];
    bool ack;
} sentinel_open_card_t;

typedef struct {
    char id[SENTINEL_ID_MAX];
    char title[SENTINEL_TEXT_MAX];
    char when[SENTINEL_TEXT_MAX];
    bool critical;
} sentinel_resolved_row_t;

typedef struct {
    sentinel_message_t message;
    uint8_t open, resolved;
    char open_title[24]; /**< "OPEN   2" */
    sentinel_open_card_t card[SENTINEL_OPEN_CARDS];
    sentinel_resolved_row_t row[SENTINEL_RESOLVED_ROWS];
} sentinel_incidents_view_t;

/** Timeline dots (incident timeline): what happened. */
typedef enum {
    SENTINEL_DOT_FAINT = 0,
    SENTINEL_DOT_ACCENT, /**< acknowledged */
    SENTINEL_DOT_CRIT,   /**< opened, escalated */
    SENTINEL_DOT_ICE,    /**< resolved */
} sentinel_dot_t;

typedef enum {
    SENTINEL_INCIDENT_NOTHING = 0,
    SENTINEL_INCIDENT_HOLD,      /**< HOLD TO ACKNOWLEDGE */
    SENTINEL_INCIDENT_NEED_LIVE, /**< "Acknowledging needs live data." */
    SENTINEL_INCIDENT_ACKED,     /**< ACKNOWLEDGED by ... */
} sentinel_incident_action_t;

typedef struct {
    sentinel_message_t message;
    bool doc;
    char id[SENTINEL_ID_MAX];
    bool metric;            /**< The 240-degree gauge (a percentage in the summary); else "!". */
    sentinel_level_t level; /**< Gauge colour: CRIT, WARN, or NONE (faint: resolved or not live). */
    uint8_t value_pct;
    char value[16];
    char name[24];
    bool has_clear;
    uint8_t clear_pct;
    char clears[24]; /**< "CLEARS < 95" */
    sentinel_chip_t chip;
    uint8_t title_lines;
    char title[2][SENTINEL_TEXT_MAX];
    bool title_level; /**< Active: the title in its level's colour, else the normal text colour. */
    char sub[SENTINEL_TEXT_MAX];
    char ack[SENTINEL_TEXT_MAX];
    bool ack_warn;
    uint8_t timeline;
    struct {
        char what[SENTINEL_TEXT_MAX];
        char when[24];
        uint8_t dot; /**< sentinel_dot_t */
    } event[SENTINEL_TIMELINE];
    uint8_t fix_lines;
    char fix[SENTINEL_FIX_LINES][SENTINEL_TEXT_MAX];
    bool ai;
    char ai_head[SENTINEL_TEXT_MAX];
    uint8_t ai_lines;
    char ai_line[SENTINEL_AI_LINES][SENTINEL_TEXT_MAX];
    uint8_t action; /**< sentinel_incident_action_t */
    char acked_by[SENTINEL_TEXT_MAX];
    uint8_t evidence_lines;
    char evidence[SENTINEL_EVIDENCE_LINES][SENTINEL_TEXT_MAX];
} sentinel_incident_view_t;

/* Ready and a profile ----------------------------------------------------------------- */

#define SENTINEL_PROFILE_ROWS 8
#define SENTINEL_SEGMENTS 14
#define SENTINEL_REQUIREMENTS 14
#define SENTINEL_PROFILE_NAME_MAX 25 /**< safe_name: 24 characters. */

typedef struct {
    char name[SENTINEL_PROFILE_NAME_MAX];
    sentinel_level_t level; /**< The verdict's level (grey unless live). */
    char verdict[24];
    char title[SENTINEL_TEXT_MAX];
    char sub[SENTINEL_TEXT_MAX];
    char count[8];
    uint8_t segments;
    uint8_t seg[SENTINEL_SEGMENTS]; /**< sentinel_level_t per requirement, failures first. */
} sentinel_profile_row_t;

typedef struct {
    sentinel_message_t message;
    char section[48];
    bool section_warn;
    uint8_t rows;
    sentinel_profile_row_t row[SENTINEL_PROFILE_ROWS];
} sentinel_readiness_view_t;

typedef struct {
    sentinel_level_t level;
    uint8_t lines;
    char text[2][SENTINEL_TEXT_MAX];
    uint8_t fix_lines;
    char fix[2][SENTINEL_TEXT_MAX];
} sentinel_requirement_t;

typedef struct {
    sentinel_message_t message;
    bool doc;
    char name[SENTINEL_PROFILE_NAME_MAX];
    uint8_t segments;
    uint8_t seg[SENTINEL_SEGMENTS];
    char count[12];   /**< "3/4" passed */
    sentinel_chip_t short_word; /**< PASS (OK), CHECK (WARN/CRIT), NOT LIVE (NONE) */
    sentinel_chip_t verdict;
    uint8_t title_lines;
    char title[2][SENTINEL_TEXT_MAX];
    char when[SENTINEL_TEXT_MAX];
    bool when_warn;
    uint8_t requirements;
    sentinel_requirement_t req[SENTINEL_REQUIREMENTS];
    bool recheck; /**< HOLD TO RE-CHECK NOW (live data only). */
} sentinel_profile_view_t;

/* More --------------------------------------------------------------------------- */

#define SENTINEL_PROBLEM_LINES 3

typedef struct {
    char voice_state[SENTINEL_TEXT_MAX]; /**< "On - listening" */
    bool voice_strong;                   /**< In the accent text colour (listening or speaking). */
    bool voice_on;
    uint8_t volume; /**< 60, 80 or 100 */
    char voice_detail[SENTINEL_TEXT_MAX];
    bool voice_detail_warn;
    sentinel_chip_t conn;  /**< LIVE (OK), STALE / NO DATA (WARN), WAITING (NONE) */
    bool poll_visible;
    uint16_t poll_deg;     /**< The poll ring: time since the last summary, of one interval, 0..360. */
    char secs[12];         /**< "14s" */
    char conn_detail[SENTINEL_TEXT_MAX];
    uint8_t problem_lines; /**< LAST PROBLEM: the summary's last failure, wrapped. */
    char problem[SENTINEL_PROBLEM_LINES][SENTINEL_TEXT_MAX];
    char server[SENTINEL_TEXT_MAX];
    bool server_set;
    char about[SENTINEL_TEXT_MAX]; /**< "BOARD lab-board - CONSOLE v1.0.0" (sentinel_version.h) */
} sentinel_settings_view_t;

/* Derivations ------------------------------------------------------------------------ */

void sentinel_model_chrome(const sentinel_model_t *model, const sentinel_nav_t *nav, int64_t now_ms,
                           sentinel_chrome_view_t *out);
void sentinel_model_systems(const sentinel_model_t *model, int64_t now_ms, sentinel_systems_view_t *out);
void sentinel_model_system(const sentinel_model_t *model, const sentinel_nav_t *nav, int64_t now_ms,
                           sentinel_system_view_t *out);
void sentinel_model_incidents(const sentinel_model_t *model, int64_t now_ms, sentinel_incidents_view_t *out);
void sentinel_model_incident(const sentinel_model_t *model, const sentinel_nav_t *nav, int64_t now_ms,
                             sentinel_incident_view_t *out);
void sentinel_model_readiness(const sentinel_model_t *model, int64_t now_ms, sentinel_readiness_view_t *out);
void sentinel_model_profile(const sentinel_model_t *model, const sentinel_nav_t *nav, int64_t now_ms,
                            sentinel_profile_view_t *out);
void sentinel_model_settings(const sentinel_model_t *model, int64_t now_ms, sentinel_settings_view_t *out);

/** A metric in an incident or reason text (parse_metric): "swap 99.4% (expected < 95% to clear)"
 * gives value "99.4", clear "95" and name "swap". False without a percentage. Outputs are
 * NUL-terminated and may be NULL. */
bool sentinel_parse_metric(const char *text, char *value, size_t value_size, double *value_num,
                           char *clear, size_t clear_size, double *clear_num, char *name, size_t name_size);

/** Wrap text to width characters per line (wrapped()): at most max_lines lines, the last ending in
 * " ..." when cut; returns the number of lines (at least 1). */
uint8_t sentinel_wrap(const char *text, size_t width, uint8_t max_lines, char lines[][SENTINEL_TEXT_MAX]);

#ifdef __cplusplus
}
#endif

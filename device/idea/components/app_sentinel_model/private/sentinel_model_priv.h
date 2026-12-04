// SPDX-License-Identifier: Apache-2.0
#pragma once

/* Private to app_sentinel_model: the parsed state shared by the parser
 * (sentinel_model.c) and the Home derivation (sentinel_home.c). */

#include "sentinel_model.h"
#include "sentinel_pages.h"
#include "sentinel_voice.h"

#define SENTINEL_NAME_MAX 65     /* Stored system name; the view cuts it to fit. */
#define SENTINEL_LINE_MAX 129    /* Stored reason line; the view cuts it to fit. */
#define SENTINEL_PROBLEM_MAX 96  /* Why the last request failed. */
#define SENTINEL_INCIDENT_LIST 4 /* Incidents carried by the summary. */
#define SENTINEL_READINESS_LIST 4

typedef enum {
    SENTINEL_STATE_UNKNOWN = 0,
    SENTINEL_STATE_HEALTHY,
    SENTINEL_STATE_DEGRADED,
    SENTINEL_STATE_CRITICAL,
    SENTINEL_STATE_OFFLINE,
} sentinel_state_t;

typedef struct {
    bool present; /* The server sent this group (omitted when unreadable). */
    uint16_t total, healthy, degraded, critical, offline, unknown;
} sentinel_counts_t;

typedef struct {
    bool present;
    uint16_t active, critical, unacked;
    uint16_t critical_unacked; /* Among the listed (at most 4) incidents. */
} sentinel_incidents_t;

typedef struct {
    bool present;
    uint16_t total, ready, warnings, not_ready, unknown;
} sentinel_ready_counts_t;

typedef struct {
    sentinel_counts_t hosts, services;
    sentinel_incidents_t incidents;
    uint8_t readiness_count; /* Profiles listed (at most 4). */
    uint8_t readiness_ready; /* Of those, verdict READY. */
    sentinel_ready_counts_t ready;
    uint32_t poll_s, stale_s;
} sentinel_summary_t;

typedef struct {
    bool is_host;
    sentinel_state_t state;
    bool healthy; /* The raw state was exactly "HEALTHY". */
} sentinel_ring_item_t;

typedef struct {
    sentinel_ring_item_t hosts[SENTINEL_RING_MAX];
    sentinel_ring_item_t services[SENTINEL_RING_MAX];
    uint8_t host_count, service_count;
    bool has_worst; /* First listed system that is not HEALTHY. */
    bool worst_is_host;
    sentinel_state_t worst_state;
    bool worst_has_line;
    char worst_id[SENTINEL_ID_MAX];
    char worst_name[SENTINEL_NAME_MAX];
    char worst_line[SENTINEL_LINE_MAX];
} sentinel_systems_t;

/* A document: last good copy and the last failure (main.lua app.docs[path]). */
typedef struct {
    bool has_doc;
    int64_t at_ms; /* When the last good copy arrived. */
    bool has_error;
    char error[SENTINEL_PROBLEM_MAX];
    char subject[SENTINEL_SUBJECT_MAX]; /* Per-item documents: what the copy is about. */
} sentinel_doc_state_t;

/* The screens' documents (sentinel_docs.c), each bounded as the server bounds it. */
#define SENTINEL_LIST_MAX 30 /* GET /device/systems: at most 30 items. */

typedef struct {
    bool is_host;
    sentinel_state_t state;
    char id[SENTINEL_ID_MAX];
    char name[48];
    char line[72];
    char seen[24];
    bool has_lat;
    long lat;
} sentinel_system_item_t;

typedef struct {
    uint8_t count;
    sentinel_system_item_t item[SENTINEL_LIST_MAX];
} sentinel_system_list_t;

typedef struct {
    bool has_value;
    double value;
    char k[8];
    char t[16];
    char s[32];
    sentinel_level_t l;
} sentinel_tile_t;

enum { SENTINEL_SERIES_CPU = 0, SENTINEL_SERIES_MEM, SENTINEL_SERIES_LAT, SENTINEL_SERIES_COUNT };

typedef struct {
    bool is_host;
    char id[SENTINEL_ID_MAX];
    char name[48];
    sentinel_state_t state;
    char sub[64];
    bool has_since;
    char since[32];
    uint8_t tiles;
    sentinel_tile_t tile[SENTINEL_GAUGES];
    uint8_t reasons;
    struct {
        char t[104];
        sentinel_level_t l;
    } reason[SENTINEL_REASONS];
    uint8_t rows;
    struct {
        char t[40];
        char v[40];
        sentinel_level_t l;
    } row[SENTINEL_FACT_ROWS];
    uint8_t facts;
    struct {
        char k[24];
        char v[64];
    } fact[SENTINEL_FACT_ROWS];
    uint8_t series_n[SENTINEL_SERIES_COUNT];
    int32_t series[SENTINEL_SERIES_COUNT][SENTINEL_SERIES_POINTS];
    /* A service. */
    bool has_lat, has_avg, has_max, has_pct;
    long lat, avg, max, pct, runs;
    char strip[SENTINEL_STRIP_CELLS + 1];
    char obs[144];
    char exp[104];
    bool has_seen;
    char seen[24];
    bool jenkins;
    uint8_t lines;
    char line[SENTINEL_JENKINS_LINES][104];
} sentinel_system_doc_t;

#define SENTINEL_INCIDENT_ITEMS 20 /* 15 open, then 5 recent. */
#define SENTINEL_INCIDENT_LINES 24 /* incident_parts reads at most 24 lines. */

typedef struct {
    char id[SENTINEL_ID_MAX];
    char title[64];
    bool critical;
    bool active;
    bool ack;
    char when[48];
    char summary[104];
} sentinel_incident_item_t;

typedef struct {
    uint8_t count;
    sentinel_incident_item_t item[SENTINEL_INCIDENT_ITEMS];
} sentinel_incident_list_t;

typedef struct {
    char id[SENTINEL_ID_MAX];
    char title[64];
    bool critical;
    bool active;
    char summary[168];
    bool can_ack;
    char when[48];
    bool has_ack_by;
    char ack_by[48];
    bool has_ai;
    bool ai_older;
    char ai_t[248];
    char ai_when[32];
    uint8_t lines;
    char line[SENTINEL_INCIDENT_LINES][164];
} sentinel_incident_doc_t;

typedef enum {
    SENTINEL_VERDICT_UNKNOWN = 0,
    SENTINEL_VERDICT_READY,
    SENTINEL_VERDICT_WARNINGS,
    SENTINEL_VERDICT_NOT_READY,
} sentinel_verdict_t;

typedef struct {
    char name[SENTINEL_PROFILE_NAME_MAX]; /* safe_name: the key, and the re-check path. */
    char title[64];
    bool has_verdict;
    sentinel_verdict_t verdict;
    char when[32];
    bool has_counts;
    long pass, warn, fail, unknown;
    uint8_t lines;
    struct {
        sentinel_level_t level; /* STATE_LEVEL of its state (PASS ok, WARN warn, FAIL crit). */
        char text[96];
        bool has_fix;
        char fix[112];
    } line[SENTINEL_REQUIREMENTS];
} sentinel_profile_doc_t;

typedef struct {
    uint8_t count;
    sentinel_profile_doc_t item[SENTINEL_PROFILE_ROWS];
} sentinel_profile_list_t;

struct sentinel_model {
    sentinel_setup_status_t setup; /* Cleaned copy of the link's status. */

    bool has_summary;
    sentinel_summary_t summary; /* Last good summary. */
    int64_t last_ok_ms;         /* When it arrived. */
    bool has_error;
    char last_error[SENTINEL_PROBLEM_MAX]; /* Why the latest summary attempt failed. */
    uint32_t poll_ms, stale_ms;

    sentinel_doc_state_t systems_state;
    sentinel_systems_t systems;
    sentinel_system_list_t system_list; /* The same list, for the Systems screen. */

    /* The screens' documents: the latest of each (one item at a time). */
    sentinel_doc_state_t system_state, incidents_state, incident_state, readiness_state, recheck_state;
    sentinel_system_doc_t system;
    sentinel_incident_list_t incidents;
    sentinel_incident_doc_t incident;
    sentinel_profile_list_t readiness;
    sentinel_profile_doc_t recheck; /* A re-check's answer (newer than the list until it is fetched again). */

    bool voice_heard; /* Sentinel answered a voice request at voice_heard_ms. */
    int64_t voice_heard_ms;
    sentinel_voice_status_t voice; /* Cleaned copy of the voice state (on, speaking, alerts). */
    char dismissed[SENTINEL_VOICE_KEY_MAX]; /* The takeover's batch dismissed with Later (or by a tap). */

    /* A footer notice (main.lua set_notice) and the action in flight (hold to acknowledge). */
    char notice[SENTINEL_TEXT_MAX];
    sentinel_level_t notice_level;
    bool notice_muted;
    int64_t notice_until_ms;
    bool action_busy;
    bool action_recheck; /* The action under way is a re-check (else acknowledge). */
};

/* Text helpers (sentinel_text.c), ports of sentinel_base.lua. */

/* Copy src (len bytes, or up to NUL when len is SIZE_MAX) as printable ASCII:
 * other bytes become '?'; text longer than limit ends in "...". */
void sentinel_clean_text(char *dst, size_t dst_size, const char *src, size_t len, size_t limit);

/* Cut to width characters with "..." (one_line). */
void sentinel_one_line(char *text, size_t width);

/* "12 s", "3 min", "2 h" for an age in ms. */
void sentinel_age_text(char *dst, size_t dst_size, int64_t age_ms);

/* Characters that fit px in a font role (CHAR_W in sentinel_base.lua). */
size_t sentinel_chars(unsigned px, unsigned char_w_tenths);

/* Character widths in tenths of a pixel, per font role. */
#define SENTINEL_CHAR_W_XS 70
#define SENTINEL_CHAR_W_LBL 80
#define SENTINEL_CHAR_W_SM 76
#define SENTINEL_CHAR_W_MD 86
#define SENTINEL_CHAR_W_NM 100
#define SENTINEL_CHAR_W_H 130
#define SENTINEL_CHAR_W_N 170
#define SENTINEL_CHAR_W_NL 230

/* fit(value, px, role): clean, then one line of chars(px, role). */
void sentinel_fit(char *dst, size_t dst_size, const char *text, unsigned px, unsigned char_w_tenths);

/* Upper case in place (ASCII). */
void sentinel_upper(char *text);

/* Why a request failed, in the board's words (http_problem in sentinel_base.lua). */
void sentinel_http_problem(char *dst, size_t dst_size, int status, const char *error);

/* Is the summary live at now_ms (sentinel_home.c)? */
bool sentinel_model_live(const sentinel_model_t *model, int64_t now_ms);

/* Connection state at now_ms (main.lua connection_state; SETUP while the guide is shown). */
sentinel_conn_t sentinel_model_conn(const sentinel_model_t *model, int64_t now_ms);

/* Is a document fresh (doc_live): fetched within the stale window, and the summary live? */
bool sentinel_doc_live(const sentinel_model_t *model, const sentinel_doc_state_t *state, int64_t now_ms);

/* The footer for a screen whose document is state (NULL: none), notices included. */
void sentinel_model_footer(const sentinel_model_t *model, const sentinel_doc_state_t *state, int64_t now_ms,
                           char *text, size_t size, sentinel_level_t *level, bool *muted);

/* Level of a server state, grey unless live (state_level). */
sentinel_level_t sentinel_state_level(sentinel_state_t state, bool live);

/* Is VOICE ALERTS listening (Sentinel answered within two stale windows)? */
bool sentinel_voice_listening(const sentinel_model_t *model, int64_t now_ms);

/* The screens' documents (sentinel_docs.c): apply one; true for fresh data. */
bool sentinel_docs_apply(sentinel_model_t *model, const sentinel_reply_t *reply, int64_t now_ms);

/* The systems list's items for the Systems screen, from a parsed reply. */
struct cJSON;
void sentinel_docs_system_list(const struct cJSON *root, sentinel_system_list_t *out);

/* Parse a reply as a v1 JSON object (parse_doc), shared with sentinel_docs.c. */
struct cJSON;
struct cJSON *sentinel_parse_doc(const sentinel_reply_t *reply, char *problem);

/* safe_id, safe_name (sentinel_base.lua). */
bool sentinel_safe_id(const char *id);
void sentinel_safe_name(char *dst, size_t dst_size, const char *value);

/* Setup guide (sentinel_setup.c). */

/* Is the setup guide shown instead of Sentinel's data? Wi-Fi trouble after data
 * arrived is not: the data then goes stale like any other lost link. */
bool sentinel_setup_shown(const sentinel_model_t *model);

/* Fill the guide, chip and footer of out for the current setup state at now_ms. */
void sentinel_setup_view(const sentinel_model_t *model, int64_t now_ms, sentinel_home_view_t *out);

/* While the guide is shown: its chip (the strip says it on the other screens). */
bool sentinel_setup_chip(const sentinel_model_t *model, const char **text, sentinel_level_t *level);

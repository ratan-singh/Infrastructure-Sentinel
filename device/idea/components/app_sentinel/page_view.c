// SPDX-License-Identifier: Apache-2.0
/* Binds the screens behind Home to the page layer of the generated scene: a port of the
 * builds and binders of sentinel_lab.lua and sentinel_ops.lua and of main.lua's chrome
 * (what to colour how, where each panel sits in the column). Every screen is authored
 * once (ui/gen_pages.py) with as many slots as its document can fill; this file shows
 * the slots in use, places the column's blocks like the Lua flex column (10 px apart,
 * as the approved renders), and sends only differences. */

#include <stdlib.h>
#include <string.h>

#include "page_scene.h"
#include "page_view.h"
#include "sentinel_palette.h"

#define COUNT(a) (sizeof(a) / sizeof((a)[0]))
#define SECTION_H10 196 /* A section label in the column: the render's 14 px line height (19.6 px). */
#define MD_LINE 23      /* LINE_H.md: the Lua card heights stack md lines at 23 px. */

typedef enum { K_INT, K_RGB, K_BOOL, K_TEXT, K_SERIES } kind_t;

typedef struct {
    uint8_t kind;   /* kind_t */
    bool care;      /* false: hidden, any value will do */
    bool known;     /* have is what the scene shows */
    uint16_t group; /* sent together within one flush */
    int32_t want;   /* value, or the hash of the wanted text/series */
    int32_t have;
    const void *data; /* K_TEXT: the wanted text; K_SERIES: the wanted points */
    union {
        page_int_fn i;
        page_rgb_fn rgb;
        page_bool_fn b;
        page_text_fn t;
        page_series_fn s;
    } set;
} pprop_t;

/* First prop of each element (and of each screen's range). */
typedef struct {
    uint16_t first, end;
    uint16_t blocks; /* y and visibility per block */
} range_t;

struct page_view {
    esp_gsp_handle_t ui;
    pprop_t *prop;
    size_t count, cap;
    uint16_t group;
    bool overflow;
    int32_t scroll; /* What the scene's column offset is; -1 = unknown. */

    /* Chrome. */
    uint16_t heading, layers, tabs, strip_text, strip_fill, strip_line, screens; /* tabs: 5 props each */
    uint16_t msg_block, msg_card, msg_line;
    range_t range[PAGE_COUNT];

    struct {
        uint16_t sec[2], card[2], vis[2], bg[2], ring[2], name[2], sub[2], right[2];
    } sy;
    struct {
        uint16_t chip, chip_fill, chip_line, when, gauge, gauge_value, reason, reason_line, reason_name, reason_value,
                 reason_clears, reason_text, charts, series, legend, rows_card, row_vis, row_dot, row_name,
                 row_value, facts_card, facts_title, fact_vis, fact, word, lat, svc_text, share, cell, obs_card,
                 obs_line, jen_card, jen_line;
    } sd;
    struct {
        uint16_t osec, style, title, summary, status, rcard, rvis, rtext;
    } al;
    struct {
        uint16_t gauge_vis, gauge, ink, value, bang, text, chip, chip_fill, chip_line, title, ack, tl_card,
                 event_vis, event_dot, event, fix_card, fix_line, ai_card, ai_line, ai_head, ev_card, ev_line, by;
    } in;
    struct {
        uint16_t sec, segs, line, verdict, text;
    } rd;
    struct {
        uint16_t segs, count, shortw, verdict, title, when, req_card, req_vis, req_y, req_ring, req_text, req_fix;
    } pf;
    struct {
        uint16_t voice_state, sw, sw_fill, sw_line, volume, volume_line, voice_detail, conn_line, poll_ink, poll,
                 conn_text, conn_state, prob_card, prob_line, server, about;
    } mo;
};

/* Building ---------------------------------------------------------------------------- */

static uint32_t hash_text(const char *text)
{
    uint32_t h = 2166136261u; /* FNV-1a */
    for (; *text != '\0'; ++text) {
        h = (h ^ (uint8_t) * text) * 16777619u;
    }
    return h;
}

static uint32_t hash_points(const uint8_t *points)
{
    uint32_t h = 2166136261u;
    for (size_t i = 0; i < SENTINEL_SERIES_POINTS; ++i) {
        h = (h ^ points[i]) * 16777619u;
    }
    return h;
}

static uint16_t next_group(page_view_t *v)
{
    return ++v->group;
}

/* Add a prop; known with have = shown, the scene's authored value (AUTHORED DEFAULTS). */
static uint16_t add(page_view_t *v, kind_t kind, const void *fn, bool known, int32_t shown)
{
    if (v->count >= v->cap) {
        v->overflow = true;
        return (uint16_t)v->cap; /* The spare last entry absorbs writes. */
    }
    pprop_t *p = &v->prop[v->count];
    *p = (pprop_t) {
        .kind = (uint8_t)kind, .known = known, .have = shown, .group = v->group
    };
    switch (kind) {
    case K_INT:
        p->set.i = (page_int_fn)fn;
        break;
    case K_RGB:
        p->set.rgb = (page_rgb_fn)fn;
        break;
    case K_BOOL:
        p->set.b = (page_bool_fn)fn;
        break;
    case K_TEXT:
        p->set.t = (page_text_fn)fn;
        p->known = true; /* Authored empty. */
        p->have = (int32_t)hash_text("");
        break;
    default:
        p->set.s = (page_series_fn)fn;
        break;
    }
    return (uint16_t)v->count++;
}

/* A table of n setters of one kind; returns the first prop. */
static uint16_t add_n(page_view_t *v, kind_t kind, const void *const *fns, size_t n, bool known, int32_t shown)
{
    const uint16_t first = (uint16_t)v->count;
    for (size_t i = 0; i < n; ++i) {
        add(v, kind, fns[i], known, shown);
    }
    return first;
}

#define TEXTS(v, table) add_n((v), K_TEXT, (const void *const *)(table), sizeof(table) / sizeof(page_text_fn), true, 0)
#define BOOLS(v, table, shown) \
    add_n((v), K_BOOL, (const void *const *)(table), sizeof(table) / sizeof(page_bool_fn), true, (shown))
#define INTS(v, table, shown) \
    add_n((v), K_INT, (const void *const *)(table), sizeof(table) / sizeof(page_int_fn), true, (shown))
#define RGBS(v, table) add_n((v), K_RGB, (const void *const *)(table), sizeof(table) / sizeof(page_rgb_fn), false, 0)

static uint16_t add_blocks(page_view_t *v, const page_block_t *blocks, size_t n)
{
    const uint16_t first = (uint16_t)v->count;
    for (size_t i = 0; i < n; ++i) {
        next_group(v);
        add(v, K_INT, (const void *)blocks[i].y, true, 0);
        add(v, K_BOOL, (const void *)blocks[i].visible, true, 0);
    }
    return first;
}

static uint16_t add_rings(page_view_t *v, const page_ring_t *rings, size_t n)
{
    const uint16_t first = (uint16_t)v->count;
    for (size_t i = 0; i < n; ++i) {
        for (size_t k = 0; k < 4; ++k) {
            add(v, K_BOOL, (const void *)rings[i].look[k], true, false);
        }
    }
    return first;
}

static uint16_t add_segs(page_view_t *v, const page_seg_t *segs, size_t n)
{
    const uint16_t first = (uint16_t)v->count;
    for (size_t i = 0; i < n; ++i) {
        add(v, K_INT, (const void *)segs[i].start, true, 0);
        add(v, K_INT, (const void *)segs[i].value, true, 0);
        add(v, K_RGB, (const void *)segs[i].colour, false, 0);
    }
    return first;
}

static void build_chrome(page_view_t *v)
{
    next_group(v);
    v->heading = TEXTS(v, CH_HEADING);
    next_group(v);
    v->layers = add(v, K_BOOL, (const void *)CH_LAYERS[0], true, true);
    add(v, K_BOOL, (const void *)CH_LAYERS[1], true, false);
    v->tabs = (uint16_t)v->count;
    for (size_t t = 0; t < SENTINEL_TAB_COUNT; ++t) {
        next_group(v); /* A tab's colours change together. */
        add(v, K_RGB, (const void *)CH_TAB_FILL[t], true, (int32_t)(t == 0 ? SENTINEL_C_ACCENT_BG : SENTINEL_C_CARD));
        add(v, K_BOOL, (const void *)CH_TAB_LINE[t][0], true, t == 0);
        add(v, K_BOOL, (const void *)CH_TAB_LINE[t][1], true, t != 0);
        add(v, K_RGB, (const void *)CH_TAB_INK[t][0], true, (int32_t)(t == 0 ? SENTINEL_C_ACCENT_TEXT : SENTINEL_C_STEEL));
        add(v, K_RGB, (const void *)CH_TAB_INK[t][1], true, (int32_t)(t == 0 ? SENTINEL_C_ACCENT_TEXT : SENTINEL_C_STEEL));
    }
    next_group(v);
    v->strip_text = TEXTS(v, PG_STRIP);
    v->strip_fill = RGBS(v, PG_STRIP_FILL);
    v->strip_line = BOOLS(v, PG_STRIP_LINE, false);
    v->prop[v->strip_line].have = true; /* The plain border is authored shown. */
    next_group(v);
    v->screens = BOOLS(v, PG_SCREEN_VIS, false);
    next_group(v);
    v->msg_block = add_blocks(v, PG_MSG_BLOCK, COUNT(PG_MSG_BLOCK));
    next_group(v);
    v->msg_card = INTS(v, PG_MSG_CARD, -PG_MSG_MAXH);
    v->msg_line = TEXTS(v, PG_MSG_LINE);
}

static void build_systems(page_view_t *v)
{
    range_t *r = &v->range[PAGE_SYSTEMS];
    r->first = (uint16_t)v->count;
    r->blocks = add_blocks(v, SY_BLOCKS, COUNT(SY_BLOCKS));
    const struct {
        const page_text_fn *sec;
        const page_int_fn *card;
        const page_bool_fn *vis;
        const page_rgb_fn *bg;
        const page_ring_t *ring;
        const page_text_fn(*name)[PAL_EMPH_COUNT];
        const page_text_fn(*sub)[PAL_SUB_COUNT];
        const page_text_fn(*right)[PAL_RIGHT_COUNT];
    } LISTS[2] = {
        {SY_HSEC, SY_HPANEL_CARD, SY_HROW_VIS, SY_HROW_BG, SY_HROW_RING, SY_HROW_NAME, SY_HROW_SUB, SY_HROW_RIGHT},
        {SY_SSEC, SY_SPANEL_CARD, SY_SROW_VIS, SY_SROW_BG, SY_SROW_RING, SY_SROW_NAME, SY_SROW_SUB, SY_SROW_RIGHT},
    };
    for (size_t k = 0; k < 2; ++k) {
        next_group(v);
        v->sy.sec[k] = add(v, K_TEXT, (const void *)LISTS[k].sec[0], true, 0);
        v->sy.card[k] = add(v, K_INT, (const void *)LISTS[k].card[0], true, -SY_PANEL_MAXH);
        v->sy.vis[k] = (uint16_t)v->count;
        v->sy.bg[k] = (uint16_t)(v->count + SENTINEL_SYSTEMS_ROWS);
        v->sy.ring[k] = (uint16_t)(v->count + 2 * SENTINEL_SYSTEMS_ROWS);
        v->sy.name[k] = (uint16_t)(v->count + 6 * SENTINEL_SYSTEMS_ROWS);
        v->sy.sub[k] = (uint16_t)(v->count + 9 * SENTINEL_SYSTEMS_ROWS);
        v->sy.right[k] = (uint16_t)(v->count + 12 * SENTINEL_SYSTEMS_ROWS);
        add_n(v, K_BOOL, (const void *const *)LISTS[k].vis, SENTINEL_SYSTEMS_ROWS, true, false);
        add_n(v, K_RGB, (const void *const *)LISTS[k].bg, SENTINEL_SYSTEMS_ROWS, true, (int32_t)SENTINEL_C_CARD);
        add_rings(v, LISTS[k].ring, SENTINEL_SYSTEMS_ROWS);
        for (size_t i = 0; i < SENTINEL_SYSTEMS_ROWS; ++i) {
            add_n(v, K_TEXT, (const void *const *)LISTS[k].name[i], PAL_EMPH_COUNT, true, 0);
        }
        for (size_t i = 0; i < SENTINEL_SYSTEMS_ROWS; ++i) {
            add_n(v, K_TEXT, (const void *const *)LISTS[k].sub[i], PAL_SUB_COUNT, true, 0);
        }
        for (size_t i = 0; i < SENTINEL_SYSTEMS_ROWS; ++i) {
            add_n(v, K_TEXT, (const void *const *)LISTS[k].right[i], PAL_RIGHT_COUNT, true, 0);
        }
    }
    r->end = (uint16_t)v->count;
}

static void build_system(page_view_t *v)
{
    range_t *r = &v->range[PAGE_SYSTEM];
    r->first = (uint16_t)v->count;
    r->blocks = add_blocks(v, SD_BLOCKS, COUNT(SD_BLOCKS));
    next_group(v);
    v->sd.chip = TEXTS(v, SD_CHIP);
    v->sd.chip_fill = RGBS(v, SD_CHIP_FILL);
    v->sd.chip_line = BOOLS(v, SD_CHIP_LINE, false);
    v->prop[v->sd.chip_line + PAL_CHIP_NONE].have = true;
    v->sd.when = TEXTS(v, SD_WHEN);
    v->sd.gauge = (uint16_t)v->count;
    for (size_t i = 0; i < SENTINEL_GAUGES; ++i) {
        next_group(v);
        const page_gauge_t *g = &SD_GAUGE[i];
        add(v, K_INT, (const void *)g->value, true, 0);
        add(v, K_RGB, (const void *)g->colour, false, 0);
        add(v, K_INT, (const void *)g->tick_value, true, 0);
        add(v, K_INT, (const void *)g->tick_start, true, 225);
        add(v, K_TEXT, (const void *)g->label, true, 0);
        add(v, K_TEXT, (const void *)g->sub, true, 0);
    }
    next_group(v);
    v->sd.gauge_value = TEXTS(v, SD_GAUGE_VALUE);
    v->sd.reason = (uint16_t)v->count;
    for (size_t k = 0; k < SENTINEL_REASONS; ++k) {
        next_group(v);
        const page_reason_t *re = &SD_REASON[k];
        add(v, K_BOOL, (const void *)re->metric, true, false);
        add(v, K_BOOL, (const void *)re->text, true, false);
        add(v, K_RGB, (const void *)re->metric_fill, false, 0);
        add(v, K_RGB, (const void *)re->text_fill, false, 0);
        add(v, K_INT, (const void *)re->bar_x, true, -SD_BAR_W);
        add(v, K_RGB, (const void *)re->bar_colour, false, 0);
        add(v, K_INT, (const void *)re->mark_x, true, 141);
        add(v, K_BOOL, (const void *)re->mark, true, false);
    }
    v->sd.reason_line = BOOLS(v, SD_REASON_LINE, false);
    for (size_t k = 0; k < SENTINEL_REASONS; ++k) { /* Authored: the crit border shown. */
        v->prop[v->sd.reason_line + k * 6 + 2].have = true;
        v->prop[v->sd.reason_line + k * 6 + 5].have = true;
    }
    v->sd.reason_name = TEXTS(v, SD_REASON_NAME);
    v->sd.reason_value = TEXTS(v, SD_REASON_VALUE);
    v->sd.reason_clears = TEXTS(v, SD_REASON_CLEARS);
    v->sd.reason_text = TEXTS(v, SD_REASON_TEXT);
    next_group(v);
    v->sd.charts = BOOLS(v, SD_CHARTS, false);
    v->sd.series = add_n(v, K_SERIES, (const void *const *)SD_SERIES, COUNT(SD_SERIES), false, 0);
    v->sd.legend = TEXTS(v, SD_LEGEND);
    next_group(v);
    v->sd.rows_card = INTS(v, SD_ROWS_CARD, -SD_ROWS_MAXH);
    v->sd.row_vis = BOOLS(v, SD_ROW_VIS, false);
    v->sd.row_dot = RGBS(v, SD_ROW_DOT);
    v->sd.row_name = TEXTS(v, SD_ROW_NAME);
    v->sd.row_value = TEXTS(v, SD_ROW_VALUE);
    next_group(v);
    v->sd.facts_card = INTS(v, SD_FACTS_CARD, -SD_ROWS_MAXH);
    v->sd.facts_title = TEXTS(v, SD_FACTS_TITLE);
    v->sd.fact_vis = BOOLS(v, SD_FACT_VIS, false);
    v->sd.fact = TEXTS(v, SD_FACT);
    next_group(v);
    v->sd.word = TEXTS(v, SD_WORD);
    v->sd.lat = TEXTS(v, SD_LAT);
    v->sd.svc_text = TEXTS(v, SD_SVC_TEXT);
    next_group(v);
    v->sd.share = TEXTS(v, SD_SHARE);
    v->sd.cell = RGBS(v, SD_CELL);
    next_group(v);
    v->sd.obs_card = INTS(v, SD_OBS_CARD, -(36 + SENTINEL_OBSERVED_LINES * MD_LINE + 10));
    v->sd.obs_line = TEXTS(v, SD_OBS_LINE);
    next_group(v);
    v->sd.jen_card = INTS(v, SD_JEN_CARD, -(36 + SENTINEL_JENKINS_LINES * MD_LINE + 10));
    v->sd.jen_line = TEXTS(v, SD_JEN_LINE);
    r->end = (uint16_t)v->count;
}

static void build_incidents(page_view_t *v)
{
    range_t *r = &v->range[PAGE_INCIDENTS];
    r->first = (uint16_t)v->count;
    r->blocks = add_blocks(v, AL_BLOCKS, COUNT(AL_BLOCKS));
    next_group(v);
    v->al.osec = TEXTS(v, AL_OSEC);
    v->al.style = (uint16_t)v->count;
    for (size_t i = 0; i < SENTINEL_OPEN_CARDS; ++i) {
        next_group(v);
        add_n(v, K_BOOL, (const void *const *)AL_OPEN_STYLE[i], 3, true, false);
    }
    v->al.title = TEXTS(v, AL_OPEN_TITLE);
    v->al.summary = TEXTS(v, AL_OPEN_SUMMARY);
    v->al.status = TEXTS(v, AL_OPEN_STATUS);
    next_group(v);
    v->al.rcard = INTS(v, AL_RPANEL_CARD, -AL_RPANEL_MAXH);
    v->al.rvis = BOOLS(v, AL_RROW_VIS, false);
    v->al.rtext = TEXTS(v, AL_RROW_TEXT);
    r->end = (uint16_t)v->count;
}

static void build_incident(page_view_t *v)
{
    range_t *r = &v->range[PAGE_INCIDENT];
    r->first = (uint16_t)v->count;
    r->blocks = add_blocks(v, IN_BLOCKS, COUNT(IN_BLOCKS));
    next_group(v);
    v->in.gauge_vis = BOOLS(v, IN_GAUGE_VIS, false);
    v->in.gauge = INTS(v, IN_GAUGE, 0);
    v->prop[v->in.gauge + 2].have = 240; /* The tick's authored start. */
    v->in.ink = RGBS(v, IN_GAUGE_INK);
    v->in.value = TEXTS(v, IN_VALUE);
    v->in.bang = TEXTS(v, IN_BANG);
    v->in.text = TEXTS(v, IN_TEXT);
    next_group(v);
    v->in.chip = TEXTS(v, IN_CHIP);
    v->in.chip_fill = RGBS(v, IN_CHIP_FILL);
    v->in.chip_line = BOOLS(v, IN_CHIP_LINE, false);
    v->prop[v->in.chip_line + PAL_CHIP_NONE].have = true;
    next_group(v);
    v->in.title = TEXTS(v, IN_TITLE);
    v->in.ack = TEXTS(v, IN_ACK);
    next_group(v);
    v->in.tl_card = INTS(v, IN_TL_CARD, -(34 + SENTINEL_TIMELINE * 26 + 6));
    v->in.event_vis = BOOLS(v, IN_EVENT_VIS, false);
    v->in.event_dot = RGBS(v, IN_EVENT_DOT);
    v->in.event = TEXTS(v, IN_EVENT);
    next_group(v);
    v->in.fix_card = INTS(v, IN_FIX_CARD, -(36 + SENTINEL_FIX_LINES * MD_LINE + 12));
    v->in.fix_line = TEXTS(v, IN_FIX_LINE);
    next_group(v);
    v->in.ai_card = INTS(v, IN_AI_CARD, -(36 + SENTINEL_AI_LINES * MD_LINE + 12));
    v->in.ai_head = TEXTS(v, IN_AI_HEAD);
    v->in.ai_line = TEXTS(v, IN_AI_LINE);
    next_group(v);
    v->in.ev_card = INTS(v, IN_EV_CARD, -(36 + SENTINEL_EVIDENCE_LINES * MD_LINE + 12));
    v->in.ev_line = TEXTS(v, IN_EV_LINE);
    v->in.by = TEXTS(v, IN_BY);
    r->end = (uint16_t)v->count;
}

static void build_readiness(page_view_t *v)
{
    range_t *r = &v->range[PAGE_READINESS];
    r->first = (uint16_t)v->count;
    r->blocks = add_blocks(v, RD_BLOCKS, COUNT(RD_BLOCKS));
    next_group(v);
    v->rd.sec = TEXTS(v, RD_SEC);
    v->rd.segs = (uint16_t)v->count;
    for (size_t i = 0; i < SENTINEL_PROFILE_ROWS; ++i) {
        next_group(v); /* A ring changes as a whole. */
        add_segs(v, RD_SEGS[i], SENTINEL_SEGMENTS);
    }
    next_group(v);
    v->rd.line = BOOLS(v, RD_LINE, false);
    for (size_t i = 0; i < SENTINEL_PROFILE_ROWS; ++i) {
        v->prop[v->rd.line + i * 3].have = true; /* The line border is authored shown. */
    }
    v->rd.verdict = TEXTS(v, RD_VERDICT);
    v->rd.text = TEXTS(v, RD_TEXT);
    r->end = (uint16_t)v->count;
}

static void build_profile(page_view_t *v)
{
    range_t *r = &v->range[PAGE_PROFILE];
    r->first = (uint16_t)v->count;
    r->blocks = add_blocks(v, PF_BLOCKS, COUNT(PF_BLOCKS));
    next_group(v);
    v->pf.segs = add_segs(v, PF_SEGS, SENTINEL_SEGMENTS);
    next_group(v);
    v->pf.count = TEXTS(v, PF_COUNT);
    v->pf.shortw = TEXTS(v, PF_SHORT);
    v->pf.verdict = TEXTS(v, PF_VERDICT);
    v->pf.title = TEXTS(v, PF_TITLE);
    v->pf.when = TEXTS(v, PF_WHEN);
    next_group(v);
    v->pf.req_card = INTS(v, PF_REQ_CARD, -PF_REQ_MAXH);
    v->pf.req_vis = BOOLS(v, PF_REQ_VIS, false);
    v->pf.req_y = (uint16_t)v->count;
    for (size_t i = 0; i < SENTINEL_REQUIREMENTS; ++i) {
        add(v, K_INT, (const void *)PF_REQ_Y[i][0], true, 34);
        add(v, K_INT, (const void *)PF_REQ_Y[i][1], true, MD_LINE);
    }
    v->pf.req_ring = add_rings(v, PF_REQ_RING, SENTINEL_REQUIREMENTS);
    v->pf.req_text = TEXTS(v, PF_REQ_TEXT);
    v->pf.req_fix = TEXTS(v, PF_REQ_FIX);
    r->end = (uint16_t)v->count;
}

static void build_settings(page_view_t *v)
{
    range_t *r = &v->range[PAGE_SETTINGS];
    r->first = (uint16_t)v->count;
    r->blocks = add_blocks(v, MO_BLOCKS, COUNT(MO_BLOCKS));
    next_group(v);
    v->mo.voice_state = TEXTS(v, MO_VOICE_STATE);
    v->mo.sw = TEXTS(v, MO_SWITCH);
    v->mo.sw_fill = RGBS(v, MO_SWITCH_FILL);
    v->mo.sw_line = BOOLS(v, MO_SWITCH_LINE, false);
    v->prop[v->mo.sw_line].have = true; /* "on" authored */
    next_group(v);
    v->mo.volume = RGBS(v, MO_VOLUME);
    v->mo.volume_line = BOOLS(v, MO_VOLUME_LINE, false);
    for (size_t k = 0; k < 3; ++k) {
        v->prop[v->mo.volume_line + k * 2 + 1].have = true; /* "off" authored */
    }
    v->mo.voice_detail = TEXTS(v, MO_VOICE_DETAIL);
    next_group(v);
    v->mo.conn_line = BOOLS(v, MO_CONN_LINE, false);
    v->prop[v->mo.conn_line].have = true;
    v->mo.poll_ink = RGBS(v, MO_POLL_INK);
    v->mo.poll = INTS(v, MO_POLL, 0);
    v->mo.conn_text = TEXTS(v, MO_CONN_TEXT);
    v->mo.conn_state = TEXTS(v, MO_CONN_STATE);
    next_group(v);
    v->mo.prob_card = INTS(v, MO_PROB_CARD, -(36 + SENTINEL_PROBLEM_LINES * MD_LINE + 10));
    v->mo.prob_line = TEXTS(v, MO_PROB_LINE);
    next_group(v);
    v->mo.server = TEXTS(v, MO_SERVER);
    v->mo.about = TEXTS(v, MO_ABOUT);
    r->end = (uint16_t)v->count;
}

/* Wanted values ---------------------------------------------------------------------- */

static void want(page_view_t *v, size_t i, int32_t value)
{
    v->prop[i].want = value;
    v->prop[i].care = true;
}

static void dont_care(page_view_t *v, size_t i)
{
    v->prop[i].care = false;
}

static void want_text(page_view_t *v, size_t i, const char *text)
{
    pprop_t *p = &v->prop[i];
    p->data = text;
    p->want = (int32_t)hash_text(text);
    p->care = true;
}

/* The text in the variant of the wanted colour, the others empty. */
static void variant(page_view_t *v, size_t first, size_t count, size_t selected, const char *text)
{
    for (size_t i = 0; i < count; ++i) {
        want_text(v, first + i, i == selected ? text : "");
    }
}

/* One of n border overlays (or looks) shown. */
static void one_of(page_view_t *v, size_t first, size_t count, size_t selected)
{
    for (size_t i = 0; i < count; ++i) {
        want(v, first + i, i == selected);
    }
}

static void care_range(page_view_t *v, size_t first, size_t end, bool care)
{
    for (size_t i = first; i < end; ++i) {
        v->prop[i].care = care && v->prop[i].care;
    }
}

static uint32_t level_color(sentinel_level_t level)
{
    switch (level) {
    case SENTINEL_LEVEL_OK:
        return SENTINEL_C_OK;
    case SENTINEL_LEVEL_WARN:
        return SENTINEL_C_WARN;
    case SENTINEL_LEVEL_CRIT:
        return SENTINEL_C_CRIT;
    default:
        return SENTINEL_C_NONE;
    }
}

static uint32_t level_bg(sentinel_level_t level)
{
    return level == SENTINEL_LEVEL_WARN ? SENTINEL_C_WARN_BG : level == SENTINEL_LEVEL_CRIT ? SENTINEL_C_CRIT_BG
           : SENTINEL_C_CARD;
}

static bool problem(sentinel_level_t level)
{
    return level == SENTINEL_LEVEL_WARN || level == SENTINEL_LEVEL_CRIT;
}

/* Variant index in ok, warn, crit, none order (chip, lvltext, word, verdict, short palettes). */
static size_t level4(sentinel_level_t level)
{
    return level == SENTINEL_LEVEL_OK ? 0 : level == SENTINEL_LEVEL_WARN ? 1 : level == SENTINEL_LEVEL_CRIT ? 2 : 3;
}

/* Variant index in normal, warn, crit order (emph, sub, right palettes): only problems tint. */
static size_t problem3(sentinel_level_t level)
{
    return level == SENTINEL_LEVEL_WARN ? 1 : level == SENTINEL_LEVEL_CRIT ? 2 : 0;
}

/* set_chip(): the level's background, its line (the accent line when ok) and text colour. */
static void chip(page_view_t *v, uint16_t text, uint16_t fill, uint16_t line, const sentinel_chip_t *c)
{
    variant(v, text, PAL_CHIP_COUNT, level4(c->level), c->text);
    want(v, fill, (int32_t)level_bg(c->level));
    one_of(v, line, PAL_CHIP_COUNT, level4(c->level));
}

/* set_status_ring(): open ice (ok), open faint (no data), full in the problem's colour. */
static void ring(page_view_t *v, size_t first, sentinel_level_t level)
{
    const size_t look = level == SENTINEL_LEVEL_OK ? 0 : level == SENTINEL_LEVEL_WARN ? 2
                        : level == SENTINEL_LEVEL_CRIT ? 3 : 1;
    one_of(v, first, 4, look);
}

static void ring_hidden(page_view_t *v, size_t first)
{
    for (size_t i = 0; i < 4; ++i) {
        dont_care(v, first + i);
    }
}

static void texts_dont_care(page_view_t *v, size_t first, size_t count)
{
    for (size_t i = 0; i < count; ++i) {
        dont_care(v, first + i);
    }
}

/* A panel as tall as h: its body's bottom edge (see vcard() in gen_pages.py). */
static void panel(page_view_t *v, size_t card, int32_t h, int32_t maxh)
{
    /* The scene allows -maxh..0; an empty panel (hidden) stays at the bottom of that range. */
    const int32_t y = h - PG_CARD_RADIUS - maxh;
    want(v, card, y < -maxh ? -maxh : y);
}

/* The column: blocks 10 px apart (the render's flex gap), heights in tenths of px. */
typedef struct {
    page_view_t *v;
    uint16_t blocks;
    int32_t y10;
    bool any;
} column_t;

static void column(column_t *c, page_view_t *v, page_t page)
{
    *c = (column_t) {
        .v = v, .blocks = v->range[page].blocks
    };
}

static void place(column_t *c, size_t block, bool shown, int32_t h10)
{
    const size_t y = c->blocks + block * 2;
    want(c->v, y + 1, shown);
    if (!shown) {
        dont_care(c->v, y);
        return;
    }
    if (c->any) {
        c->y10 += PG_GAP * 10;
    }
    want(c->v, y, (c->y10 + 5) / 10);
    c->y10 += h10;
    c->any = true;
}

static int32_t column_end(const column_t *c)
{
    return (c->y10 + 9) / 10;
}

/* The message panel at the top, or nothing; true when it is shown (the screen is not). */
static bool message(page_view_t *v, const sentinel_message_t *m)
{
    want(v, v->msg_block + 1, m->visible);
    want(v, v->msg_block, 0);
    if (!m->visible) {
        dont_care(v, v->msg_card);
        texts_dont_care(v, v->msg_line, SENTINEL_MESSAGE_LINES * PAL_MSG_COUNT);
        return false;
    }
    panel(v, v->msg_card, m->lines * MD_LINE + 2 * PG_IN, PG_MSG_MAXH);
    const size_t tone = m->tone == SENTINEL_LEVEL_CRIT ? PAL_MSG_CRIT : m->tone == SENTINEL_LEVEL_WARN ? PAL_MSG_WARN
                        : PAL_MSG_MUTED;
    for (size_t i = 0; i < SENTINEL_MESSAGE_LINES; ++i) {
        variant(v, v->msg_line + i * PAL_MSG_COUNT, PAL_MSG_COUNT, tone, i < m->lines ? m->line[i] : "");
    }
    return true;
}

/* Chrome ------------------------------------------------------------------------------ */

static const struct {
    uint32_t fill;
    size_t line;
} STRIP_BOX[] = {
    [SENTINEL_STRIP_PLAIN] = {SENTINEL_C_CARD, 0},
    [SENTINEL_STRIP_WARN] = {SENTINEL_C_WARN_BG, 1},
    [SENTINEL_STRIP_CRIT] = {SENTINEL_C_CRIT_BG, 2},
    [SENTINEL_STRIP_ALERT] = {SENTINEL_C_ALERT, 3},
};

void page_view_set_chrome(page_view_t *v, const sentinel_chrome_view_t *chrome, page_t page)
{
    if (v == NULL || chrome == NULL) {
        return;
    }
    want_text(v, v->heading, chrome->title);
    want_text(v, v->heading + 1, chrome->sub);
    want(v, v->layers, page == PAGE_NONE);
    want(v, v->layers + 1, page != PAGE_NONE);
    for (size_t t = 0; t < SENTINEL_TAB_COUNT; ++t) {
        const bool on = t == chrome->tab;
        const size_t first = v->tabs + t * 5;
        want(v, first, (int32_t)(on ? SENTINEL_C_ACCENT_BG : SENTINEL_C_CARD));
        want(v, first + 1, on);
        want(v, first + 2, !on);
        want(v, first + 3, (int32_t)(on ? SENTINEL_C_ACCENT_TEXT : SENTINEL_C_STEEL));
        want(v, first + 4, (int32_t)(on ? SENTINEL_C_ACCENT_TEXT : SENTINEL_C_STEEL));
    }
    if (page == PAGE_NONE) {
        texts_dont_care(v, v->strip_text, PAL_STRIP_COUNT);
        dont_care(v, v->strip_fill);
        texts_dont_care(v, v->strip_line, 4);
    } else {
        const size_t box = (size_t)chrome->strip_box < COUNT(STRIP_BOX) ? chrome->strip_box : 0;
        variant(v, v->strip_text, PAL_STRIP_COUNT, (size_t)chrome->strip_tone, chrome->strip);
        want(v, v->strip_fill, (int32_t)STRIP_BOX[box].fill);
        one_of(v, v->strip_line, 4, STRIP_BOX[box].line);
    }
    for (size_t p = 0; p < PAGE_COUNT; ++p) {
        if (p != (size_t)page) {
            want(v, v->screens + p, false);
            care_range(v, v->range[p].first, v->range[p].end, false);
        }
    }
    if (page == PAGE_NONE) {
        want(v, v->msg_block + 1, false);
    }
}

/* Systems ------------------------------------------------------------------------------ */

int32_t page_view_set_systems(page_view_t *v, const sentinel_systems_view_t *s)
{
    if (v == NULL || s == NULL) {
        return 0;
    }
    const bool shown = !message(v, &s->message);
    want(v, v->screens + PAGE_SYSTEMS, shown);
    column_t c;
    column(&c, v, PAGE_SYSTEMS);
    const uint8_t counts[2] = {s->hosts, s->services};
    const char *titles[2] = {s->host_title, s->service_title};
    const sentinel_system_row_t *rows[2] = {s->host, s->service};
    for (size_t k = 0; k < 2; ++k) {
        const bool any = shown && counts[k] > 0;
        place(&c, BLK_SY_HSEC + k * 2, any, SECTION_H10);
        place(&c, BLK_SY_HPANEL + k * 2, any, (counts[k] * 46 + 2) * 10);
        want_text(v, v->sy.sec[k], any ? titles[k] : "");
        panel(v, v->sy.card[k], counts[k] * 46 + 2, SY_PANEL_MAXH);
        for (size_t i = 0; i < SENTINEL_SYSTEMS_ROWS; ++i) {
            const bool used = any && i < counts[k];
            want(v, v->sy.vis[k] + i, used);
            const size_t name = v->sy.name[k] + i * PAL_EMPH_COUNT;
            const size_t sub = v->sy.sub[k] + i * PAL_SUB_COUNT;
            const size_t right = v->sy.right[k] + i * PAL_RIGHT_COUNT;
            if (!used) {
                dont_care(v, v->sy.bg[k] + i);
                ring_hidden(v, v->sy.ring[k] + i * 4);
                texts_dont_care(v, name, PAL_EMPH_COUNT);
                texts_dont_care(v, sub, PAL_SUB_COUNT);
                texts_dont_care(v, right, PAL_RIGHT_COUNT);
                continue;
            }
            const sentinel_system_row_t *row = &rows[k][i];
            want(v, v->sy.bg[k] + i, (int32_t)(problem(row->level) ? level_bg(row->level) : SENTINEL_C_CARD));
            ring(v, v->sy.ring[k] + i * 4, row->level);
            variant(v, name, PAL_EMPH_COUNT, problem3(row->level), row->name);
            variant(v, sub, PAL_SUB_COUNT, problem3(row->level), row->sub);
            variant(v, right, PAL_RIGHT_COUNT, problem3(row->level), row->right);
        }
    }
    return column_end(&c);
}

/* A host or a service ------------------------------------------------------------------- */

static int32_t rows_card_h(size_t n)
{
    return 34 + (int32_t)n * 30 + 6;
}

static int32_t text_card_h(size_t n)
{
    return 36 + (int32_t)n * MD_LINE + 10;
}

static void gauges(page_view_t *v, const sentinel_system_view_t *s)
{
    for (size_t i = 0; i < SENTINEL_GAUGES; ++i) {
        const sentinel_gauge_t *g = &s->gauge[i];
        const size_t p = v->sd.gauge + i * 6;
        want(v, p, g->has_value ? g->value : 0);
        want(v, p + 1, (int32_t)(!g->has_value ? SENTINEL_C_TRACK : g->level == SENTINEL_LEVEL_OK ? SENTINEL_C_ICE
                                 : level_color(g->level)));
        want(v, p + 2, g->has_limit ? 3 : 0);
        if (g->has_limit) {
            /* 135 + limit * 2.7 in Lua degrees (from three o'clock), the tick centred on it. */
            want(v, p + 3, ((225 * 10 + g->limit * 27 - 15) / 10 + 360) % 360);
        } else {
            dont_care(v, p + 3);
        }
        want_text(v, p + 4, g->label);
        want_text(v, p + 5, g->sub);
        variant(v, v->sd.gauge_value + i * PAL_LVLTEXT_COUNT, PAL_LVLTEXT_COUNT, level4(g->level), g->text);
    }
}

static void reasons(page_view_t *v, const sentinel_system_view_t *s, column_t *c)
{
    for (size_t k = 0; k < SENTINEL_REASONS; ++k) {
        const bool used = k < s->reasons;
        const sentinel_reason_t *r = &s->reason[k];
        place(c, BLK_SD_R0 + k, used, (used && r->metric ? 62 : 46) * 10);
        const size_t p = v->sd.reason + k * 8;
        const size_t name = v->sd.reason_name + k * 2, value = v->sd.reason_value + k * 2;
        const size_t clears = v->sd.reason_clears + k * 2, text = v->sd.reason_text + k * 2;
        if (!used) {
            for (size_t i = 0; i < 8; ++i) {
                dont_care(v, p + i);
            }
            texts_dont_care(v, name, 2);
            texts_dont_care(v, value, 2);
            texts_dont_care(v, clears, 2);
            texts_dont_care(v, text, 2);
            continue;
        }
        const size_t tone = r->level == SENTINEL_LEVEL_CRIT ? PAL_RTEXT_CRIT : PAL_RTEXT_WARN;
        want(v, p, r->metric);
        want(v, p + 1, !r->metric);
        want(v, p + 2, (int32_t)level_bg(r->level));
        want(v, p + 3, (int32_t)level_bg(r->level));
        const int32_t width = r->value_pct * SD_BAR_W / 100;
        want(v, p + 4, (width < 2 ? 2 : width) - SD_BAR_W);
        want(v, p + 5, (int32_t)level_color(r->level));
        want(v, p + 6, 140 + 1 + (PG_CW - 152) * r->clear_pct / 100);
        want(v, p + 7, r->metric && r->has_clear);
        /* The border: the level's line while live, else the plain line (both looks). */
        const size_t line = !s->live ? 0 : r->level == SENTINEL_LEVEL_CRIT ? 2 : 1;
        one_of(v, v->sd.reason_line + k * 6, 3, line);
        one_of(v, v->sd.reason_line + k * 6 + 3, 3, line);
        variant(v, name, 2, tone, r->metric ? r->name : "");
        variant(v, value, 2, tone, r->metric ? r->value : "");
        variant(v, clears, 2, tone, r->metric ? r->clears : "");
        variant(v, text, 2, tone, r->metric ? "" : r->text);
    }
}

static void history(page_view_t *v, const sentinel_system_view_t *s, column_t *c, size_t block)
{
    const sentinel_history_t *h = &s->history;
    place(c, block, h->visible, 150 * 10);
    want(v, v->sd.charts, h->visible && h->host);
    want(v, v->sd.charts + 1, h->visible && !h->host);
    for (size_t i = 0; i < 3; ++i) {
        dont_care(v, v->sd.series + i);
    }
    if (!h->visible) {
        texts_dont_care(v, v->sd.legend, 2);
        return;
    }
    for (size_t i = 0; i < (h->host ? 2U : 1U); ++i) {
        pprop_t *p = &v->prop[v->sd.series + (h->host ? i : 2)];
        if (h->has[i]) {
            p->data = h->point[i];
            p->want = (int32_t)hash_points(h->point[i]);
            p->care = true;
        }
    }
    want_text(v, v->sd.legend, h->has[0] ? h->legend[0] : "");
    want_text(v, v->sd.legend + 1, h->host && h->has[1] ? h->legend[1] : "");
}

static void facts(page_view_t *v, const sentinel_system_view_t *s, column_t *c)
{
    place(c, BLK_SD_FACTS, s->facts > 0, rows_card_h(s->facts) * 10);
    panel(v, v->sd.facts_card, rows_card_h(s->facts), SD_ROWS_MAXH);
    want_text(v, v->sd.facts_title, s->host ? "HOST" : "CHECK");
    for (size_t i = 0; i < SENTINEL_FACT_ROWS; ++i) {
        const bool used = i < s->facts;
        want(v, v->sd.fact_vis + i, used);
        want_text(v, v->sd.fact + i * 2, used ? s->fact[i].name : "");
        want_text(v, v->sd.fact + i * 2 + 1, used ? s->fact[i].value : "");
    }
}

static const uint32_t CELL_COLOR[] = {
    [SENTINEL_CELL_TRACK] = SENTINEL_C_TRACK, [SENTINEL_CELL_OK] = SENTINEL_C_STEEL,
    [SENTINEL_CELL_WARN] = SENTINEL_C_WARN,   [SENTINEL_CELL_CRIT] = SENTINEL_C_CRIT,
    [SENTINEL_CELL_NONE] = SENTINEL_C_NONE,
};

int32_t page_view_set_system(page_view_t *v, const sentinel_system_view_t *s)
{
    if (v == NULL || s == NULL) {
        return 0;
    }
    const bool shown = !message(v, &s->message);
    want(v, v->screens + PAGE_SYSTEM, shown);
    if (!shown) {
        care_range(v, v->range[PAGE_SYSTEM].first, v->range[PAGE_SYSTEM].end, false);
        return 0;
    }
    column_t c;
    column(&c, v, PAGE_SYSTEM);
    place(&c, BLK_SD_STATE, true, 26 * 10);
    chip(v, v->sd.chip, v->sd.chip_fill, v->sd.chip_line, &s->state);
    variant(v, v->sd.when, 2, s->when_warn ? PAL_FAINTWARN_WARN : PAL_FAINTWARN_FAINT, s->when);
    if (s->host) {
        place(&c, BLK_SD_GAUGES, true, 118 * 10);
        gauges(v, s);
        reasons(v, s, &c);
        history(v, s, &c, BLK_SD_HIST);
        place(&c, BLK_SD_ROWS, s->rows > 0, rows_card_h(s->rows) * 10);
        panel(v, v->sd.rows_card, rows_card_h(s->rows), SD_ROWS_MAXH);
        for (size_t i = 0; i < SENTINEL_FACT_ROWS; ++i) {
            const bool used = i < s->rows;
            const sentinel_fact_row_t *r = &s->row[i];
            want(v, v->sd.row_vis + i, used);
            want(v, v->sd.row_dot + i, (int32_t)(r->level == SENTINEL_LEVEL_OK ? SENTINEL_C_ICE : level_color(r->level)));
            want_text(v, v->sd.row_name + i, used ? r->name : "");
            variant(v, v->sd.row_value + i * PAL_LVLTEXT_COUNT, PAL_LVLTEXT_COUNT, level4(r->level), used ? r->value : "");
        }
        facts(v, s, &c);
        place(&c, BLK_SD_SVC, false, 0);
        place(&c, BLK_SD_STRIP, false, 0);
        place(&c, BLK_SD_OBS, false, 0);
        place(&c, BLK_SD_JEN, false, 0);
        return column_end(&c);
    }
    place(&c, BLK_SD_GAUGES, false, 0);
    reasons(v, s, &c);
    place(&c, BLK_SD_SVC, true, 96 * 10);
    variant(v, v->sd.word, PAL_WORD_COUNT, level4(s->word.level), s->word.text);
    variant(v, v->sd.lat, PAL_LIVE_COUNT, s->live ? PAL_LIVE_LIVE : PAL_LIVE_DIM, s->latency);
    want_text(v, v->sd.svc_text, s->checked);
    want_text(v, v->sd.svc_text + 1, s->stats);
    place(&c, BLK_SD_STRIP, true, 92 * 10);
    want_text(v, v->sd.share, s->share);
    for (size_t i = 0; i < SENTINEL_STRIP_CELLS; ++i) {
        want(v, v->sd.cell + i, (int32_t)CELL_COLOR[s->cell[i] < COUNT(CELL_COLOR) ? s->cell[i] : 0]);
    }
    history(v, s, &c, BLK_SD_HIST);
    place(&c, BLK_SD_OBS, true, text_card_h(s->observed) * 10);
    panel(v, v->sd.obs_card, text_card_h(s->observed), text_card_h(SENTINEL_OBSERVED_LINES));
    for (size_t i = 0; i < SENTINEL_OBSERVED_LINES; ++i) {
        want_text(v, v->sd.obs_line + i, i < s->observed ? s->obs[i] : "");
    }
    facts(v, s, &c);
    place(&c, BLK_SD_JEN, s->jenkins > 0, text_card_h(s->jenkins) * 10);
    panel(v, v->sd.jen_card, text_card_h(s->jenkins), text_card_h(SENTINEL_JENKINS_LINES));
    for (size_t i = 0; i < SENTINEL_JENKINS_LINES; ++i) {
        want_text(v, v->sd.jen_line + i, i < s->jenkins ? s->jenkins_line[i] : "");
    }
    place(&c, BLK_SD_ROWS, false, 0);
    return column_end(&c);
}

/* Alerts ------------------------------------------------------------------------------- */

int32_t page_view_set_incidents(page_view_t *v, const sentinel_incidents_view_t *s)
{
    if (v == NULL || s == NULL) {
        return 0;
    }
    const bool shown = !message(v, &s->message);
    want(v, v->screens + PAGE_INCIDENTS, shown);
    column_t c;
    column(&c, v, PAGE_INCIDENTS);
    place(&c, BLK_AL_OSEC, shown && s->open > 0, SECTION_H10);
    want_text(v, v->al.osec, s->open_title);
    for (size_t i = 0; i < SENTINEL_OPEN_CARDS; ++i) {
        const bool used = shown && i < s->open;
        place(&c, BLK_AL_O0 + i, used, 84 * 10);
        const sentinel_open_card_t *card = &s->card[i];
        const size_t style = card->level == SENTINEL_LEVEL_CRIT ? 0 : card->level == SENTINEL_LEVEL_WARN ? 1 : 2;
        one_of(v, v->al.style + i * 3, 3, used ? style : 3);
        variant(v, v->al.title + i * PAL_OTITLE_COUNT, PAL_OTITLE_COUNT, style, used ? card->title : "");
        want_text(v, v->al.summary + i, used ? card->summary : "");
        variant(v, v->al.status + i * PAL_MUTEDWARN_COUNT, PAL_MUTEDWARN_COUNT,
                card->ack ? PAL_MUTEDWARN_MUTED : PAL_MUTEDWARN_WARN, used ? card->status : "");
    }
    place(&c, BLK_AL_RSEC, shown && s->resolved > 0, SECTION_H10);
    place(&c, BLK_AL_RPANEL, shown && s->resolved > 0, (s->resolved * 44 + 2) * 10);
    panel(v, v->al.rcard, s->resolved * 44 + 2, AL_RPANEL_MAXH);
    for (size_t i = 0; i < SENTINEL_RESOLVED_ROWS; ++i) {
        const bool used = shown && i < s->resolved;
        want(v, v->al.rvis + i, used);
        want_text(v, v->al.rtext + i * 3, used ? s->row[i].title : "");
        want_text(v, v->al.rtext + i * 3 + 1, used ? s->row[i].when : "");
        want_text(v, v->al.rtext + i * 3 + 2, used ? (s->row[i].critical ? "CRIT" : "WARN") : "");
    }
    return column_end(&c);
}

/* An incident ---------------------------------------------------------------------------- */

static const uint32_t DOT_COLOR[] = {
    [SENTINEL_DOT_FAINT] = SENTINEL_C_FAINT, [SENTINEL_DOT_ACCENT] = SENTINEL_C_ACCENT,
    [SENTINEL_DOT_CRIT] = SENTINEL_C_CRIT,   [SENTINEL_DOT_ICE] = SENTINEL_C_ICE,
};

static void lines(page_view_t *v, size_t first, size_t slots, uint8_t n, const char (*text)[SENTINEL_TEXT_MAX])
{
    for (size_t i = 0; i < slots; ++i) {
        want_text(v, first + i, i < n ? text[i] : "");
    }
}

int32_t page_view_set_incident(page_view_t *v, const sentinel_incident_view_t *s)
{
    if (v == NULL || s == NULL) {
        return 0;
    }
    const bool shown = !message(v, &s->message);
    want(v, v->screens + PAGE_INCIDENT, shown);
    if (!shown) {
        care_range(v, v->range[PAGE_INCIDENT].first, v->range[PAGE_INCIDENT].end, false);
        return 0;
    }
    column_t c;
    column(&c, v, PAGE_INCIDENT);
    place(&c, BLK_IN_TOP, true, 150 * 10);
    const size_t gauge = s->level == SENTINEL_LEVEL_CRIT ? PAL_GAUGE_CRIT : s->level == SENTINEL_LEVEL_WARN
                         ? PAL_GAUGE_WARN : PAL_GAUGE_NONE;
    want(v, v->in.gauge_vis, s->metric);
    want(v, v->in.gauge_vis + 1, !s->metric);
    want(v, v->in.gauge, s->metric ? s->value_pct : 0);
    want(v, v->in.gauge + 1, s->metric && s->has_clear ? 2 : 0);
    if (s->metric && s->has_clear) {
        /* 150 + clear * 240 / 100 in Lua degrees, the 2-degree tick centred on it. */
        want(v, v->in.gauge + 2, (240 + s->clear_pct * 240 / 100 - 1 + 360) % 360);
    } else {
        dont_care(v, v->in.gauge + 2);
    }
    want(v, v->in.ink, (int32_t)(s->level == SENTINEL_LEVEL_NONE ? SENTINEL_C_FAINT : level_color(s->level)));
    variant(v, v->in.value, PAL_GAUGE_COUNT, gauge, s->metric ? s->value : "");
    variant(v, v->in.bang, PAL_GAUGE_COUNT, gauge, s->metric ? "" : "!");
    want_text(v, v->in.text, s->metric ? s->name : "");
    want_text(v, v->in.text + 1, s->metric ? s->clears : "");
    want_text(v, v->in.text + 2, s->sub);
    chip(v, v->in.chip, v->in.chip_fill, v->in.chip_line, &s->chip);
    const size_t title = s->title_level ? level4(s->level) : PAL_LVLTEXT_OK;
    for (size_t i = 0; i < 2; ++i) {
        variant(v, v->in.title + i * PAL_LVLTEXT_COUNT, PAL_LVLTEXT_COUNT, title, i < s->title_lines ? s->title[i] : "");
    }
    variant(v, v->in.ack, PAL_MUTEDWARN_COUNT, s->ack_warn ? PAL_MUTEDWARN_WARN : PAL_MUTEDWARN_MUTED, s->ack);

    place(&c, BLK_IN_TL, s->timeline > 0, (34 + s->timeline * 26 + 6) * 10);
    panel(v, v->in.tl_card, 34 + s->timeline * 26 + 6, 34 + SENTINEL_TIMELINE * 26 + 6);
    for (size_t i = 0; i < SENTINEL_TIMELINE; ++i) {
        const bool used = i < s->timeline;
        want(v, v->in.event_vis + i, used);
        want(v, v->in.event_dot + i, (int32_t)DOT_COLOR[used && s->event[i].dot < COUNT(DOT_COLOR) ? s->event[i].dot : 0]);
        want_text(v, v->in.event + i * 2, used ? s->event[i].what : "");
        want_text(v, v->in.event + i * 2 + 1, used ? s->event[i].when : "");
    }
    place(&c, BLK_IN_FIX, s->fix_lines > 0, (34 + s->fix_lines * MD_LINE + 10) * 10);
    panel(v, v->in.fix_card, 34 + s->fix_lines * MD_LINE + 10, 36 + SENTINEL_FIX_LINES * MD_LINE + 12);
    lines(v, v->in.fix_line, SENTINEL_FIX_LINES, s->fix_lines, s->fix);
    place(&c, BLK_IN_AI, s->ai, (36 + s->ai_lines * MD_LINE + 12) * 10);
    panel(v, v->in.ai_card, 36 + s->ai_lines * MD_LINE + 12, 36 + SENTINEL_AI_LINES * MD_LINE + 12);
    want_text(v, v->in.ai_head, s->ai ? s->ai_head : "");
    lines(v, v->in.ai_line, SENTINEL_AI_LINES, s->ai ? s->ai_lines : 0, s->ai_line);
    place(&c, BLK_IN_HOLD, s->action == SENTINEL_INCIDENT_HOLD, 48 * 10);
    place(&c, BLK_IN_NEED, s->action == SENTINEL_INCIDENT_NEED_LIVE, 47 * 10);
    place(&c, BLK_IN_ACKED, s->action == SENTINEL_INCIDENT_ACKED, 56 * 10);
    want_text(v, v->in.by, s->action == SENTINEL_INCIDENT_ACKED ? s->acked_by : "");
    place(&c, BLK_IN_EV, s->evidence_lines > 0, text_card_h(s->evidence_lines) * 10);
    panel(v, v->in.ev_card, text_card_h(s->evidence_lines), 36 + SENTINEL_EVIDENCE_LINES * MD_LINE + 12);
    lines(v, v->in.ev_line, SENTINEL_EVIDENCE_LINES, s->evidence_lines, s->evidence);
    return column_end(&c);
}

/* Ready and a profile -------------------------------------------------------------------- */

static const uint32_t SEG_COLOR[] = {
    [SENTINEL_LEVEL_NONE] = SENTINEL_C_FAINT, [SENTINEL_LEVEL_OK] = SENTINEL_C_ICE,
    [SENTINEL_LEVEL_WARN] = SENTINEL_C_WARN,  [SENTINEL_LEVEL_CRIT] = SENTINEL_C_CRIT,
};

/* seg_ring() and paint_ring(): n equal segments from twelve o'clock with a gap of
 * min(12, step / 3) degrees between them (none for one); at least one (grey) segment. */
static void segments(page_view_t *v, size_t first, uint8_t n, const uint8_t *levels)
{
    const uint32_t shown = n > 0 ? n : 1;
    const uint32_t step10 = 3600U / shown;
    const uint32_t gap10 = shown > 1 ? (step10 / 3 < 120 ? step10 / 3 : 120) : 0;
    for (size_t k = 0; k < SENTINEL_SEGMENTS; ++k) {
        const size_t p = first + k * 3;
        if (k >= shown) {
            want(v, p + 1, 0);
            dont_care(v, p);
            dont_care(v, p + 2);
            continue;
        }
        const uint32_t a0 = k * step10 + gap10 / 2;
        want(v, p, (int32_t)((a0 + 5) / 10 % 360));
        want(v, p + 1, (int32_t)((step10 - gap10 + 5) / 10));
        const uint8_t level = k < n && levels[k] < COUNT(SEG_COLOR) ? levels[k] : SENTINEL_LEVEL_NONE;
        want(v, p + 2, (int32_t)SEG_COLOR[level]);
    }
}

int32_t page_view_set_readiness(page_view_t *v, const sentinel_readiness_view_t *s)
{
    if (v == NULL || s == NULL) {
        return 0;
    }
    const bool shown = !message(v, &s->message);
    want(v, v->screens + PAGE_READINESS, shown);
    column_t c;
    column(&c, v, PAGE_READINESS);
    place(&c, BLK_RD_SEC, shown, SECTION_H10);
    variant(v, v->rd.sec, PAL_MUTEDWARN_COUNT, s->section_warn ? PAL_MUTEDWARN_WARN : PAL_MUTEDWARN_MUTED,
            shown ? s->section : "");
    for (size_t i = 0; i < SENTINEL_PROFILE_ROWS; ++i) {
        const bool used = shown && i < s->rows;
        place(&c, BLK_RD_P0 + i, used, 66 * 10);
        const sentinel_profile_row_t *row = &s->row[i];
        if (!used) {
            care_range(v, v->rd.segs + i * SENTINEL_SEGMENTS * 3, v->rd.segs + (i + 1) * SENTINEL_SEGMENTS * 3, false);
            texts_dont_care(v, v->rd.line + i * 3, 3);
            texts_dont_care(v, v->rd.verdict + i * PAL_VERDICT_COUNT, PAL_VERDICT_COUNT);
            texts_dont_care(v, v->rd.text + i * 3, 3);
            continue;
        }
        segments(v, v->rd.segs + i * SENTINEL_SEGMENTS * 3, row->segments, row->seg);
        one_of(v, v->rd.line + i * 3, 3, row->level == SENTINEL_LEVEL_WARN ? 1 : row->level == SENTINEL_LEVEL_CRIT ? 2 : 0);
        variant(v, v->rd.verdict + i * PAL_VERDICT_COUNT, PAL_VERDICT_COUNT, level4(row->level), row->verdict);
        want_text(v, v->rd.text + i * 3, row->count);
        want_text(v, v->rd.text + i * 3 + 1, row->title);
        want_text(v, v->rd.text + i * 3 + 2, row->sub);
    }
    return column_end(&c);
}

int32_t page_view_set_profile(page_view_t *v, const sentinel_profile_view_t *s)
{
    if (v == NULL || s == NULL) {
        return 0;
    }
    const bool shown = !message(v, &s->message);
    want(v, v->screens + PAGE_PROFILE, shown);
    if (!shown) {
        care_range(v, v->range[PAGE_PROFILE].first, v->range[PAGE_PROFILE].end, false);
        return 0;
    }
    column_t c;
    column(&c, v, PAGE_PROFILE);
    place(&c, 0, true, 120 * 10);
    segments(v, v->pf.segs, s->segments, s->seg);
    want_text(v, v->pf.count, s->count);
    variant(v, v->pf.shortw, PAL_SHORT_COUNT, level4(s->short_word.level), s->short_word.text);
    variant(v, v->pf.verdict, PAL_CHIP_COUNT, level4(s->verdict.level), s->verdict.text);
    lines(v, v->pf.title, 2, s->title_lines, s->title);
    variant(v, v->pf.when, 2, s->when_warn ? PAL_FAINTWARN_WARN : PAL_FAINTWARN_FAINT, s->when);
    /* Requirements: a ring, up to two lines and up to two lines of fix each (requirement_lines). */
    int32_t y = 34;
    for (size_t i = 0; i < SENTINEL_REQUIREMENTS; ++i) {
        const bool used = i < s->requirements;
        const sentinel_requirement_t *r = &s->req[i];
        want(v, v->pf.req_vis + i, used);
        const size_t text = v->pf.req_text + i * 2 * PAL_LVLTEXT_COUNT;
        if (!used) {
            dont_care(v, v->pf.req_y + i * 2);
            dont_care(v, v->pf.req_y + i * 2 + 1);
            ring_hidden(v, v->pf.req_ring + i * 4);
            texts_dont_care(v, text, 2 * PAL_LVLTEXT_COUNT);
            texts_dont_care(v, v->pf.req_fix + i * 2, 2);
            continue;
        }
        want(v, v->pf.req_y + i * 2, y);
        want(v, v->pf.req_y + i * 2 + 1, r->lines * MD_LINE);
        ring(v, v->pf.req_ring + i * 4, r->level);
        for (size_t l = 0; l < 2; ++l) {
            variant(v, text + l * PAL_LVLTEXT_COUNT, PAL_LVLTEXT_COUNT, level4(r->level), l < r->lines ? r->text[l] : "");
            want_text(v, v->pf.req_fix + i * 2 + l, l < r->fix_lines ? r->fix[l] : "");
        }
        y += r->lines * MD_LINE + r->fix_lines * 20 + 10;
    }
    place(&c, 1, s->requirements > 0, y * 10);
    panel(v, v->pf.req_card, y, PF_REQ_MAXH);
    place(&c, 2, s->recheck, 48 * 10);
    return column_end(&c);
}

/* More --------------------------------------------------------------------------------- */

int32_t page_view_set_settings(page_view_t *v, const sentinel_settings_view_t *s, bool pair_guide)
{
    if (v == NULL || s == NULL) {
        return 0;
    }
    message(v, &(sentinel_message_t) {
        0
    });
    want(v, v->screens + PAGE_SETTINGS, true);
    column_t c;
    column(&c, v, PAGE_SETTINGS);
    place(&c, 0, true, 156 * 10);
    variant(v, v->mo.voice_state, 2, s->voice_strong ? PAL_STRONG_STRONG : PAL_STRONG_MUTED, s->voice_state);
    variant(v, v->mo.sw, 2, s->voice_on ? PAL_STRONG_STRONG : PAL_STRONG_MUTED, s->voice_on ? "ON" : "OFF");
    want(v, v->mo.sw_fill, (int32_t)(s->voice_on ? SENTINEL_C_ACCENT_BG : SENTINEL_C_CARD2));
    one_of(v, v->mo.sw_line, 2, s->voice_on ? 0 : 1);
    static const uint8_t VOLUMES[3] = {60, 80, 100};
    for (size_t k = 0; k < 3; ++k) {
        const bool on = s->volume == VOLUMES[k];
        want(v, v->mo.volume + k * 2, (int32_t)(on ? SENTINEL_C_ACCENT_BG : SENTINEL_C_CARD2));
        want(v, v->mo.volume + k * 2 + 1, (int32_t)(on ? SENTINEL_C_ACCENT_TEXT : SENTINEL_C_ICE));
        one_of(v, v->mo.volume_line + k * 2, 2, on ? 0 : 1);
    }
    variant(v, v->mo.voice_detail, 2, s->voice_detail_warn ? PAL_MUTEDWARN_WARN : PAL_MUTEDWARN_MUTED,
            s->voice_detail);
    place(&c, 1, true, 80 * 10);
    one_of(v, v->mo.conn_line, 2, s->conn.level == SENTINEL_LEVEL_WARN ? 1 : 0);
    want(v, v->mo.poll_ink, (int32_t)(s->conn.level == SENTINEL_LEVEL_OK ? SENTINEL_C_ACCENT : level_color(s->conn.level)));
    want(v, v->mo.poll, s->poll_visible ? s->poll_deg : 0);
    want_text(v, v->mo.conn_text, s->secs);
    want_text(v, v->mo.conn_text + 1, s->conn_detail);
    variant(v, v->mo.conn_state, PAL_CHIP_COUNT, level4(s->conn.level), s->conn.text);
    place(&c, 2, s->problem_lines > 0, text_card_h(s->problem_lines) * 10);
    panel(v, v->mo.prob_card, text_card_h(s->problem_lines), text_card_h(SENTINEL_PROBLEM_LINES));
    lines(v, v->mo.prob_line, SENTINEL_PROBLEM_LINES, s->problem_lines, s->problem);
    place(&c, 3, true, 80 * 10);
    variant(v, v->mo.server, 2, s->server_set ? PAL_SERVER_OK : PAL_SERVER_CRIT, s->server);
    want_text(v, v->mo.about, s->about);
    place(&c, 4, pair_guide, MO_GUIDE_H * 10);
    place(&c, 5, true, MO_NOTE_H * 10);
    return column_end(&c);
}

/* Sending -------------------------------------------------------------------------------- */

static bool pending(const pprop_t *p)
{
    return p->care && (!p->known || p->want != p->have);
}

static esp_gsp_err_t send(page_view_t *v, const pprop_t *p)
{
    switch (p->kind) {
    case K_INT:
        return p->set.i(v->ui, p->want);
    case K_RGB:
        return p->set.rgb(v->ui, (uint32_t)p->want);
    case K_BOOL:
        return p->set.b(v->ui, p->want != 0);
    case K_TEXT:
        return p->set.t(v->ui, p->data != NULL ? (const char *)p->data : "");
    case K_SERIES: {
        int32_t points[SENTINEL_SERIES_POINTS];
        const uint8_t *src = p->data;
        for (size_t i = 0; i < SENTINEL_SERIES_POINTS; ++i) {
            points[i] = src != NULL ? src[i] : 0;
        }
        return p->set.s(v->ui, points, SENTINEL_SERIES_POINTS);
    }
    default:
        return ESP_GSP_ERR_INVALID_ARG;
    }
}

size_t page_view_flush(page_view_t *v, size_t budget, esp_gsp_err_t *out_error)
{
    if (v == NULL) {
        return 0;
    }
    size_t left = budget, waiting = 0;
    bool failed = false;
    for (size_t i = 0; i < v->count;) {
        size_t end = i, group_pending = 0;
        while (end < v->count && v->prop[end].group == v->prop[i].group) {
            group_pending += pending(&v->prop[end]);
            end++;
        }
        if (group_pending > left && left < budget) {
            /* Never split a group across flushes; one larger than the budget goes alone. */
            waiting += group_pending;
            left = 0;
            i = end;
            continue;
        }
        for (size_t k = i; k < end; ++k) {
            pprop_t *p = &v->prop[k];
            if (!pending(p)) {
                continue;
            }
            left = left > 0 ? left - 1 : 0;
            const esp_gsp_err_t err = send(v, p);
            if (err != ESP_GSP_OK) {
                waiting++;
                if (!failed && out_error != NULL) {
                    *out_error = err;
                }
                failed = true;
                continue;
            }
            p->known = true;
            p->have = p->want;
        }
        i = end;
    }
    return waiting;
}

esp_gsp_err_t page_view_scroll(page_view_t *v, int32_t offset)
{
    if (v == NULL) {
        return ESP_GSP_ERR_INVALID_ARG;
    }
    if (offset == v->scroll) {
        return ESP_GSP_OK;
    }
    const esp_gsp_err_t err = PG_SCROLL[0](v->ui, -offset);
    if (err == ESP_GSP_OK) {
        v->scroll = offset;
    }
    return err;
}

page_view_t *page_view_create(esp_gsp_handle_t ui)
{
    page_view_t *v = calloc(1, sizeof(*v));
    if (v == NULL) {
        return NULL;
    }
    v->ui = ui;
    v->cap = 4096;
    v->prop = calloc(v->cap + 1, sizeof(pprop_t)); /* The last entry absorbs writes after an overflow. */
    if (v->prop == NULL) {
        free(v);
        return NULL;
    }
    build_chrome(v);
    build_systems(v);
    build_system(v);
    build_incidents(v);
    build_incident(v);
    build_readiness(v);
    build_profile(v);
    build_settings(v);
    if (v->overflow) {
        page_view_destroy(v);
        return NULL;
    }
    /* Keep only what the scene needs (and the spare entry). */
    pprop_t *fitted = realloc(v->prop, (v->count + 1) * sizeof(pprop_t));
    if (fitted != NULL) {
        v->prop = fitted;
        v->cap = v->count;
        memset(&v->prop[v->cap], 0, sizeof(pprop_t));
    }
    return v;
}

void page_view_destroy(page_view_t *view)
{
    if (view != NULL) {
        free(view->prop);
        free(view);
    }
}

/* Taps --------------------------------------------------------------------------------- */

static bool find_tap(const esp_gsp_event_t *event, const page_tap_fn *taps, size_t n, page_tap_kind_t kind,
                     page_tap_t *out)
{
    for (size_t i = 0; i < n; ++i) {
        if (taps[i](event)) {
            *out = (page_tap_t) {
                .kind = kind, .index = (uint8_t)i
            };
            return true;
        }
    }
    return false;
}

bool page_view_tap(const esp_gsp_event_t *event, page_tap_t *out)
{
    static const page_tap_fn VOLUME[] = {gsp_home_event_is_tap_mo_v0, gsp_home_event_is_tap_mo_v1,
                                         gsp_home_event_is_tap_mo_v2
                                        };
    static const struct {
        bool (*is)(const esp_gsp_event_t *);
        page_tap_kind_t kind;
    } SINGLE[] = {
        {gsp_home_event_is_tap_strip, PAGE_TAP_STRIP},
        {gsp_home_event_is_hold_in_ack, PAGE_TAP_HOLD_ACK},
        {gsp_home_event_is_hold_pf_recheck, PAGE_TAP_HOLD_RECHECK},
        {gsp_home_event_is_tap_mo_sw, PAGE_TAP_VOICE_SWITCH},
        {gsp_home_event_is_tap_mo_test, PAGE_TAP_VOICE_TEST},
        {gsp_home_event_is_tap_mo_refresh, PAGE_TAP_REFRESH},
        {gsp_home_event_is_tap_mo_pair, PAGE_TAP_PAIR},
    };
    if (event == NULL || out == NULL) {
        return false;
    }
    *out = (page_tap_t) {
        .kind = PAGE_TAP_NONE
    };
    for (size_t i = 0; i < COUNT(SINGLE); ++i) {
        if (SINGLE[i].is(event)) {
            out->kind = SINGLE[i].kind;
            return true;
        }
    }
    return find_tap(event, SY_HROW_TAP, COUNT(SY_HROW_TAP), PAGE_TAP_HOST_ROW, out) ||
           find_tap(event, SY_SROW_TAP, COUNT(SY_SROW_TAP), PAGE_TAP_SERVICE_ROW, out) ||
           find_tap(event, AL_OPEN_TAP, COUNT(AL_OPEN_TAP), PAGE_TAP_OPEN_CARD, out) ||
           find_tap(event, AL_RROW_TAP, COUNT(AL_RROW_TAP), PAGE_TAP_RESOLVED_ROW, out) ||
           find_tap(event, RD_TAP, COUNT(RD_TAP), PAGE_TAP_PROFILE_ROW, out) ||
           find_tap(event, VOLUME, COUNT(VOLUME), PAGE_TAP_VOLUME, out);
}

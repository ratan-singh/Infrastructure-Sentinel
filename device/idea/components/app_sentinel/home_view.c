// SPDX-License-Identifier: Apache-2.0
/* Binds the Home view state and the takeover to the generated scene API
 * (ui/main.json, written by ui/gen_home.py). Port of the per-frame updates of
 * sentinel_home.lua, the Home chrome of main.lua and T.update of sentinel_alert.lua:
 * what to colour how. Only differences reach GSP. */

#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "bundle_gsp.h"
#include "caption_font.h"
#include "home_view.h"
#include "sentinel_palette.h"

/* Ring geometry (sentinel_home.lua). GSP angles run clockwise from twelve o'clock;
 * Lua's run from three, so its AT = -30 (two o'clock) is 60 here. */
#define RING_AT_DEG 60
#define HOST_GAP_DEG 4
#define SERVICE_GAP_DEG 3
#define FULL_TURN_DEG 360
#define ACCENT_TURN_MS 14400 /* 1 degree per 40 ms, as the Lua turn. */
/* Authored defaults of ui/main.json (see AUTHORED DEFAULTS in ui/gen_home.py):
 * the binder starts from them instead of sending every property once. */
#define AUTHORED_RING_START RING_AT_DEG

typedef esp_gsp_err_t (*set_int_fn)(esp_gsp_handle_t, int32_t);
typedef esp_gsp_err_t (*set_rgb_fn)(esp_gsp_handle_t, uint32_t);
typedef esp_gsp_err_t (*set_bool_fn)(esp_gsp_handle_t, bool);
typedef esp_gsp_err_t (*set_text_fn)(esp_gsp_handle_t, const char *);

/* The scene has SENTINEL_RING_MAX (24) slots per ring, named <ring><index>. */
#define EACH_SLOT(M, r) \
    M(r, 0) M(r, 1) M(r, 2) M(r, 3) M(r, 4) M(r, 5) M(r, 6) M(r, 7) M(r, 8) M(r, 9) M(r, 10) M(r, 11) \
    M(r, 12) M(r, 13) M(r, 14) M(r, 15) M(r, 16) M(r, 17) M(r, 18) M(r, 19) M(r, 20) M(r, 21) M(r, 22) M(r, 23)
#define SLOT_START(r, i) gsp_home_##r##i##_set_start_angle,
#define SLOT_VALUE(r, i) gsp_home_##r##i##_set_value,
#define SLOT_COLOR(r, i) gsp_home_theme_set_##r##i##_rgb888,
#define RING_SETTERS(r)                                                  \
    static const set_int_fn r##_start[] = {EACH_SLOT(SLOT_START, r)}; \
    static const set_int_fn r##_value[] = {EACH_SLOT(SLOT_VALUE, r)}; \
    static const set_rgb_fn r##_color[] = {EACH_SLOT(SLOT_COLOR, r)};

/* h = host ring, s = service ring; g = glow under a segment, s = the segment. */
RING_SETTERS(hg)
RING_SETTERS(hs)
RING_SETTERS(sg)
RING_SETTERS(ss)
_Static_assert(sizeof(hs_start) / sizeof(hs_start[0]) == SENTINEL_RING_MAX, "scene ring slots");

/* Colour variants of one text-bound label, in ui/gen_home.py order. */
static const set_text_fn PILL[] = {gsp_home_pill_accent_set_text, gsp_home_pill_warn_set_text,
                                   gsp_home_pill_crit_set_text, gsp_home_pill_faint_set_text
                                  };
enum { PILL_ACCENT, PILL_WARN, PILL_CRIT, PILL_FAINT };
static const set_text_fn BIG[] = {gsp_home_big_live_set_text, gsp_home_big_dim_set_text};
static const set_text_fn OF[] = {gsp_home_of_live_set_text, gsp_home_of_dim_set_text};
static const set_text_fn CHIP[] = {gsp_home_chip_ok_set_text, gsp_home_chip_warn_set_text,
                                   gsp_home_chip_crit_set_text, gsp_home_chip_none_set_text
                                  };
static const set_text_fn NAME[] = {gsp_home_name_crit_set_text, gsp_home_name_warn_set_text,
                                   gsp_home_name_none_set_text
                                  };
static const set_text_fn VOICE[] = {gsp_home_voice_on_set_text, gsp_home_voice_off_set_text};
/* Setup guide lines: muted, then accent (a setting's name or the server). */
static const set_text_fn GUIDE[SENTINEL_SETUP_LINES][2] = {
    {gsp_home_setup0_muted_set_text, gsp_home_setup0_accent_set_text},
    {gsp_home_setup1_muted_set_text, gsp_home_setup1_accent_set_text},
    {gsp_home_setup2_muted_set_text, gsp_home_setup2_accent_set_text},
    {gsp_home_setup3_muted_set_text, gsp_home_setup3_accent_set_text},
};
#define CAPTION "SYSTEMS" /* Over the centre count; the guide takes its place. */
#define READOUT_SETTERS(key) \
    {gsp_home_##key##_ok_set_text, gsp_home_##key##_warn_set_text, gsp_home_##key##_crit_set_text, \
     gsp_home_##key##_none_set_text}
static const set_text_fn READOUT[SENTINEL_READOUT_COUNT][4] = {
    READOUT_SETTERS(hosts), READOUT_SETTERS(services), READOUT_SETTERS(ready),
};
static const set_text_fn FOOT[] = {gsp_home_foot_faint_set_text, gsp_home_foot_warn_set_text,
                                   gsp_home_foot_crit_set_text, gsp_home_foot_muted_set_text,
                                   gsp_home_foot_ok_set_text
                                  };
enum { FOOT_FAINT, FOOT_WARN, FOOT_CRIT, FOOT_MUTED, FOOT_OK };

/* The takeover (ui/gen_home.py takeover()). Its texts, in this order: */
static const set_text_fn TAKEOVER_TEXT[] = {gsp_home_tk_state_set_text, gsp_home_tk_heading_set_text,
                                            gsp_home_tk_subject_set_text, gsp_home_tk_caption0_set_text,
                                            gsp_home_tk_caption1_set_text, gsp_home_tk_close_set_text
                                           };
enum { TK_STATE, TK_HEADING, TK_SUBJECT, TK_CAPTION0, TK_CAPTION1, TK_CLOSE, TK_TEXTS };
_Static_assert(TK_CAPTION1 - TK_CAPTION0 + 1 == SENTINEL_TAKEOVER_LINES, "takeover caption lines");
/* The caption lines' left edge: one block centred on the screen (TK_CAPTION_X in gen_home.py). */
static const set_int_fn TAKEOVER_CAPTION_X[SENTINEL_TAKEOVER_LINES] = {gsp_home_tk_caption0_set_x,
                                                                       gsp_home_tk_caption1_set_x
                                                                      };
#define TK_SCREEN_W 480
#define TK_CAPTION_X 20

/* The waveform: while Sentinel speaks each bar swings between its height in
 * 09-takeover.png (sentinel_alert.lua's travelling WAVE at one moment) and the one
 * half a turn later, so the picture moves like the Lua wave; GSP plays it on its own. */
#define WAVE_BARS 16
#define TK_CY 176      /* The waveform's centre line (TK_CY in gen_home.py). */
#define WAVE_FLAT 4    /* Bar height while not speaking. */
#define WAVE_HALF_MS 960 /* Half of the Lua wave's turn: 16 steps of 120 ms. */
static const uint8_t WAVE_FROM[WAVE_BARS] = {6, 8, 14, 24, 34, 46, 58, 66, 72, 66, 52, 60, 44, 30, 20, 12};
#define EACH_BAR(M) M(0) M(1) M(2) M(3) M(4) M(5) M(6) M(7) M(8) M(9) M(10) M(11) M(12) M(13) M(14) M(15)
#define BAR_PLAY_H(i) gsp_home_wave##i##_play_h,
#define BAR_PLAY_Y(i) gsp_home_wave##i##_play_y,
#define BAR_STOP_H(i) gsp_home_wave##i##_stop_h,
#define BAR_STOP_Y(i) gsp_home_wave##i##_stop_y,
#define BAR_SET_H(i) gsp_home_wave##i##_set_h,
#define BAR_SET_Y(i) gsp_home_wave##i##_set_y,
typedef esp_gsp_err_t (*play_fn)(esp_gsp_handle_t, int32_t, int32_t, const esp_gsp_animation_config_t *);
typedef esp_gsp_err_t (*stop_fn)(esp_gsp_handle_t);
static const play_fn WAVE_PLAY[2][WAVE_BARS] = {{EACH_BAR(BAR_PLAY_H)}, {EACH_BAR(BAR_PLAY_Y)}};
static const stop_fn WAVE_STOP[2][WAVE_BARS] = {{EACH_BAR(BAR_STOP_H)}, {EACH_BAR(BAR_STOP_Y)}};
static const set_int_fn WAVE_SET[2][WAVE_BARS] = {{EACH_BAR(BAR_SET_H)}, {EACH_BAR(BAR_SET_Y)}};
/* GSP runs at most CONFIG_ESP_GSP_MAX_ANIMATIONS (32) at once: the bars take 32, so
 * Home's turning arc stops before they start and turns again only once they are still. */
#define COUNT(a) (sizeof(a) / sizeof((a)[0]))

typedef enum { PROP_INT, PROP_RGB, PROP_BOOL, PROP_TEXT, PROP_SPIN, PROP_WAVE_H, PROP_WAVE_Y } prop_kind_t;

typedef struct {
    uint8_t kind;   /* prop_kind_t */
    bool care;      /* false: any value will do (a hidden segment's angle) */
    bool known;     /* have is what the scene shows */
    uint16_t group; /* applied together within one flush */
    uint16_t text;  /* PROP_TEXT: slot in text_want/text_have; PROP_WAVE_*: the bar */
    int32_t want;
    int32_t have;
    union {
        set_int_fn i;
        set_rgb_fn rgb;
        set_bool_fn b;
        set_text_fn t;
    } set;
} prop_t;

/* Props per ring slot: glow start/value/colour, then segment start/value/colour. */
enum { SLOT_GLOW = 0, SLOT_SEG = 3, SLOT_PROPS = 6 };
enum { ARC_START = 0, ARC_VALUE = 1, ARC_COLOR = 2 };

#define RING_PROPS (2 * SENTINEL_RING_MAX * SLOT_PROPS)
#define PROP_MAX (RING_PROPS + 64 + 2 * WAVE_BARS + 16)
#define TEXT_MAX 56

struct home_view {
    esp_gsp_handle_t ui;
    size_t count;
    size_t texts;
    uint16_t group;
    bool overflow; /* The tables below outgrew PROP_MAX/TEXT_MAX: a programming error. */
    /* First prop of each element, in paint-priority order of the flush. */
    uint16_t pill, accent, big, of, chip, guide, callout, voice, readout[SENTINEL_READOUT_COUNT], foot, badge;
    uint16_t host_ring, service_ring;
    uint16_t takeover, takeover_shown, wave; /* Texts and controls, the root's visibility, the bars. */
    bool live, covered;                      /* The accent turns only while live and not covered. */
    prop_t prop[PROP_MAX + 1]; /* The last entry absorbs writes after an overflow. */
    char text_want[TEXT_MAX][SENTINEL_TEXT_MAX];
    char text_have[TEXT_MAX][SENTINEL_TEXT_MAX];
};

/* Building the property table ------------------------------------------------------- */

static uint16_t add(home_view_t *v, prop_kind_t kind)
{
    if (v->count >= PROP_MAX || (kind == PROP_TEXT && v->texts >= TEXT_MAX)) {
        v->overflow = true;
        return PROP_MAX;
    }
    prop_t *p = &v->prop[v->count];
    *p = (prop_t) {
        .kind = (uint8_t)kind, .group = v->group
    };
    if (kind == PROP_TEXT) {
        p->text = (uint16_t)v->texts++;
        p->known = true; /* Authored empty; text_have starts zeroed. */
    }
    return (uint16_t)v->count++;
}

/* The scene already shows value: nothing to send until it changes. */
static void assume(home_view_t *v, int32_t value)
{
    prop_t *p = &v->prop[v->count - 1];
    p->known = true;
    p->have = value;
}

static void add_int(home_view_t *v, set_int_fn fn)
{
    v->prop[add(v, PROP_INT)].set.i = fn;
}

static void add_rgb(home_view_t *v, set_rgb_fn fn)
{
    v->prop[add(v, PROP_RGB)].set.rgb = fn;
}

static uint16_t add_texts(home_view_t *v, const set_text_fn *fns, size_t n)
{
    const uint16_t first = (uint16_t)v->count;
    for (size_t i = 0; i < n; ++i) {
        v->prop[add(v, PROP_TEXT)].set.t = fns[i];
    }
    return first;
}

static void add_ring(home_view_t *v, uint16_t *first, const set_int_fn *glow_start, const set_int_fn *glow_value,
                     const set_rgb_fn *glow_color, const set_int_fn *seg_start, const set_int_fn *seg_value,
                     const set_rgb_fn *seg_color)
{
    *first = (uint16_t)v->count;
    for (size_t i = 0; i < SENTINEL_RING_MAX; ++i) {
        v->group++;
        add_int(v, glow_start[i]);
        assume(v, AUTHORED_RING_START);
        add_int(v, glow_value[i]);
        assume(v, 0);
        add_rgb(v, glow_color[i]);
        add_int(v, seg_start[i]);
        assume(v, AUTHORED_RING_START);
        add_int(v, seg_value[i]);
        assume(v, i == 0 ? FULL_TURN_DEG : 0); /* Slot 0: the full grey ring. */
        add_rgb(v, seg_color[i]);
    }
}

/* The takeover first: when it appears it paints over everything, so it goes out
 * before Home's own updates; its texts before the root is shown. */
static void build_takeover(home_view_t *v)
{
    v->group++;
    v->takeover = add_texts(v, TAKEOVER_TEXT, COUNT(TAKEOVER_TEXT));
    v->prop[add(v, PROP_BOOL)].set.b = gsp_home_tk_hold_set_visible;
    assume(v, true);
    v->prop[add(v, PROP_BOOL)].set.b = gsp_home_tk_open_set_visible;
    assume(v, true);
    for (size_t i = 0; i < SENTINEL_TAKEOVER_LINES; ++i) {
        add_int(v, TAKEOVER_CAPTION_X[i]);
        assume(v, TK_CAPTION_X);
    }
    v->group++;
    v->takeover_shown = (uint16_t)v->count;
    v->prop[add(v, PROP_BOOL)].set.b = gsp_home_takeover_set_visible;
    assume(v, false);

    v->group++; /* Home's accent arc, here so that it stops before the bars start. */
    v->accent = (uint16_t)v->count;
    add_rgb(v, gsp_home_theme_set_accent_rgb888);
    add(v, PROP_SPIN);
    assume(v, false); /* Nothing plays at start. */

    v->wave = (uint16_t)v->count;
    for (uint16_t i = 0; i < WAVE_BARS; ++i) {
        v->group++; /* A bar's height and top start together. */
        v->prop[add(v, PROP_WAVE_H)].text = i;
        assume(v, false);
        v->prop[add(v, PROP_WAVE_Y)].text = i;
        assume(v, false);
    }
}

static void build(home_view_t *v)
{
    build_takeover(v);
    v->group++;
    v->pill = add_texts(v, PILL, COUNT(PILL));
    add_rgb(v, gsp_home_theme_set_pill_bg_rgb888);
    add_rgb(v, gsp_home_theme_set_pill_line_rgb888);
    add_rgb(v, gsp_home_theme_set_pill_dot_rgb888);

    v->group++;
    v->big = add_texts(v, BIG, COUNT(BIG));
    v->group++;
    v->of = add_texts(v, OF, COUNT(OF));
    v->group++;
    v->chip = add_texts(v, CHIP, COUNT(CHIP));
    add_rgb(v, gsp_home_theme_set_chip_bg_rgb888);
    add_rgb(v, gsp_home_theme_set_chip_line_rgb888);

    v->group++; /* Caption, guide title and lines change together. */
    v->guide = (uint16_t)v->count;
    v->prop[add(v, PROP_TEXT)].set.t = gsp_home_caption_set_text;
    v->prop[add(v, PROP_TEXT)].set.t = gsp_home_setup_title_set_text;
    for (size_t i = 0; i < SENTINEL_SETUP_LINES; ++i) {
        add_texts(v, GUIDE[i], COUNT(GUIDE[i]));
    }

    v->group++;
    v->callout = add_texts(v, NAME, COUNT(NAME));
    v->prop[add(v, PROP_TEXT)].set.t = gsp_home_detail_set_text;
    v->prop[add(v, PROP_BOOL)].set.b = gsp_home_leader_set_visible;
    assume(v, false);
    add_rgb(v, gsp_home_theme_set_lead_rgb888);

    v->group++;
    v->voice = add_texts(v, VOICE, COUNT(VOICE));
    for (size_t i = 0; i < SENTINEL_READOUT_COUNT; ++i) {
        v->group++;
        v->readout[i] = add_texts(v, READOUT[i], COUNT(READOUT[i]));
    }
    v->group++;
    v->foot = add_texts(v, FOOT, COUNT(FOOT));
    v->group++;
    v->badge = (uint16_t)v->count;
    v->prop[add(v, PROP_BOOL)].set.b = gsp_home_badge_set_visible;
    assume(v, false);
    add_rgb(v, gsp_home_theme_set_badge_rgb888);
    v->prop[add(v, PROP_TEXT)].set.t = gsp_home_badge_n_set_text;

    add_ring(v, &v->host_ring, hg_start, hg_value, hg_color, hs_start, hs_value, hs_color);
    add_ring(v, &v->service_ring, sg_start, sg_value, sg_color, ss_start, ss_value, ss_color);
}

/* Wanted values ---------------------------------------------------------------------- */

static void want(home_view_t *v, size_t index, int32_t value)
{
    v->prop[index].want = value;
    v->prop[index].care = true;
}

static void dont_care(home_view_t *v, size_t index)
{
    v->prop[index].care = false;
}

static void want_text(home_view_t *v, size_t index, const char *text)
{
    prop_t *p = &v->prop[index];
    char *dst = v->text_want[p->text];
    size_t len = strlen(text); /* View strings are terminated and already fit. */
    len = len < SENTINEL_TEXT_MAX - 1 ? len : SENTINEL_TEXT_MAX - 1;
    memcpy(dst, text, len);
    dst[len] = '\0';
    p->care = true;
}

/* Text in the variant of the wanted colour; the others empty (and so invisible). */
static void want_variant(home_view_t *v, size_t first, size_t count, size_t selected, const char *text)
{
    for (size_t i = 0; i < count; ++i) {
        want_text(v, first + i, i == selected ? text : "");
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
    switch (level) {
    case SENTINEL_LEVEL_OK:
        return SENTINEL_C_ACCENT_BG;
    case SENTINEL_LEVEL_WARN:
        return SENTINEL_C_WARN_BG;
    case SENTINEL_LEVEL_CRIT:
        return SENTINEL_C_CRIT_BG;
    default:
        return SENTINEL_C_NONE_BG;
    }
}

/* A chip's border (set_chip): the accent line when normal. */
static uint32_t level_line(sentinel_level_t level)
{
    switch (level) {
    case SENTINEL_LEVEL_OK:
        return SENTINEL_C_ACCENT_LINE;
    case SENTINEL_LEVEL_WARN:
        return SENTINEL_C_WARN_LINE;
    case SENTINEL_LEVEL_CRIT:
        return SENTINEL_C_CRIT_LINE;
    default:
        return SENTINEL_C_LINE;
    }
}

/* Variant order ok, warn, crit, none (chip and readouts). */
static size_t level_variant(sentinel_level_t level)
{
    switch (level) {
    case SENTINEL_LEVEL_OK:
        return 0;
    case SENTINEL_LEVEL_WARN:
        return 1;
    case SENTINEL_LEVEL_CRIT:
        return 2;
    default:
        return 3;
    }
}

static int32_t floor_div10(int32_t x)
{
    return x >= 0 ? x / 10 : -((-x + 9) / 10);
}

/* Segment i of n (segments()): equal parts with a gap, the first centred on two
 * o'clock; one full ring when n <= 1. Tenths of a degree, rounded to whole ones. */
static void slot_span(unsigned n, unsigned i, unsigned gap, int32_t *start, int32_t *span)
{
    const unsigned slots = n > 0 ? n : 1;
    const int32_t mid = RING_AT_DEG * 10 + (int32_t)(i * FULL_TURN_DEG * 10U / slots);
    int32_t half = FULL_TURN_DEG * 10 / 2;
    if (slots > 1) {
        half = (int32_t)(FULL_TURN_DEG * 10U / 2U / slots) - (int32_t)gap * 5;
        half = half < 10 ? 10 : half;
    }
    const int32_t a0 = floor_div10(mid - half + 5);
    const int32_t a1 = floor_div10(mid + half + 5);
    *span = a1 - a0;
    *start = ((a0 % FULL_TURN_DEG) + FULL_TURN_DEG) % FULL_TURN_DEG;
}

/* paint(): healthy in the ring's own colour, a problem in its level's colour with
 * the glow under it, no data in the tick grey. */
static void set_ring(home_view_t *v, uint16_t first, uint8_t count, const sentinel_level_t *levels, unsigned gap,
                     uint32_t ok_color)
{
    const unsigned shown = count > 0 ? count : 1;
    for (unsigned i = 0; i < SENTINEL_RING_MAX; ++i) {
        const size_t slot = first + (size_t)i * SLOT_PROPS;
        if (i >= shown) {
            for (size_t arc = SLOT_GLOW; arc <= SLOT_SEG; arc += SLOT_SEG) {
                dont_care(v, slot + arc + ARC_START);
                want(v, slot + arc + ARC_VALUE, 0);
                dont_care(v, slot + arc + ARC_COLOR);
            }
            continue;
        }
        int32_t start;
        int32_t span;
        slot_span(count, i, gap, &start, &span);
        const sentinel_level_t level = count > 0 ? levels[i] : SENTINEL_LEVEL_NONE;
        const bool problem = level == SENTINEL_LEVEL_WARN || level == SENTINEL_LEVEL_CRIT;
        const uint32_t color = level == SENTINEL_LEVEL_OK ? ok_color
                               : level == SENTINEL_LEVEL_NONE ? SENTINEL_C_TICK : level_color(level);
        want(v, slot + SLOT_SEG + ARC_START, start);
        want(v, slot + SLOT_SEG + ARC_VALUE, span);
        want(v, slot + SLOT_SEG + ARC_COLOR, (int32_t)color);
        if (problem) {
            want(v, slot + SLOT_GLOW + ARC_START, start);
            want(v, slot + SLOT_GLOW + ARC_VALUE, span);
            want(v, slot + SLOT_GLOW + ARC_COLOR, (int32_t)level_color(level));
        } else {
            dont_care(v, slot + SLOT_GLOW + ARC_START);
            want(v, slot + SLOT_GLOW + ARC_VALUE, 0);
            dont_care(v, slot + SLOT_GLOW + ARC_COLOR);
        }
    }
}

/* The LIVE pill (chrome()): LIVE in the accent, STALE and SETUP amber, NO DATA red,
 * WAITING grey. */
static void set_pill(home_view_t *v, sentinel_conn_t conn)
{
    static const struct {
        const char *word;
        size_t variant;
        uint32_t dot, bg, line;
    } PILLS[] = {
        [SENTINEL_CONN_SETUP] = {"SETUP", PILL_WARN, SENTINEL_C_WARN, SENTINEL_C_WARN_BG, SENTINEL_C_WARN_LINE},
        [SENTINEL_CONN_WAITING] = {"WAITING", PILL_FAINT, SENTINEL_C_FAINT, SENTINEL_C_NONE_BG, SENTINEL_C_LINE},
        [SENTINEL_CONN_NO_DATA] = {"NO DATA", PILL_CRIT, SENTINEL_C_CRIT, SENTINEL_C_CRIT_BG, SENTINEL_C_CRIT_LINE},
        [SENTINEL_CONN_STALE] = {"STALE", PILL_WARN, SENTINEL_C_WARN, SENTINEL_C_WARN_BG, SENTINEL_C_WARN_LINE},
        [SENTINEL_CONN_LIVE] = {"LIVE", PILL_ACCENT, SENTINEL_C_ACCENT, SENTINEL_C_ACCENT_BG, SENTINEL_C_ACCENT_LINE},
    };
    const size_t i = (size_t)conn < COUNT(PILLS) ? (size_t)conn : SENTINEL_CONN_WAITING;
    want_variant(v, v->pill, COUNT(PILL), PILLS[i].variant, PILLS[i].word);
    want(v, v->pill + COUNT(PILL), (int32_t)PILLS[i].bg);
    want(v, v->pill + COUNT(PILL) + 1, (int32_t)PILLS[i].line);
    want(v, v->pill + COUNT(PILL) + 2, (int32_t)PILLS[i].dot);
}

static void set_callout(home_view_t *v, const sentinel_home_view_t *s)
{
    const size_t name_variant = s->callout.name_level == SENTINEL_LEVEL_CRIT ? 0
                                : s->callout.name_level == SENTINEL_LEVEL_WARN ? 1 : 2;
    want_variant(v, v->callout, COUNT(NAME), name_variant, s->callout.visible ? s->callout.name : "");
    want_text(v, v->callout + COUNT(NAME), s->callout.visible ? s->callout.detail : "");
    const size_t leader = v->callout + COUNT(NAME) + 1; /* visibility, then colour */
    want(v, leader, s->callout.leader);
    if (s->callout.leader) {
        const uint32_t lead = s->callout.leader_level == SENTINEL_LEVEL_NONE ? SENTINEL_C_FAINT
                              : level_color(s->callout.leader_level);
        want(v, leader + 1, (int32_t)lead);
    } else {
        dont_care(v, leader + 1);
    }
}

/* The setup guide replaces the SYSTEMS caption while it is shown. */
static void set_guide(home_view_t *v, const sentinel_home_view_t *s)
{
    const bool on = s->setup.visible;
    want_text(v, v->guide, on ? "" : CAPTION);
    want_text(v, v->guide + 1, on ? s->setup.title : "");
    for (size_t i = 0; i < SENTINEL_SETUP_LINES; ++i) {
        const size_t first = v->guide + 2 + i * COUNT(GUIDE[0]); /* After caption and title. */
        want_variant(v, first, COUNT(GUIDE[i]), s->setup.strong[i] ? 1 : 0, on ? s->setup.line[i] : "");
    }
}

void home_view_set(home_view_t *v, const sentinel_home_view_t *s)
{
    if (v == NULL || s == NULL) {
        return;
    }
    set_pill(v, s->conn);

    want(v, v->accent, (int32_t)(s->live ? SENTINEL_C_ACCENT : SENTINEL_C_FAINT));
    v->live = s->live;

    want_variant(v, v->big, COUNT(BIG), s->live ? 0 : 1, s->big);
    want_variant(v, v->of, COUNT(OF), s->live ? 0 : 1, s->of_text);
    want_variant(v, v->chip, COUNT(CHIP), level_variant(s->chip_level), s->chip);
    want(v, v->chip + COUNT(CHIP), (int32_t)level_bg(s->chip_level));
    want(v, v->chip + COUNT(CHIP) + 1, (int32_t)level_line(s->chip_level));

    set_guide(v, s);
    set_callout(v, s);
    want_variant(v, v->voice, COUNT(VOICE), s->voice_on ? 0 : 1, s->voice);
    for (size_t i = 0; i < SENTINEL_READOUT_COUNT; ++i) {
        want_variant(v, v->readout[i], COUNT(READOUT[i]), level_variant(s->readout[i].level),
                     s->readout[i].text);
    }
    const size_t foot = s->footer_muted ? FOOT_MUTED : s->footer_level == SENTINEL_LEVEL_CRIT ? FOOT_CRIT
                        : s->footer_level == SENTINEL_LEVEL_WARN ? FOOT_WARN
                        : s->footer_level == SENTINEL_LEVEL_OK ? FOOT_OK : FOOT_FAINT;
    want_variant(v, v->foot, COUNT(FOOT), foot, s->footer);

    const bool badge = s->open_incidents > 0;
    want(v, v->badge, badge);
    if (badge) {
        char count[8];
        snprintf(count, sizeof(count), "%u", (unsigned)s->open_incidents);
        want(v, v->badge + 1, (int32_t)(s->badge_level == SENTINEL_LEVEL_CRIT ? SENTINEL_C_CRIT : SENTINEL_C_WARN));
        want_text(v, v->badge + 2, count);
    } else {
        dont_care(v, v->badge + 1);
        want_text(v, v->badge + 2, "");
    }

    set_ring(v, v->host_ring, s->host_count, s->host_level, HOST_GAP_DEG, SENTINEL_C_ICE);
    set_ring(v, v->service_ring, s->service_count, s->service_level, SERVICE_GAP_DEG, SENTINEL_C_STEEL);
}

/* Width of text in the caption's face, in 1/64 px (unknown characters as '?'). */
static uint32_t caption_width(const char *text)
{
    uint32_t width = 0;
    for (; *text != '\0'; ++text) {
        const char c = *text >= CAPTION_ADVANCE_FIRST && *text <= CAPTION_ADVANCE_LAST ? *text : '?';
        width += CAPTION_ADVANCE[c - CAPTION_ADVANCE_FIRST];
    }
    return width;
}

/* text_mid() of a wrapped label: the widest line sizes the block, centred on the screen. */
static int32_t caption_left(const sentinel_takeover_view_t *t)
{
    uint32_t widest = 0;
    for (size_t i = 0; i < SENTINEL_TAKEOVER_LINES; ++i) {
        const uint32_t w = caption_width(t->caption[i]);
        widest = w > widest ? w : widest;
    }
    const int32_t px = (int32_t)((widest + (1U << CAPTION_ADVANCE_SHIFT) - 1) >> CAPTION_ADVANCE_SHIFT);
    const int32_t left = (TK_SCREEN_W - px) / 2;
    return left < 0 ? 0 : left > TK_SCREEN_W / 2 ? TK_SCREEN_W / 2 : left;
}

void home_view_set_takeover(home_view_t *v, const sentinel_takeover_view_t *t)
{
    if (v == NULL || t == NULL) {
        return;
    }
    const bool shown = t->visible;
    if (shown) {
        const char *texts[TK_TEXTS] = {t->state, t->heading, t->subject, t->caption[0], t->caption[1], t->close};
        for (size_t i = 0; i < TK_TEXTS; ++i) {
            want_text(v, v->takeover + i, texts[i]);
        }
        want(v, v->takeover + TK_TEXTS, t->can_ack);
        want(v, v->takeover + TK_TEXTS + 1, t->can_open);
        const int32_t left = caption_left(t);
        for (size_t i = 0; i < SENTINEL_TAKEOVER_LINES; ++i) {
            want(v, v->takeover + TK_TEXTS + 2 + i, left);
        }
    } else {
        for (size_t i = 0; i < TK_TEXTS + 2 + SENTINEL_TAKEOVER_LINES; ++i) {
            dont_care(v, v->takeover + i); /* Hidden: whatever it showed last is fine. */
        }
    }
    want(v, v->takeover_shown, shown);
    for (size_t i = 0; i < 2 * WAVE_BARS; ++i) {
        want(v, v->wave + i, shown && t->speaking);
    }
    v->covered = shown; /* Home's turning arc rests under it (see spin_wanted). */
}

/* Sending ------------------------------------------------------------------------- */

/* The accent turns while live, not covered, and once every bar is still in the scene. */
static void spin_wanted(home_view_t *v)
{
    bool still = true;
    for (size_t i = 0; i < 2 * WAVE_BARS; ++i) {
        const prop_t *p = &v->prop[v->wave + i];
        still = still && p->known && p->have == 0;
    }
    want(v, v->accent + 1, v->live && !v->covered && still);
}

/* GSP commands one update sends: a bar that stops is stopped, then set. */
static size_t cost(const prop_t *p)
{
    return (p->kind == PROP_WAVE_H || p->kind == PROP_WAVE_Y) && p->want == 0 ? 2 : 1;
}

/* A bar swings while Sentinel speaks (forever, until replaced) or lies flat. */
static esp_gsp_err_t send_wave(home_view_t *v, const prop_t *p)
{
    const unsigned bar = p->text;
    const unsigned axis = p->kind == PROP_WAVE_H ? 0 : 1;
    if (p->want == 0) {
        const esp_gsp_err_t err = WAVE_STOP[axis][bar](v->ui);
        return err != ESP_GSP_OK ? err : WAVE_SET[axis][bar](v->ui, axis == 0 ? WAVE_FLAT : TK_CY - WAVE_FLAT / 2);
    }
    const int32_t from = WAVE_FROM[bar], to = WAVE_FROM[(bar + WAVE_BARS / 2) % WAVE_BARS];
    const esp_gsp_animation_config_t swing = {
        .duration_ms = WAVE_HALF_MS, .iterations = 0, .alternate = true, .ease = ESP_GSP_EASE_IN_OUT,
    };
    return axis == 0 ? WAVE_PLAY[0][bar](v->ui, from, to, &swing)
           : WAVE_PLAY[1][bar](v->ui, TK_CY - from / 2, TK_CY - to / 2, &swing);
}

static bool pending(const home_view_t *v, const prop_t *p)
{
    if (!p->care) {
        return false;
    }
    if (!p->known) {
        return true;
    }
    if (p->kind == PROP_TEXT) {
        return strcmp(v->text_want[p->text], v->text_have[p->text]) != 0;
    }
    return p->want != p->have;
}

static esp_gsp_err_t send(home_view_t *v, prop_t *p)
{
    switch (p->kind) {
    case PROP_INT:
        return p->set.i(v->ui, p->want);
    case PROP_RGB:
        return p->set.rgb(v->ui, (uint32_t)p->want);
    case PROP_BOOL:
        return p->set.b(v->ui, p->want != 0);
    case PROP_TEXT:
        return p->set.t(v->ui, v->text_want[p->text]);
    case PROP_SPIN: {
        if (p->want == 0) {
            return gsp_home_accent_stop_start_angle(v->ui);
        }
        const esp_gsp_animation_config_t turn = {
            .duration_ms = ACCENT_TURN_MS, .iterations = 0, .ease = ESP_GSP_EASE_LINEAR,
        };
        return gsp_home_accent_play_start_angle(v->ui, 0, FULL_TURN_DEG - 1, &turn);
    }
    case PROP_WAVE_H:
    case PROP_WAVE_Y:
        return send_wave(v, p);
    default:
        return ESP_GSP_ERR_INVALID_ARG;
    }
}

size_t home_view_flush(home_view_t *v, size_t budget, esp_gsp_err_t *out_error)
{
    if (v == NULL) {
        return 0;
    }
    spin_wanted(v);
    size_t left = budget;
    size_t waiting = 0;
    bool failed = false;
    for (size_t i = 0; i < v->count;) {
        size_t end = i;
        size_t group_pending = 0;
        while (end < v->count && v->prop[end].group == v->prop[i].group) {
            group_pending += pending(v, &v->prop[end]) ? cost(&v->prop[end]) : 0;
            end++;
        }
        if (group_pending > left && left < budget) {
            /* Never split a group across frames: wait for the next flush. A group
             * larger than the whole budget goes out alone with a fresh budget. */
            waiting += group_pending;
            left = 0;
            i = end;
            continue;
        }
        for (size_t k = i; k < end; ++k) {
            prop_t *p = &v->prop[k];
            if (!pending(v, p)) {
                continue;
            }
            left = left > cost(p) ? left - cost(p) : 0;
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
            if (p->kind == PROP_TEXT) {
                memcpy(v->text_have[p->text], v->text_want[p->text], SENTINEL_TEXT_MAX);
            }
        }
        i = end;
    }
    return waiting;
}

home_view_t *home_view_create(esp_gsp_handle_t ui)
{
    home_view_t *v = calloc(1, sizeof(*v));
    if (v == NULL) {
        return NULL;
    }
    v->ui = ui;
    build(v);
    if (v->overflow) {
        free(v);
        return NULL;
    }
    return v;
}

void home_view_destroy(home_view_t *view)
{
    free(view);
}

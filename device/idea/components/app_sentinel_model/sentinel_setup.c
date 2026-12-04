// SPDX-License-Identifier: Apache-2.0
/* The setup guide: what Home says while the board is not showing Sentinel's data
 * yet (ADR-0023): a title and up to four short lines inside the inner ring, a state
 * word in the chip and one hint or problem in the footer. The fixed lines are
 * written to fit the inner ring (the guide layout in ui/gen_home.py); text that
 * comes from the link is cut to GUIDE_CHARS. */

#include <stdio.h>
#include <string.h>

#include "sentinel_model_priv.h"

#define GUIDE_CHARS 20 /* Link text on a guide line: fits the narrowest one. */
#define FOOTER_PX 420  /* one_line(foot, chars(420, "xs")), as Home's footer. */

typedef enum {
    GUIDE_TEXT = 0, /* Fixed text. */
    GUIDE_DETAIL,   /* The link's detail (server host, Wi-Fi reason), first letter upper case. */
    GUIDE_RETRY,    /* "Retrying in 12 s" while a retry is scheduled. */
} guide_kind_t;

typedef struct {
    guide_kind_t kind;
    bool strong; /* Accent: a setting's name or the server. */
    const char *text;
} guide_line_t;

typedef struct {
    const char *chip;
    sentinel_level_t chip_level;
    const char *title;
    guide_line_t line[SENTINEL_SETUP_LINES];
    const char *hint;            /* Footer without a problem; NULL shows the version. */
    sentinel_level_t hint_level; /* NONE = faint. */
    sentinel_level_t problem_level;
} guide_t;

#define TEXT(t) {GUIDE_TEXT, false, (t)}
#define KEY(t) {GUIDE_TEXT, true, (t)}
#define DETAIL(strong) {GUIDE_DETAIL, (strong), NULL}
#define RETRY {GUIDE_RETRY, false, NULL}
#define BLANK TEXT("")

/* Amber asks for a setting, red reports a refusal or a failure, grey is progress. */
static const guide_t GUIDES[SENTINEL_SETUP_COUNT] = {
    [SENTINEL_SETUP_UNCONFIGURED] = {
        "NOT CONFIGURED", SENTINEL_LEVEL_WARN, "SET UP SENTINEL",
        {TEXT("Vibe Mode > Settings"), TEXT("> Shared information:"), KEY("sentinel_server"), KEY("sentinel_code")},
        "Get both from Sentinel: Admin > Boards > Pair a board", SENTINEL_LEVEL_NONE, SENTINEL_LEVEL_CRIT,
    },
    [SENTINEL_SETUP_SERVER_INVALID] = {
        "BAD SERVER ADDRESS", SENTINEL_LEVEL_WARN, "CHECK SERVER",
        {TEXT("sentinel_server must"), TEXT("be an http address"), TEXT("such as"), KEY("http://10.0.0.5:8710")},
        "Vibe Mode > Settings > Shared information", SENTINEL_LEVEL_NONE, SENTINEL_LEVEL_WARN,
    },
    [SENTINEL_SETUP_NEED_CODE] = {
        "NOT PAIRED", SENTINEL_LEVEL_WARN, "PAIR THIS BOARD",
        {TEXT("Create a pairing code"), TEXT("in the dashboard, save"), TEXT("it in Vibe Mode as"), KEY("sentinel_code")},
        "Sentinel dashboard: Admin > Boards > Pair a board", SENTINEL_LEVEL_NONE, SENTINEL_LEVEL_WARN,
    },
    [SENTINEL_SETUP_NO_WIFI] = {
        "NO WI-FI SAVED", SENTINEL_LEVEL_WARN, "SET UP WI-FI",
        {TEXT("Join a Wi-Fi network"), TEXT("in Vibe Mode settings,"), TEXT("then open Sentinel"), TEXT("again")},
        "Sentinel uses the Wi-Fi saved in Vibe Mode", SENTINEL_LEVEL_NONE, SENTINEL_LEVEL_CRIT,
    },
    [SENTINEL_SETUP_WIFI_JOINING] = {
        "CONNECTING", SENTINEL_LEVEL_NONE, "JOINING WI-FI",
        {TEXT("Connecting to the"), TEXT("network saved in"), TEXT("Vibe Mode"), BLANK},
        NULL, SENTINEL_LEVEL_NONE, SENTINEL_LEVEL_WARN,
    },
    [SENTINEL_SETUP_WIFI_FAILED] = {
        "WI-FI FAILED", SENTINEL_LEVEL_CRIT, "CHECK WI-FI",
        {DETAIL(false), RETRY, TEXT("Check the Wi-Fi in"), TEXT("Vibe Mode settings")},
        "Sentinel uses the Wi-Fi saved in Vibe Mode", SENTINEL_LEVEL_WARN, SENTINEL_LEVEL_WARN,
    },
    [SENTINEL_SETUP_PAIRING] = {
        "PAIRING", SENTINEL_LEVEL_NONE, "PAIRING",
        {TEXT("Sending the code to"), DETAIL(true), RETRY, BLANK},
        "Exchanging sentinel_code for a device token", SENTINEL_LEVEL_NONE, SENTINEL_LEVEL_WARN,
    },
    [SENTINEL_SETUP_CODE_REJECTED] = {
        "CODE REJECTED", SENTINEL_LEVEL_CRIT, "NEW CODE NEEDED",
        {TEXT("Create a new code in"), TEXT("the dashboard, save"), TEXT("it in Vibe Mode as"), KEY("sentinel_code")},
        "Code rejected or expired - create a new one in the dashboard", SENTINEL_LEVEL_CRIT, SENTINEL_LEVEL_CRIT,
    },
    [SENTINEL_SETUP_TOKEN_REJECTED] = {
        "TOKEN REJECTED", SENTINEL_LEVEL_CRIT, "PAIR AGAIN",
        {TEXT("Sentinel no longer"), TEXT("accepts this board."), TEXT("Save a new code as"), KEY("sentinel_code")},
        "Token rejected (HTTP 401) - create a new code to pair again", SENTINEL_LEVEL_CRIT, SENTINEL_LEVEL_CRIT,
    },
};

bool sentinel_setup_shown(const sentinel_model_t *model)
{
    switch (model->setup.state) {
    case SENTINEL_SETUP_READY:
        return false;
    case SENTINEL_SETUP_WIFI_JOINING:
    case SENTINEL_SETUP_WIFI_FAILED:
        return !model->has_summary;
    default:
        return true;
    }
}

/* One guide line of link text: printable ASCII on one line, cut to fit. */
static void link_text(char *dst, size_t size, const char *src, bool capital)
{
    sentinel_clean_text(dst, size, src, SIZE_MAX, size - 1);
    for (char *c = dst; *c != '\0'; ++c) {
        if (*c == '\n') {
            *c = ' ';
        }
    }
    sentinel_one_line(dst, GUIDE_CHARS);
    if (capital && dst[0] >= 'a' && dst[0] <= 'z') {
        dst[0] = (char)(dst[0] - 'a' + 'A');
    }
}

static void retry_text(const sentinel_setup_status_t *setup, int64_t now_ms, char *dst, size_t size)
{
    if (setup->retry_at_ms <= 0) {
        dst[0] = '\0';
    } else if (setup->retry_at_ms <= now_ms) {
        snprintf(dst, size, "Retrying now");
    } else {
        char in[16];
        /* Round up, so the countdown never shows "0 s" before the try. */
        sentinel_age_text(in, sizeof(in), setup->retry_at_ms - now_ms + 999);
        snprintf(dst, size, "Retrying in %s", in);
    }
}

void sentinel_setup_view(const sentinel_model_t *model, int64_t now_ms, sentinel_home_view_t *out)
{
    const sentinel_setup_status_t *setup = &model->setup;
    const guide_t *guide = &GUIDES[setup->state < SENTINEL_SETUP_COUNT ? setup->state : SENTINEL_SETUP_UNCONFIGURED];
    if (guide->title == NULL) { /* READY has no guide. */
        return;
    }
    out->setup.visible = true;
    snprintf(out->setup.title, sizeof(out->setup.title), "%s", guide->title);
    for (size_t i = 0; i < SENTINEL_SETUP_LINES; ++i) {
        const guide_line_t *line = &guide->line[i];
        char *dst = out->setup.line[i];
        const size_t size = sizeof(out->setup.line[i]);
        out->setup.strong[i] = line->strong;
        switch (line->kind) {
        case GUIDE_DETAIL:
            link_text(dst, size, setup->detail, !line->strong);
            break;
        case GUIDE_RETRY:
            retry_text(setup, now_ms, dst, size);
            break;
        default:
            snprintf(dst, size, "%s", line->text);
            break;
        }
    }

    /* The centre count makes no sense yet: the guide takes its place. */
    out->big[0] = '\0';
    out->of_text[0] = '\0';
    snprintf(out->chip, sizeof(out->chip), "%s", guide->chip);
    out->chip_level = guide->chip_level;

    char footer[SENTINEL_TEXT_MAX];
    if (setup->problem[0] != '\0') {
        snprintf(footer, sizeof(footer), "%s", setup->problem);
        out->footer_level = guide->problem_level;
    } else if (guide->hint != NULL) {
        snprintf(footer, sizeof(footer), "%s", guide->hint);
        out->footer_level = guide->hint_level;
    } else {
        snprintf(footer, sizeof(footer), "v%s", sentinel_model_version());
        out->footer_level = SENTINEL_LEVEL_NONE;
    }
    sentinel_clean_text(out->footer, sizeof(out->footer), footer, SIZE_MAX, sizeof(out->footer) - 1);
    sentinel_one_line(out->footer, sentinel_chars(FOOTER_PX, SENTINEL_CHAR_W_XS));
}

bool sentinel_setup_chip(const sentinel_model_t *model, const char **text, sentinel_level_t *level)
{
    const sentinel_setup_t state = model->setup.state < SENTINEL_SETUP_COUNT ? model->setup.state
                                   : SENTINEL_SETUP_UNCONFIGURED;
    if (!sentinel_setup_shown(model) || GUIDES[state].title == NULL) {
        return false;
    }
    *text = GUIDES[state].chip;
    *level = GUIDES[state].chip_level;
    return true;
}

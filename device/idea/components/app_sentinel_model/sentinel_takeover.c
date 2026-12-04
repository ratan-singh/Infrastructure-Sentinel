// SPDX-License-Identifier: Apache-2.0
/* The takeover (console v3, ADR-0022): a port of V.alert in sentinel_voice.lua and
 * T.update in sentinel_alert.lua. While the board speaks a critical alert, and for
 * SENTINEL_TAKEOVER_LINGER_MS after it was spoken completely, the whole screen shows
 * it, unless that batch was dismissed. The heading and subject come from Sentinel's
 * screen line exactly as the Lua patterns read it:
 *
 *   "CRITICAL x"                  CRITICAL ALERT          x
 *   "CRITICAL x (escalated)"      ESCALATED TO CRITICAL   x
 *   "WARNING x (again)"           CRITICAL AGAIN          x
 *   "REMINDER x - still CRITICAL" REMINDER - STILL CRITICAL x
 */

#include <stdio.h>
#include <string.h>

#include "sentinel_model_priv.h"

#define SUBJECT_PX 420    /* fit(subject, 420, "n") */
#define CAPTION_PX 400    /* wrapped(said, 400, "sm", 2) */
#define TEXT_LIMIT 300    /* fit: clean_text(value, 300) */
#define SAID_LIMIT 800    /* wrapped: clean_text(value, 800) */
#define LINES_SEEN 3      /* Enough to know whether the sentence needs "...". */

/* Lua's %u, %a and %s in the C locale. */
static bool is_upper(char c)
{
    return c >= 'A' && c <= 'Z';
}

static bool is_alpha(char c)
{
    return is_upper(c) || (c >= 'a' && c <= 'z');
}

static bool is_space(char c)
{
    return c == ' ' || (c >= '\t' && c <= '\r');
}

/* text:match("^(%u+)%s+(.+)$"): the leading word and the rest, or false. */
static bool split_kind(const char *text, char *kind, size_t kind_size, const char **rest)
{
    size_t k = 0;
    while (is_upper(text[k])) {
        k++;
    }
    size_t w = k;
    while (k > 0 && is_space(text[w])) {
        w++;
    }
    if (k == 0 || w == k) {
        return false;
    }
    if (text[w] == '\0') {
        if (w - k < 2) {
            return false;
        }
        w--; /* %s+ gives one back so that .+ matches the last blank. */
    }
    snprintf(kind, kind_size, "%.*s", (int)k, text);
    *rest = text + w;
    return true;
}

/* text:match("%((%a+)%)$"): the word in brackets at the end, or "". */
static void bracket_suffix(const char *text, char *out, size_t size)
{
    const size_t n = strlen(text);
    out[0] = '\0';
    if (n < 3 || text[n - 1] != ')') {
        return;
    }
    size_t j = n - 1;
    while (j > 0 && is_alpha(text[j - 1])) {
        j--;
    }
    if (j < n - 1 && j > 0 && text[j - 1] == '(') {
        snprintf(out, size, "%.*s", (int)(n - 1 - j), text + j);
    }
}

/* Index where a run of blanks ending at end starts (end when there is none). */
static size_t blanks_before(const char *s, size_t end)
{
    while (end > 0 && is_space(s[end - 1])) {
        end--;
    }
    return end;
}

/* gsub("%s+%-%s+still%s+%u+$", "") */
static void strip_still(char *s)
{
    const size_t n = strlen(s);
    size_t u = n;
    while (u > 0 && is_upper(s[u - 1])) {
        u--;
    }
    const size_t w1 = blanks_before(s, u);
    if (u == n || w1 == u || w1 < 5 || strncmp(s + w1 - 5, "still", 5) != 0) {
        return;
    }
    const size_t w2 = blanks_before(s, w1 - 5);
    if (w2 == w1 - 5 || w2 == 0 || s[w2 - 1] != '-') {
        return;
    }
    const size_t w3 = blanks_before(s, w2 - 1);
    if (w3 == w2 - 1) {
        return;
    }
    s[w3] = '\0';
}

/* gsub("%s+%(%a+%)$", "") */
static void strip_bracket(char *s)
{
    const size_t n = strlen(s);
    if (n < 4 || s[n - 1] != ')') {
        return;
    }
    size_t j = n - 1;
    while (j > 0 && is_alpha(s[j - 1])) {
        j--;
    }
    if (j == n - 1 || j == 0 || s[j - 1] != '(') {
        return;
    }
    const size_t w = blanks_before(s, j - 1);
    if (w < j - 1) {
        s[w] = '\0';
    }
}

/* One emitted line of B.wrap, kept if among the first LINES_SEEN. */
typedef struct {
    char line[LINES_SEEN][SENTINEL_TEXT_MAX];
    size_t count;     /* Lines emitted. */
    size_t last_text; /* 1 + index of the last non-empty line (0: none). */
} wrap_t;

static void emit(wrap_t *w, const char *text, size_t len)
{
    if (w->count < LINES_SEEN) {
        snprintf(w->line[w->count], SENTINEL_TEXT_MAX, "%.*s", (int)len, text);
    }
    w->count++;
    if (len > 0) {
        w->last_text = w->count;
    }
}

/* B.wrap(text, width): words packed into lines; a word longer than a line is cut. */
static void wrap(wrap_t *w, const char *text, size_t width)
{
    const char *para = text;
    for (;;) {
        const char *end = strchr(para, '\n');
        const size_t para_len = end != NULL ? (size_t)(end - para) : strlen(para);
        char line[SENTINEL_TEXT_MAX];
        size_t line_len = 0;
        for (size_t i = 0; i < para_len;) {
            if (is_space(para[i])) {
                i++;
                continue;
            }
            const char *word = para + i;
            size_t word_len = 0;
            while (i < para_len && !is_space(para[i])) {
                i++;
                word_len++;
            }
            while (word_len > width) {
                if (line_len > 0) {
                    emit(w, line, line_len);
                    line_len = 0;
                }
                emit(w, word, width);
                word += width;
                word_len -= width;
            }
            if (line_len == 0) {
                memcpy(line, word, word_len);
                line_len = word_len;
            } else if (line_len + 1 + word_len <= width) {
                line[line_len++] = ' ';
                memcpy(line + line_len, word, word_len);
                line_len += word_len;
            } else {
                emit(w, line, line_len);
                memcpy(line, word, word_len);
                line_len = word_len;
            }
        }
        emit(w, line, line_len);
        if (end == NULL) {
            return;
        }
        para = end + 1;
    }
}

/* B.wrapped(said, 400, "sm", 2): two lines at most, the second ending in "..." if cut. */
static void caption(const char *said, char out[SENTINEL_TAKEOVER_LINES][SENTINEL_TEXT_MAX])
{
    const size_t width = sentinel_chars(CAPTION_PX, SENTINEL_CHAR_W_SM);
    char text[SENTINEL_VOICE_SAID_MAX];
    sentinel_clean_text(text, sizeof(text), said, SIZE_MAX, SAID_LIMIT);
    wrap_t w = {0};
    wrap(&w, text, width < SENTINEL_TEXT_MAX ? width : SENTINEL_TEXT_MAX - 1);
    const size_t lines = w.last_text > 1 ? w.last_text : 1; /* Trailing blank lines dropped. */
    for (size_t i = 0; i < SENTINEL_TAKEOVER_LINES && i < lines; ++i) {
        memcpy(out[i], w.line[i], SENTINEL_TEXT_MAX);
    }
    if (lines > SENTINEL_TAKEOVER_LINES) {
        char *last = out[SENTINEL_TAKEOVER_LINES - 1];
        strncat(last, " ...", SENTINEL_TEXT_MAX - strlen(last) - 1);
        sentinel_one_line(last, width);
    }
}

static void heading_and_subject(const char *text, sentinel_takeover_view_t *out)
{
    char kind[SENTINEL_VOICE_TEXT_MAX] = "";
    const char *rest = NULL;
    const bool has_kind = split_kind(text, kind, sizeof(kind), &rest);
    char suffix[SENTINEL_VOICE_TEXT_MAX];
    bracket_suffix(text, suffix, sizeof(suffix));
    const char *heading = has_kind && strcmp(kind, "REMINDER") == 0 ? "REMINDER - STILL CRITICAL"
                          : strcmp(suffix, "escalated") == 0 ? "ESCALATED TO CRITICAL"
                          : strcmp(suffix, "again") == 0 ? "CRITICAL AGAIN" : "CRITICAL ALERT";
    snprintf(out->heading, sizeof(out->heading), "%s", heading);

    char subject[SENTINEL_VOICE_TEXT_MAX];
    snprintf(subject, sizeof(subject), "%s", has_kind ? rest : text);
    strip_still(subject);
    strip_bracket(subject);
    for (char *c = subject; *c != '\0'; ++c) {
        *c = (char)(*c >= 'a' && *c <= 'z' ? *c - 'a' + 'A' : *c);
    }
    sentinel_clean_text(out->subject, sizeof(out->subject), subject, SIZE_MAX,
                        TEXT_LIMIT < sizeof(out->subject) ? TEXT_LIMIT : sizeof(out->subject) - 1);
    sentinel_one_line(out->subject, sentinel_chars(SUBJECT_PX, SENTINEL_CHAR_W_N));
}

void sentinel_model_takeover(const sentinel_model_t *model, int64_t now_ms, sentinel_takeover_view_t *out)
{
    if (model == NULL || out == NULL) {
        return;
    }
    memset(out, 0, sizeof(*out));
    const sentinel_voice_status_t *v = &model->voice;
    const sentinel_voice_alert_t *alert = NULL;
    if (v->speaking && v->now.level == SENTINEL_LEVEL_CRIT) {
        alert = &v->now;
        out->speaking = true;
    } else if (v->has_last && v->last_ok && v->last.level == SENTINEL_LEVEL_CRIT &&
               now_ms - v->last_at_ms < SENTINEL_TAKEOVER_LINGER_MS) {
        alert = &v->last;
    }
    if (alert == NULL || strcmp(alert->key, model->dismissed) == 0) {
        return;
    }
    out->visible = true;
    snprintf(out->state, sizeof(out->state), "%s", out->speaking ? "SENTINEL IS SPEAKING" : "SENTINEL SAID");
    heading_and_subject(alert->text, out);
    if (alert->said[0] != '\0') {
        caption(alert->said, out->caption);
    }
    snprintf(out->key, sizeof(out->key), "%s", alert->key);
    snprintf(out->incident, sizeof(out->incident), "%s", alert->incident);
    out->can_open = alert->incident[0] != '\0';
    out->can_ack = out->can_open && sentinel_model_live(model, now_ms);
    snprintf(out->close, sizeof(out->close), "%s", out->can_ack ? "LATER" : "CLOSE");
}

// SPDX-License-Identifier: Apache-2.0
/* Text helpers ported from sentinel_base.lua: everything that reaches the screen
 * is printable ASCII (the fonts are ASCII subsets) and cut to fit. */

#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "sentinel_model_priv.h"

#define ELLIPSIS "..."
#define ELLIPSIS_LEN 3

void sentinel_clean_text(char *dst, size_t dst_size, const char *src, size_t len, size_t limit)
{
    if (dst_size == 0) {
        return;
    }
    if (src == NULL) {
        src = "-";
        len = 1;
    }
    if (len == SIZE_MAX) {
        len = strlen(src);
    }
    if (limit >= dst_size) {
        limit = dst_size - 1;
    }
    const bool cut = len > limit;
    const size_t keep = cut ? (limit > ELLIPSIS_LEN ? limit - ELLIPSIS_LEN : 0) : len;
    for (size_t i = 0; i < keep; ++i) {
        const unsigned char c = (unsigned char)src[i];
        dst[i] = (c >= 32 && c <= 126) || c == '\n' ? (char)c : '?';
    }
    size_t end = keep;
    if (cut) {
        for (size_t i = 0; i < ELLIPSIS_LEN && end < limit; ++i) {
            dst[end++] = '.';
        }
    }
    dst[end] = '\0';
}

void sentinel_one_line(char *text, size_t width)
{
    const size_t len = strlen(text);
    if (len <= width) {
        return;
    }
    const size_t keep = width > ELLIPSIS_LEN ? width - ELLIPSIS_LEN : 0;
    memcpy(text + keep, ELLIPSIS, ELLIPSIS_LEN);
    text[keep + ELLIPSIS_LEN] = '\0';
}

void sentinel_age_text(char *dst, size_t dst_size, int64_t age_ms)
{
    const long long s = (age_ms > 0 ? age_ms : 0) / 1000;
    if (s < 60) {
        snprintf(dst, dst_size, "%lld s", s);
    } else if (s < 3600) {
        snprintf(dst, dst_size, "%lld min", s / 60);
    } else {
        snprintf(dst, dst_size, "%lld h", s / 3600);
    }
}

size_t sentinel_chars(unsigned px, unsigned char_w_tenths)
{
    const size_t n = (size_t)px * 10U / char_w_tenths;
    return n < 4 ? 4 : n;
}

void sentinel_http_problem(char *dst, size_t dst_size, int status, const char *error)
{
    char text[SENTINEL_PROBLEM_MAX];
    switch (status) {
    case 401:
        snprintf(text, sizeof(text), "Device token rejected (HTTP 401) - pair the board again");
        break;
    case 403:
        snprintf(text, sizeof(text), "Device token not allowed here (HTTP 403)");
        break;
    case 404:
        snprintf(text, sizeof(text), "Not found on Sentinel (HTTP 404)");
        break;
    case 409:
        snprintf(text, sizeof(text), "Already done or resolved (HTTP 409)");
        break;
    case 429:
        snprintf(text, sizeof(text), "Too many actions - wait a minute (HTTP 429)");
        break;
    case 503:
        snprintf(text, sizeof(text), "Sentinel cannot read its database (HTTP 503)");
        break;
    case 0: {
        char reason[51];
        sentinel_clean_text(reason, sizeof(reason), error != NULL ? error : "no connection", SIZE_MAX,
                            sizeof(reason) - 1);
        snprintf(text, sizeof(text), "Cannot reach Sentinel: %s", reason);
        break;
    }
    default:
        snprintf(text, sizeof(text), "Sentinel answered HTTP %d", status);
        break;
    }
    sentinel_clean_text(dst, dst_size, text, SIZE_MAX, dst_size - 1);
}

void sentinel_fit(char *dst, size_t dst_size, const char *text, unsigned px, unsigned char_w_tenths)
{
    sentinel_clean_text(dst, dst_size, text, SIZE_MAX, dst_size - 1);
    for (char *c = dst; *c != '\0'; ++c) {
        *c = *c == '\n' ? ' ' : *c; /* One line. */
    }
    sentinel_one_line(dst, sentinel_chars(px, char_w_tenths));
}

void sentinel_upper(char *text)
{
    for (; *text != '\0'; ++text) {
        if (*text >= 'a' && *text <= 'z') {
            *text = (char)(*text - 'a' + 'A');
        }
    }
}

/* wrap() and wrapped() of sentinel_base.lua: words to width characters per line (a word
 * longer than a line is cut into pieces), paragraphs at newlines. */
typedef struct {
    char (*lines)[SENTINEL_TEXT_MAX];
    size_t keep;  /* Lines stored: max_lines + 1, to know what was cut. */
    size_t total; /* Lines produced. */
    long last;    /* Index of the last non-empty line, or -1. */
} wrap_out_t;

static void emit(wrap_out_t *out, const char *text, size_t len)
{
    if (out->total < out->keep) {
        len = len < SENTINEL_TEXT_MAX - 1 ? len : SENTINEL_TEXT_MAX - 1;
        memcpy(out->lines[out->total], text, len);
        out->lines[out->total][len] = '\0';
    }
    if (len > 0) {
        out->last = (long)out->total;
    }
    out->total++;
}

uint8_t sentinel_wrap(const char *text, size_t width, uint8_t max_lines, char lines[][SENTINEL_TEXT_MAX])
{
    char clean[801];
    sentinel_clean_text(clean, sizeof(clean), text, SIZE_MAX, 800);
    width = width < 1 ? 1 : width > SENTINEL_TEXT_MAX - 1 ? SENTINEL_TEXT_MAX - 1 : width;
    max_lines = max_lines < 1 ? 1 : max_lines;
    wrap_out_t out = {.lines = lines, .keep = max_lines, .last = -1};
    char line[SENTINEL_TEXT_MAX];
    const char *p = clean;
    for (;;) {
        const char *para_end = strchr(p, '\n');
        const char *end = para_end != NULL ? para_end : p + strlen(p);
        size_t used = 0;
        const char *w = p;
        while (w < end) {
            while (w < end && *w == ' ') {
                ++w;
            }
            if (w >= end) {
                break;
            }
            const char *we = w;
            while (we < end && *we != ' ') {
                ++we;
            }
            size_t wlen = (size_t)(we - w);
            while (wlen > width) {
                if (used > 0) {
                    emit(&out, line, used);
                    used = 0;
                }
                emit(&out, w, width);
                w += width;
                wlen -= width;
            }
            if (used == 0) {
                memcpy(line, w, wlen);
                used = wlen;
            } else if (used + 1 + wlen <= width) {
                line[used++] = ' ';
                memcpy(line + used, w, wlen);
                used += wlen;
            } else {
                emit(&out, line, used);
                memcpy(line, w, wlen);
                used = wlen;
            }
            w = we;
        }
        emit(&out, line, used);
        if (para_end == NULL) {
            break;
        }
        p = para_end + 1;
    }
    /* Trailing empty lines go; at least one line stays. */
    size_t count = out.last >= 0 ? (size_t)out.last + 1 : 1;
    if (out.last < 0) {
        lines[0][0] = '\0';
    }
    if (count > max_lines) {
        char cut[SENTINEL_TEXT_MAX + 4];
        snprintf(cut, sizeof(cut), "%s ...", lines[max_lines - 1]);
        sentinel_one_line(cut, width);
        snprintf(lines[max_lines - 1], SENTINEL_TEXT_MAX, "%s", cut);
        count = max_lines;
    }
    return (uint8_t)count;
}

static bool is_alpha(char c)
{
    return (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z');
}

static bool is_digit(char c)
{
    return c >= '0' && c <= '9';
}

static bool is_space(char c)
{
    return c == ' ' || c == '\t' || c == '\n' || c == '\r' || c == '\f' || c == '\v';
}

/* "%d+%.?%d*%%" at s: the number's length (without the %), or 0. */
static size_t number_percent(const char *s)
{
    size_t n = 0;
    while (is_digit(s[n])) {
        ++n;
    }
    if (n == 0) {
        return 0;
    }
    if (s[n] == '.') {
        ++n;
    }
    while (is_digit(s[n])) {
        ++n;
    }
    return s[n] == '%' ? n : 0;
}

static void copy_part(char *dst, size_t size, const char *src, size_t len)
{
    if (dst == NULL || size == 0) {
        return;
    }
    len = len < size - 1 ? len : size - 1;
    memcpy(dst, src, len);
    dst[len] = '\0';
}

bool sentinel_parse_metric(const char *text, char *value, size_t value_size, double *value_num, char *clear,
                           size_t clear_size, double *clear_num, char *name, size_t name_size)
{
    const char *s = text != NULL ? text : "";
    copy_part(value, value_size, "", 0);
    copy_part(clear, clear_size, "", 0);
    copy_part(name, name_size, "", 0);
    /* name, value = s:match("([%a][%a ]-)%s+(%d+%.?%d*)%%"): the leftmost start, the shortest name. */
    const char *found = NULL;
    size_t found_len = 0;
    for (const char *start = s; *start != '\0' && found == NULL; ++start) {
        if (!is_alpha(*start)) {
            continue;
        }
        for (const char *k = start + 1;; ++k) {
            if (is_space(*k)) {
                const char *d = k;
                while (is_space(*d)) {
                    ++d;
                }
                const size_t n = number_percent(d);
                if (n > 0) {
                    copy_part(name, name_size, start, (size_t)(k - start));
                    found = d;
                    found_len = n;
                    break;
                }
            }
            if (!(is_alpha(*k) || *k == ' ')) {
                break;
            }
        }
    }
    if (found == NULL) {
        /* value = s:match("(%d+%.?%d*)%%") */
        for (const char *d = s; *d != '\0'; ++d) {
            const size_t n = is_digit(*d) ? number_percent(d) : 0;
            if (n > 0) {
                found = d;
                found_len = n;
                break;
            }
        }
    }
    if (found == NULL) {
        return false;
    }
    char number[24];
    copy_part(number, sizeof(number), found, found_len);
    copy_part(value, value_size, found, found_len);
    if (value_num != NULL) {
        *value_num = strtod(number, NULL);
    }
    /* clear = s:match("<%s*(%d+%.?%d*)%%") */
    for (const char *c = strchr(s, '<'); c != NULL; c = strchr(c + 1, '<')) {
        const char *d = c + 1;
        while (is_space(*d)) {
            ++d;
        }
        const size_t n = number_percent(d);
        if (n > 0) {
            copy_part(clear, clear_size, d, n);
            if (clear_num != NULL) {
                copy_part(number, sizeof(number), d, n);
                *clear_num = strtod(number, NULL);
            }
            return true;
        }
    }
    if (clear_num != NULL) {
        *clear_num = -1;
    }
    return true;
}

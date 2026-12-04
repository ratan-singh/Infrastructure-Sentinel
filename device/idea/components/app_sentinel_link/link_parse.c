// SPDX-License-Identifier: Apache-2.0
/* Text checks for what the board reads from shared information and from HTTP
 * headers: the server address, the pairing code, Retry-After and the token. Every
 * input is untrusted; nothing here logs or keeps a copy. */

#include <stdio.h>
#include <string.h>

#include "link_core.h"

#ifdef ESP_PLATFORM
#include "mbedtls/platform_util.h"
#endif

#define HTTP_SCHEME "http://"
#define HTTP_SCHEME_LEN 7
#define MAX_LABEL 63
#define MAX_IPV6 45
#define MAX_PORT 65535UL

void link_zeroize(void *buffer, size_t size)
{
    if (buffer == NULL || size == 0) {
        return;
    }
#ifdef ESP_PLATFORM
    mbedtls_platform_zeroize(buffer, size);
#else
    volatile unsigned char *p = buffer;
    while (size-- > 0) {
        *p++ = 0;
    }
#endif
}

static bool is_alpha(char c)
{
    return (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z');
}

static bool is_digit(char c)
{
    return c >= '0' && c <= '9';
}

static bool is_hex(char c)
{
    return is_digit(c) || (c >= 'a' && c <= 'f') || (c >= 'A' && c <= 'F');
}

static char lower(char c)
{
    return c >= 'A' && c <= 'Z' ? (char)(c - 'A' + 'a') : c;
}

/* A DNS name (which includes dotted IPv4): labels of 1..63 letters, digits and
 * inner dashes, separated by single dots. */
static bool host_name_valid(const char *host, size_t len)
{
    if (len == 0 || len > LINK_HOST_MAX - 1) {
        return false;
    }
    size_t label = 0;
    for (size_t i = 0; i < len; ++i) {
        const char c = host[i];
        if (c == '.') {
            if (label == 0 || host[i - 1] == '-') {
                return false;
            }
            label = 0;
            continue;
        }
        if (!(is_alpha(c) || is_digit(c) || c == '-') || (c == '-' && label == 0) || ++label > MAX_LABEL) {
            return false;
        }
    }
    return label > 0 && host[len - 1] != '-';
}

/* [IPv6]: hex digits, colons and dots (an embedded IPv4) only; no zone index. */
static bool ipv6_valid(const char *host, size_t len)
{
    if (len < 4 || len > MAX_IPV6 + 2 || host[0] != '[' || host[len - 1] != ']') {
        return false;
    }
    bool colon = false;
    for (size_t i = 1; i + 1 < len; ++i) {
        colon = colon || host[i] == ':';
        if (!(is_hex(host[i]) || host[i] == ':' || host[i] == '.')) {
            return false;
        }
    }
    return colon;
}

static bool is_blank(char c)
{
    return c == ' ' || c == '\t' || c == '\r' || c == '\n';
}

/* Surrounding blanks (a pasted value's line end too) are not part of a setting. */
static void trim(const char **start, size_t *len)
{
    while (*len > 0 && is_blank(**start)) {
        ++*start;
        --*len;
    }
    while (*len > 0 && is_blank((*start)[*len - 1])) {
        --*len;
    }
}

link_url_err_t link_url_parse(const char *text, link_url_t *out)
{
    if (out == NULL) {
        return LINK_URL_EMPTY;
    }
    memset(out, 0, sizeof(*out));
    if (text == NULL) {
        return LINK_URL_EMPTY;
    }
    const char *s = text;
    size_t len = strnlen(text, LINK_SERVER_MAX);
    if (len >= LINK_SERVER_MAX) {
        return LINK_URL_HOST;
    }
    trim(&s, &len);
    if (len == 0) {
        return LINK_URL_EMPTY;
    }
    for (size_t i = 0; i < len; ++i) {
        const unsigned char c = (unsigned char)s[i];
        if (c <= ' ' || c >= 0x7f || c == '\\' || c == '%' || c == '@' || c == '"' || c == '<' || c == '>') {
            return LINK_URL_CHARS;
        }
    }

    /* Scheme: http:// (any case), or none at all ("10.0.0.5:8710" means http). */
    const char *sep = NULL;
    for (size_t i = 0; i + 2 < len; ++i) {
        if (s[i] == ':' && s[i + 1] == '/' && s[i + 2] == '/') {
            sep = s + i;
            break;
        }
    }
    if (sep != NULL) {
        if ((size_t)(sep - s) != HTTP_SCHEME_LEN - 3) {
            return LINK_URL_SCHEME;
        }
        for (size_t i = 0; i < HTTP_SCHEME_LEN - 3; ++i) {
            if (lower(s[i]) != HTTP_SCHEME[i]) {
                return LINK_URL_SCHEME;
            }
        }
        s += HTTP_SCHEME_LEN;
        len -= HTTP_SCHEME_LEN;
    }

    /* Authority up to '/', '?' or '#'; after it only a single "/". */
    size_t auth = 0;
    while (auth < len && s[auth] != '/' && s[auth] != '?' && s[auth] != '#') {
        ++auth;
    }
    if (auth < len && !(s[auth] == '/' && auth + 1 == len)) {
        return LINK_URL_PATH;
    }
    if (auth == 0) {
        return LINK_URL_HOST;
    }

    /* Host, then an optional :port. */
    size_t host_len;
    if (s[0] == '[') {
        const char *close = memchr(s, ']', auth);
        if (close == NULL) {
            return LINK_URL_HOST;
        }
        host_len = (size_t)(close - s) + 1;
        if (!ipv6_valid(s, host_len)) {
            return LINK_URL_HOST;
        }
    } else {
        const char *colon = memchr(s, ':', auth);
        host_len = colon != NULL ? (size_t)(colon - s) : auth;
        if (!host_name_valid(s, host_len)) {
            return LINK_URL_HOST;
        }
    }
    unsigned long port_value = 0; /* 0: no port given. */
    if (host_len < auth) {
        if (s[host_len] != ':') {
            return LINK_URL_HOST;
        }
        const char *port = s + host_len + 1;
        const size_t port_len = auth - host_len - 1;
        unsigned long value = 0;
        if (port_len == 0 || port_len > 5) {
            return LINK_URL_PORT;
        }
        for (size_t i = 0; i < port_len; ++i) {
            if (!is_digit(port[i])) {
                return LINK_URL_PORT;
            }
            value = value * 10 + (unsigned long)(port[i] - '0');
        }
        if (value == 0 || value > MAX_PORT) {
            return LINK_URL_PORT;
        }
        port_value = value;
    }

    /* "host[:port]" in lower case, the port without leading zeros; then the base. */
    char digits[8] = {0};
    size_t n_digits = 0;
    for (unsigned long v = port_value; v > 0; v /= 10) {
        memmove(digits + 1, digits, n_digits++);
        digits[0] = (char)('0' + v % 10);
    }
    if (host_len + 1 + n_digits >= sizeof(out->host) ||
            HTTP_SCHEME_LEN + host_len + 1 + n_digits >= sizeof(out->base)) {
        return LINK_URL_HOST;
    }
    size_t used = 0;
    for (size_t i = 0; i < host_len; ++i) {
        out->host[used++] = lower(s[i]);
    }
    if (n_digits > 0) {
        out->host[used++] = ':';
        memcpy(out->host + used, digits, n_digits);
        used += n_digits;
    }
    out->host[used] = '\0';
    memcpy(out->base, HTTP_SCHEME, HTTP_SCHEME_LEN);
    memcpy(out->base + HTTP_SCHEME_LEN, out->host, used + 1);
    return LINK_URL_OK;
}

const char *link_url_problem(link_url_err_t err)
{
    switch (err) {
    case LINK_URL_OK:
        return "";
    case LINK_URL_EMPTY:
        return "sentinel_server is empty";
    case LINK_URL_SCHEME:
        return "sentinel_server must start with http://";
    case LINK_URL_HOST:
        return "sentinel_server has no valid host name or address";
    case LINK_URL_PORT:
        return "sentinel_server has an invalid port (1-65535)";
    case LINK_URL_PATH:
        return "sentinel_server must be only http://host:port";
    case LINK_URL_CHARS:
    default:
        return "sentinel_server has characters that are not allowed";
    }
}

link_code_t link_code_normalize(const char *text, char *out)
{
    if (out == NULL) {
        return LINK_CODE_INVALID;
    }
    link_zeroize(out, LINK_CODE_MAX);
    if (text == NULL) {
        return LINK_CODE_MISSING;
    }
    size_t n = 0;
    bool any = false;
    for (const char *p = text; *p != '\0'; ++p) {
        char c = *p;
        if (c == '-' || is_blank(c)) {
            continue;
        }
        any = true;
        c = c >= 'a' && c <= 'z' ? (char)(c - 'a' + 'A') : c;
        c = c == 'O' ? '0' : (c == 'I' || c == 'L') ? '1' : c;
        if (!(is_digit(c) || (c >= 'A' && c <= 'Z')) || n + 1 >= LINK_CODE_MAX) {
            link_zeroize(out, LINK_CODE_MAX);
            return LINK_CODE_INVALID;
        }
        out[n++] = c;
    }
    if (!any) {
        return LINK_CODE_MISSING;
    }
    if (n < LINK_CODE_MIN) {
        link_zeroize(out, LINK_CODE_MAX);
        return LINK_CODE_INVALID;
    }
    return LINK_CODE_OK;
}

int32_t link_parse_retry_after(const char *value)
{
    if (value == NULL) {
        return -1;
    }
    while (*value == ' ' || *value == '\t') {
        ++value;
    }
    int32_t seconds = 0;
    size_t digits = 0;
    for (; is_digit(*value); ++value) {
        if (++digits > 9) {
            return -1;
        }
        seconds = seconds * 10 + (*value - '0');
    }
    while (*value == ' ' || *value == '\t') {
        ++value;
    }
    /* An HTTP date (or anything else) is not trusted: the caller uses its default. */
    return digits > 0 && *value == '\0' ? seconds : -1;
}

bool link_token_valid(const char *token)
{
    if (token == NULL) {
        return false;
    }
    const size_t len = strnlen(token, LINK_TOKEN_MAX);
    if (len < LINK_TOKEN_MIN || len >= LINK_TOKEN_MAX) {
        return false;
    }
    for (size_t i = 0; i < len; ++i) {
        const char c = token[i];
        if (!(is_alpha(c) || is_digit(c) || c == '_' || c == '-' || c == '.')) {
            return false;
        }
    }
    return true;
}

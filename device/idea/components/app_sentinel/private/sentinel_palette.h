// SPDX-License-Identifier: Apache-2.0
#pragma once

/* The instrument palette of console v3 (ADR-0022), exactly as sentinel_base.lua:
 * quiet when normal (ice white and steel on blue-black), amber only for warnings,
 * red only for critical, one pale steel-blue accent for live/selected, grey when
 * data is not live. ui/gen_home.py reads these lines to author ui/main.json, so
 * this file is the single source of the colours; do not add new ones. CARD2 and
 * ALERT_TEXT are the takeover's buttons (sentinel_alert.lua: card2, alert_text); ALERT
 * is the strip of an unacknowledged critical incident (main.lua strip(): C.alert). */

#define SENTINEL_C_BG 0x080b0e
#define SENTINEL_C_CARD 0x10161b
#define SENTINEL_C_CARD2 0x151c22
#define SENTINEL_C_LINE 0x24303a
#define SENTINEL_C_TRACK 0x1d262d
#define SENTINEL_C_TICK 0x33414c
#define SENTINEL_C_TEXT 0xe8eef2
#define SENTINEL_C_MUTED 0x8193a0
#define SENTINEL_C_FAINT 0x56656f
#define SENTINEL_C_STEEL 0x6f808c
#define SENTINEL_C_ICE 0xc9d6df
#define SENTINEL_C_ACCENT 0x8cc8dc
#define SENTINEL_C_ACCENT_BG 0x112129
#define SENTINEL_C_ACCENT_LINE 0x3c6878
#define SENTINEL_C_ACCENT_TEXT 0xd7eef6
#define SENTINEL_C_OK 0xc9d6df
#define SENTINEL_C_WARN 0xf0a830
#define SENTINEL_C_CRIT 0xff5a48
#define SENTINEL_C_NONE 0x56656f
#define SENTINEL_C_OK_BG 0x10161b
#define SENTINEL_C_WARN_BG 0x231a0c
#define SENTINEL_C_CRIT_BG 0x28110e
#define SENTINEL_C_NONE_BG 0x10161b
#define SENTINEL_C_WARN_LINE 0x6b4c17
#define SENTINEL_C_CRIT_LINE 0x7a2c23
#define SENTINEL_C_CRIT_TEXT 0xff8a7c
#define SENTINEL_C_CRIT_PALE 0xffc4bc
#define SENTINEL_C_WARN_TEXT 0xffd28a
#define SENTINEL_C_ALERT 0x3a1410
#define SENTINEL_C_ALERT_TEXT 0xffd2cc
#define SENTINEL_C_WHITE 0xffffff

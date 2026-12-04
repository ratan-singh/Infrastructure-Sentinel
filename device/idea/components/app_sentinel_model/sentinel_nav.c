// SPDX-License-Identifier: Apache-2.0
/* Navigation between the console's screens: main.lua's set_view, back, TAB_OF and
 * view_path, without the screens themselves. */

#include <stdio.h>
#include <string.h>

#include "sentinel_model_priv.h"

void sentinel_nav_init(sentinel_nav_t *nav)
{
    if (nav != NULL) {
        memset(nav, 0, sizeof(*nav));
        nav->view = SENTINEL_VIEW_HOME;
    }
}

bool sentinel_nav_go(sentinel_nav_t *nav, sentinel_view_t view, sentinel_target_kind_t kind, const char *id)
{
    if (nav == NULL || (unsigned)view >= SENTINEL_VIEW_COUNT) {
        return false;
    }
    sentinel_nav_t next = {.view = view};
    switch (view) {
    case SENTINEL_VIEW_SYSTEM:
        if ((kind != SENTINEL_TARGET_HOST && kind != SENTINEL_TARGET_SERVICE) || !sentinel_safe_id(id)) {
            return false;
        }
        next.kind = kind;
        snprintf(next.id, sizeof(next.id), "%s", id);
        break;
    case SENTINEL_VIEW_INCIDENT:
        if (!sentinel_safe_id(id)) {
            return false;
        }
        snprintf(next.id, sizeof(next.id), "%s", id);
        break;
    case SENTINEL_VIEW_PROFILE: {
        /* A profile is found by its safe name (find_item), which is also its re-check path. */
        char name[SENTINEL_PROFILE_NAME_MAX];
        sentinel_safe_name(name, sizeof(name), id);
        if (id == NULL || name[0] == '\0' || strcmp(name, id) != 0) {
            return false;
        }
        snprintf(next.id, sizeof(next.id), "%s", name);
        break;
    }
    default:
        break;
    }
    *nav = next;
    return true;
}

bool sentinel_nav_back(sentinel_nav_t *nav)
{
    if (nav == NULL || nav->view == SENTINEL_VIEW_HOME) {
        return false;
    }
    static const sentinel_view_t PARENT[SENTINEL_VIEW_COUNT] = {
        [SENTINEL_VIEW_SYSTEM] = SENTINEL_VIEW_SYSTEMS,
        [SENTINEL_VIEW_INCIDENT] = SENTINEL_VIEW_INCIDENTS,
        [SENTINEL_VIEW_PROFILE] = SENTINEL_VIEW_READINESS,
    };
    const sentinel_view_t parent = PARENT[nav->view]; /* Unlisted screens go Home (0). */
    sentinel_nav_init(nav);
    nav->view = parent;
    return true;
}

sentinel_tab_t sentinel_nav_tab(const sentinel_nav_t *nav)
{
    static const sentinel_tab_t TAB_OF[SENTINEL_VIEW_COUNT] = {
        [SENTINEL_VIEW_HOME] = SENTINEL_TAB_HOME,         [SENTINEL_VIEW_SYSTEMS] = SENTINEL_TAB_SYSTEMS,
        [SENTINEL_VIEW_SYSTEM] = SENTINEL_TAB_SYSTEMS,     [SENTINEL_VIEW_INCIDENTS] = SENTINEL_TAB_ALERTS,
        [SENTINEL_VIEW_INCIDENT] = SENTINEL_TAB_ALERTS,    [SENTINEL_VIEW_READINESS] = SENTINEL_TAB_READY,
        [SENTINEL_VIEW_PROFILE] = SENTINEL_TAB_READY,      [SENTINEL_VIEW_SETTINGS] = SENTINEL_TAB_MORE,
    };
    return nav != NULL && (unsigned)nav->view < SENTINEL_VIEW_COUNT ? TAB_OF[nav->view] : SENTINEL_TAB_HOME;
}

void sentinel_nav_want(const sentinel_nav_t *nav, sentinel_want_t *out)
{
    if (out == NULL) {
        return;
    }
    memset(out, 0, sizeof(*out));
    out->doc = SENTINEL_DOC_COUNT;
    if (nav == NULL) {
        return;
    }
    switch (nav->view) {
    case SENTINEL_VIEW_HOME:
    case SENTINEL_VIEW_SYSTEMS:
        out->doc = SENTINEL_DOC_SYSTEMS; /* Home and Systems both show the systems list. */
        break;
    case SENTINEL_VIEW_SYSTEM:
        out->doc = SENTINEL_DOC_SYSTEM;
        snprintf(out->subject, sizeof(out->subject), "%s/%s", nav->kind == SENTINEL_TARGET_HOST ? "host" : "service",
                 nav->id);
        break;
    case SENTINEL_VIEW_INCIDENTS:
        out->doc = SENTINEL_DOC_INCIDENTS;
        break;
    case SENTINEL_VIEW_INCIDENT:
        out->doc = SENTINEL_DOC_INCIDENT;
        snprintf(out->subject, sizeof(out->subject), "%s", nav->id);
        break;
    case SENTINEL_VIEW_READINESS:
    case SENTINEL_VIEW_PROFILE:
        out->doc = SENTINEL_DOC_READINESS; /* A profile is read from the list (find_item). */
        break;
    default:
        break; /* More: the summary is enough. */
    }
}

bool sentinel_nav_same(const sentinel_nav_t *a, const sentinel_nav_t *b)
{
    return a != NULL && b != NULL && a->view == b->view && a->kind == b->kind &&
           strncmp(a->id, b->id, sizeof(a->id)) == 0;
}

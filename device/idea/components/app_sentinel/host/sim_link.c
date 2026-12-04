// SPDX-License-Identifier: Apache-2.0
/* The simulator's spoken alerts and actions (see sim_link.h). The voice requests are
 * the device's (sentinel_voice.c decides them); only the transport and the speaker
 * are stand-ins. Acknowledging and re-checking are answered from the fixtures, as
 * Sentinel answers them (the incident as acknowledged; the profile as evaluated). */

#include "sim_link.h"

#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "cJSON.h"

#define TAG "sentinel_backend: "
#define SIM_BOARD "device:sim-board"

static const char *const CHIMES[] = {
    [SENTINEL_CHIME_TEST] = "test", [SENTINEL_CHIME_RESOLVED] = "resolved",
    [SENTINEL_CHIME_WARNING] = "warning", [SENTINEL_CHIME_CRITICAL] = "critical",
};

struct sim_link {
    fixture_source_t *source;
    sim_clock_fn clock;
    sentinel_voice_t voice;
    uint32_t speak_ms;
    bool summary_ok;       /* Voice is asked only once Sentinel answered a summary. */
    bool playing;
    uint32_t play_id;
    int64_t play_end_ms;
    sim_ack_t ack;
    int ack_status;
    bool action_pending;   /* One action at a time, as the link. */
    sentinel_doc_t action_doc;
    int64_t action_at_ms;
    char action_id[SENTINEL_ID_MAX];
    char *action_body;     /* The answer (valid until the next). */
};

sim_link_t *sim_link_create(fixture_source_t *source, sim_clock_fn clock, bool voice_on, uint32_t speak_ms,
                            sim_ack_t ack, int ack_status)
{
    sim_link_t *link = calloc(1, sizeof(*link));
    if (link == NULL) {
        return NULL;
    }
    link->source = source;
    link->clock = clock;
    link->speak_ms = speak_ms;
    link->ack = ack;
    link->ack_status = ack_status;
    sentinel_voice_init(&link->voice, voice_on, SENTINEL_VOICE_DEFAULT_VOLUME);
    return link;
}

/* What the link task does between requests: requests, the player, time limits. */
static void voice_step(sim_link_t *link, int64_t now_ms)
{
    if (link->playing && now_ms >= link->play_end_ms) {
        link->playing = false;
        fprintf(stderr, TAG "voice played %u\n", (unsigned)link->play_id);
        sentinel_voice_played(&link->voice, link->play_id, true, NULL, now_ms);
    }
    sentinel_voice_req_t req;
    while (sentinel_voice_next(&link->voice, &req)) {
        if (req.kind == SENTINEL_VOICE_REQ_REPORT) {
            fprintf(stderr, TAG "voice report %s\n", req.body);
        } else {
            fprintf(stderr, TAG "voice %s %s\n", req.kind == SENTINEL_VOICE_REQ_CLIP ? "clip" : "test", req.path);
        }
        sentinel_voice_sent(&link->voice, req.kind, 200, NULL, now_ms);
    }
    sentinel_voice_play_t play;
    if (sentinel_voice_take_play(&link->voice, now_ms, &play)) {
        fprintf(stderr, TAG "voice play chime=%s clips=%u volume=%u%s\n", CHIMES[play.chime], (unsigned)play.clips,
                (unsigned)play.volume, play.buzz ? " buzz" : "");
        link->playing = true;
        link->play_id = play.id;
        link->play_end_ms = now_ms + link->speak_ms;
    }
    (void)sentinel_voice_check(&link->voice, now_ms);
}

/* POST .../incidents/{id}/ack answers the incident, acknowledged by this board. */
static char *ack_answer(sim_link_t *link)
{
    char name[SENTINEL_ID_MAX + 16];
    size_t len = 0;
    snprintf(name, sizeof(name), "incident-%s.json", link->action_id);
    char *text = fixture_source_load(link->source, name, &len);
    cJSON *root = text != NULL ? cJSON_ParseWithLength(text, len) : NULL;
    free(text);
    if (!cJSON_IsObject(root)) {
        cJSON_Delete(root);
        return NULL;
    }
    cJSON_DeleteItemFromObject(root, "ack_by");
    cJSON_DeleteItemFromObject(root, "can_ack");
    cJSON_AddStringToObject(root, "ack_by", SIM_BOARD);
    cJSON_AddFalseToObject(root, "can_ack");
    cJSON_AddTrueToObject(root, "changed");
    char *out = cJSON_PrintUnformatted(root);
    cJSON_Delete(root);
    return out;
}

/* POST .../readiness/{name}/run answers {"items": [the profile]} (evaluated just now). */
static char *recheck_answer(sim_link_t *link)
{
    size_t len = 0;
    char *text = fixture_source_load(link->source, "readiness.json", &len);
    cJSON *root = text != NULL ? cJSON_ParseWithLength(text, len) : NULL;
    free(text);
    const cJSON *items = cJSON_GetObjectItemCaseSensitive(root, "items");
    const cJSON *list = cJSON_IsArray(items) ? items : NULL;
    const cJSON *found = NULL;
    const cJSON *item;
    cJSON_ArrayForEach(item, list) {
        const cJSON *name = cJSON_GetObjectItemCaseSensitive(item, "name");
        if (cJSON_IsString(name) && strcmp(name->valuestring, link->action_id) == 0) {
            found = item;
        }
    }
    char *out = NULL;
    if (found != NULL) {
        cJSON *copy = cJSON_Duplicate(found, true);
        cJSON_DeleteItemFromObject(copy, "when");
        cJSON_AddStringToObject(copy, "when", "0 s ago");
        cJSON *answer = cJSON_CreateObject();
        cJSON_AddNumberToObject(answer, "v", 1);
        cJSON *array = cJSON_AddArrayToObject(answer, "items");
        cJSON_AddItemToArray(array, copy);
        out = cJSON_PrintUnformatted(answer);
        cJSON_Delete(answer);
    }
    cJSON_Delete(root);
    return out;
}

static bool action_answer(sim_link_t *link, int64_t now_ms, sentinel_reply_t *out)
{
    if (!link->action_pending || now_ms < link->action_at_ms) {
        return false;
    }
    link->action_pending = false;
    free(link->action_body);
    link->action_body = NULL;
    int status = link->ack == SIM_ACK_FAIL ? link->ack_status : 200;
    if (status == 200) {
        link->action_body = link->action_doc == SENTINEL_DOC_ACK ? ack_answer(link) : recheck_answer(link);
        status = link->action_body != NULL ? 200 : 404;
    }
    *out = (sentinel_reply_t) {
        .doc = link->action_doc, .http_status = status, .body = link->action_body,
        .body_len = link->action_body != NULL ? strlen(link->action_body) : 0, .subject = link->action_id,
    };
    if (!fixture_source_up(link->source, now_ms)) {
        *out = (sentinel_reply_t) {
            .doc = link->action_doc, .transport_error = "Wi-Fi not connected", .subject = link->action_id
        };
        status = 0;
    }
    fprintf(stderr, TAG "%s answered %d\n", link->action_doc == SENTINEL_DOC_ACK ? "ack" : "recheck", status);
    return true;
}

bool sim_link_poll(void *ctx, const app_sentinel_poll_t *poll, sentinel_reply_t *out)
{
    sim_link_t *link = ctx;
    if (link == NULL || poll == NULL || out == NULL) {
        return false;
    }
    voice_step(link, poll->now_ms);
    if (action_answer(link, poll->now_ms, out)) {
        return true;
    }
    if (link->summary_ok && sentinel_voice_poll_due(&link->voice, poll->now_ms)) {
        fixture_source_answer(link->source, SENTINEL_DOC_VOICE, poll->now_ms, out);
        sentinel_voice_answer(&link->voice, out->http_status, out->body, out->body_len, out->transport_error,
                              poll->poll_ms, poll->now_ms);
        voice_step(link, poll->now_ms);
        return true;
    }
    if (!fixture_source_poll(link->source, poll, out)) {
        return false;
    }
    if (out->doc == SENTINEL_DOC_SUMMARY && out->http_status == 200) {
        link->summary_ok = true;
    }
    return true;
}

bool sim_link_voice(void *ctx, sentinel_voice_status_t *out)
{
    const sim_link_t *link = ctx;
    if (link == NULL || out == NULL) {
        return false;
    }
    sentinel_voice_status(&link->voice, out);
    return true;
}

bool sim_link_act(void *ctx, const app_sentinel_action_t *action)
{
    sim_link_t *link = ctx;
    if (link == NULL || action == NULL) {
        return false;
    }
    const int64_t now_ms = link->clock();
    switch (action->act) {
    case APP_SENTINEL_ACT_ACK:
    case APP_SENTINEL_ACT_RECHECK:
        if (link->action_pending) {
            return false;
        }
        snprintf(link->action_id, sizeof(link->action_id), "%s", action->id);
        link->action_doc = action->act == APP_SENTINEL_ACT_ACK ? SENTINEL_DOC_ACK : SENTINEL_DOC_RECHECK;
        link->action_pending = true;
        link->action_at_ms = now_ms + (link->ack == SIM_ACK_SLOW ? INT32_MAX : SIM_ACK_DELAY_MS);
        fprintf(stderr, TAG "%s %s\n", action->act == APP_SENTINEL_ACT_ACK ? "ack" : "recheck", link->action_id);
        return true;
    case APP_SENTINEL_ACT_VOICE:
        sentinel_voice_set(&link->voice, action->on, action->volume, now_ms);
        fprintf(stderr, TAG "voice set on=%d volume=%u\n", action->on, (unsigned)action->volume);
        return true;
    case APP_SENTINEL_ACT_VOICE_TEST:
        fprintf(stderr, TAG "voice test asked\n");
        return sentinel_voice_test(&link->voice);
    case APP_SENTINEL_ACT_REFRESH:
        fixture_source_refresh(link->source);
        fprintf(stderr, TAG "refresh\n");
        return true;
    default:
        return false;
    }
}

void sim_link_destroy(sim_link_t *link)
{
    if (link != NULL) {
        free(link->action_body);
        free(link);
    }
}

// SPDX-License-Identifier: Apache-2.0
/* The link core: Wi-Fi joining with backoff, pairing with a one-time code, and
 * polling the device endpoints as main.lua schedules them (an action first, the
 * summary when due, what to say once Sentinel answered, then the shown screen's
 * document). Answers go to the console controller unchanged; the model parses and
 * judges them. ADR-0023, api-v1.md. */

#include <stdio.h>
#include <string.h>

#include "cJSON.h"
#include "link_core.h"

#define NEVER INT64_MAX
#define NO_TIME (-1) /* wifi_next_ms / wifi_attempt_ms: nothing scheduled. */
#define WIFI_DOWN_REASON "Wi-Fi not connected"

/* Small helpers ----------------------------------------------------------------- */

static int64_t min64(int64_t a, int64_t b)
{
    return a < b ? a : b;
}

static int64_t max64(int64_t a, int64_t b)
{
    return a > b ? a : b;
}

/* first << (failures - 1), capped: 1, 2, 4, ... */
static int64_t backoff_ms(uint32_t failures, int64_t first, int64_t cap)
{
    int64_t delay = first;
    for (uint32_t i = 1; i < failures && delay < cap; ++i) {
        delay *= 2;
    }
    return min64(delay, cap);
}

static int64_t retry_after_ms(int32_t retry_after_s)
{
    int64_t s = retry_after_s >= 0 ? retry_after_s : LINK_RETRY_AFTER_DEFAULT_S;
    s = s < 1 ? 1 : s > LINK_RETRY_AFTER_MAX_S ? LINK_RETRY_AFTER_MAX_S : s;
    return s * 1000;
}

static bool same_fp(const uint8_t *a, const uint8_t *b)
{
    uint8_t diff = 0;
    for (size_t i = 0; i < LINK_FP_LEN; ++i) {
        diff |= (uint8_t)(a[i] ^ b[i]);
    }
    return diff == 0;
}

/* Printable ASCII only, cut to size (text from the network goes on screen). */
static void copy_clean(char *dst, size_t size, const char *src)
{
    size_t n = 0;
    for (; src != NULL && src[n] != '\0' && n + 1 < size; ++n) {
        const unsigned char c = (unsigned char)src[n];
        dst[n] = c >= 32 && c <= 126 ? (char)c : '?';
    }
    dst[n] = '\0';
}

static const char *url_for(link_core_t *core, const char *path)
{
    snprintf(core->url_buf, sizeof(core->url_buf), "%s%s", core->url.base, path);
    return core->url_buf;
}

static bool token_for_server(const link_core_t *core)
{
    return core->store.has_token && link_token_valid(core->store.token) &&
           strncmp(core->store.server, core->url.base, sizeof(core->store.server)) == 0;
}

static void forget_code(link_core_t *core)
{
    link_zeroize(core->cfg.code, sizeof(core->cfg.code));
    link_zeroize(core->body_buf, sizeof(core->body_buf));
}

static void idle(link_core_t *core, sentinel_setup_t state, const char *problem)
{
    core->mode = LINK_MODE_IDLE;
    core->idle_state = state;
    copy_clean(core->idle_problem, sizeof(core->idle_problem), problem);
    forget_code(core);
}

static void start_polling(link_core_t *core)
{
    core->mode = LINK_MODE_POLL;
    core->summary_next_ms = core->view_next_ms = 0;
    core->summary_last_ms = core->view_last_ms = -1;
    core->token_rejected = false;
    forget_code(core);
}

/* Setup ------------------------------------------------------------------------- */

void link_core_init(link_core_t *core, const link_ops_t *ops, const link_settings_t *settings,
                    const link_store_t *store, int64_t now_ms)
{
    (void)now_ms;
    memset(core, 0, sizeof(*core));
    core->ops = *ops;
    core->cfg = *settings;
    if (store != NULL) {
        core->store = *store;
    }
    core->poll_ms = LINK_POLL_DEFAULT_MS;
    core->wifi_next_ms = core->wifi_attempt_ms = NO_TIME;
    core->view.doc = SENTINEL_DOC_SYSTEMS; /* Home's document until the controller says otherwise. */
    sentinel_voice_init(&core->voice, core->cfg.voice_on, core->cfg.voice_volume);

    if (core->cfg.server_cfg == LINK_CFG_UNREADABLE) {
        idle(core, SENTINEL_SETUP_UNCONFIGURED, "Shared information unreadable - check Vibe Mode");
        return;
    }
    if (core->cfg.server_cfg == LINK_CFG_MISSING) {
        idle(core, SENTINEL_SETUP_UNCONFIGURED, "");
        return;
    }
    const link_url_err_t err = link_url_parse(core->cfg.server, &core->url);
    if (err == LINK_URL_EMPTY) {
        idle(core, SENTINEL_SETUP_UNCONFIGURED, "");
        return;
    }
    if (err != LINK_URL_OK) {
        idle(core, SENTINEL_SETUP_SERVER_INVALID, link_url_problem(err));
        return;
    }

    /* A code is used at most once: after it paired, or after Sentinel refused it. */
    const link_store_t *s = &core->store;
    const bool code = core->cfg.code_state == LINK_CODE_OK;
    const bool used = code && s->has_used_fp && same_fp(core->cfg.code_fp, s->used_fp);
    const bool refused = code && s->has_rejected_fp && same_fp(core->cfg.code_fp, s->rejected_fp);
    if (code && !used && !refused) {
        /* A new code wins over a stored token: the user asked to pair (again). */
        core->mode = LINK_MODE_PAIR;
        return;
    }
    if (token_for_server(core)) {
        start_polling(core);
        return;
    }
    if (core->cfg.code_state == LINK_CODE_INVALID) {
        idle(core, SENTINEL_SETUP_CODE_REJECTED, "sentinel_code is not a pairing code");
    } else if (refused) {
        idle(core, SENTINEL_SETUP_CODE_REJECTED, "");
    } else if (s->has_token) {
        /* Never send a token to a server it was not issued by. */
        idle(core, SENTINEL_SETUP_NEED_CODE, "Paired with another server - pair again");
    } else if (used) {
        idle(core, SENTINEL_SETUP_NEED_CODE, "This sentinel_code was used already");
    } else {
        idle(core, SENTINEL_SETUP_NEED_CODE, "");
    }
}

bool link_core_wants_wifi(const link_core_t *core)
{
    return core->mode != LINK_MODE_IDLE && core->cfg.wifi_saved;
}

void link_core_deinit(link_core_t *core)
{
    forget_code(core);
    link_zeroize(&core->store, sizeof(core->store));
    link_zeroize(&core->cfg, sizeof(core->cfg));
}

/* Wi-Fi ------------------------------------------------------------------------- */

static void wifi_failed(link_core_t *core, link_wifi_reason_t reason, int64_t now_ms)
{
    core->wifi_failures++;
    core->wifi_reason = reason;
    core->wifi_attempt_ms = NO_TIME;
    core->wifi_next_ms = now_ms + backoff_ms(core->wifi_failures, LINK_WIFI_BACKOFF_MIN_MS, LINK_WIFI_BACKOFF_MAX_MS);
}

void link_core_wifi_event(link_core_t *core, link_wifi_event_t event, link_wifi_reason_t reason, int64_t now_ms)
{
    switch (event) {
    case LINK_WIFI_STARTED:
        core->wifi_started = true;
        core->wifi_next_ms = now_ms;
        break;
    case LINK_WIFI_CONNECTED:
        core->wifi_associated = true;
        break;
    case LINK_WIFI_GOT_IP:
        core->wifi_up = true;
        core->wifi_associated = true;
        core->wifi_failures = 0;
        core->wifi_reason = LINK_WIFI_REASON_NONE;
        core->wifi_next_ms = core->wifi_attempt_ms = NO_TIME;
        core->wifi_kicked = false;
        if (core->mode == LINK_MODE_POLL) {
            core->summary_next_ms = now_ms; /* Back on line: ask at once. */
        }
        break;
    case LINK_WIFI_LOST_IP:
        core->wifi_up = false;
        core->wifi_attempt_ms = now_ms; /* DHCP has until the join timeout to answer. */
        break;
    case LINK_WIFI_DISCONNECTED: {
        const bool was_up = core->wifi_up;
        core->wifi_up = core->wifi_associated = false;
        if (core->wifi_kicked) {
            core->wifi_kicked = false; /* Our own disconnect: already counted. */
            break;
        }
        if (was_up && (reason == LINK_WIFI_REASON_FAILED || reason == LINK_WIFI_REASON_NONE)) {
            reason = LINK_WIFI_REASON_LOST;
        }
        wifi_failed(core, reason != LINK_WIFI_REASON_NONE ? reason : LINK_WIFI_REASON_FAILED, now_ms);
        if (was_up) {
            core->wifi_next_ms = now_ms + LINK_WIFI_BACKOFF_MIN_MS; /* A drop: try again soon. */
        }
        break;
    }
    case LINK_WIFI_START_FAILED:
    default:
        core->wifi_start_failed = true;
        core->wifi_reason = LINK_WIFI_REASON_START;
        core->wifi_next_ms = core->wifi_attempt_ms = NO_TIME;
        break;
    }
}

static void wifi_step(link_core_t *core, int64_t now_ms)
{
    if (!link_core_wants_wifi(core) || !core->wifi_started || core->wifi_start_failed || core->wifi_up) {
        return;
    }
    if (core->wifi_attempt_ms != NO_TIME && now_ms - core->wifi_attempt_ms >= LINK_WIFI_JOIN_TIMEOUT_MS) {
        /* Stuck (usually no DHCP answer): drop the association and start over later. */
        wifi_failed(core, core->wifi_associated ? LINK_WIFI_REASON_NO_IP : LINK_WIFI_REASON_FAILED, now_ms);
        core->wifi_kicked = core->wifi_associated;
        core->wifi_associated = false;
        if (core->ops.wifi_disconnect != NULL) {
            core->ops.wifi_disconnect(core->ops.ctx);
        }
        return;
    }
    if (core->wifi_next_ms != NO_TIME && now_ms >= core->wifi_next_ms) {
        core->wifi_next_ms = NO_TIME;
        core->wifi_attempt_ms = now_ms;
        core->ops.wifi_connect(core->ops.ctx);
    }
}

/* Pairing ----------------------------------------------------------------------- */

/* {"token", "token_id", "name"} from POST /device/pair; false if unusable. */
static bool parse_pairing(link_core_t *core, const link_response_t *resp)
{
    cJSON *root = resp->body != NULL ? cJSON_ParseWithLength(resp->body, resp->body_len) : NULL;
    const cJSON *token = cJSON_GetObjectItemCaseSensitive(root, "token");
    const bool ok = cJSON_IsObject(root) && cJSON_IsString(token) && link_token_valid(token->valuestring);
    if (ok) {
        link_store_t *s = &core->store;
        snprintf(s->token, sizeof(s->token), "%s", token->valuestring);
        const cJSON *id = cJSON_GetObjectItemCaseSensitive(root, "token_id");
        const cJSON *name = cJSON_GetObjectItemCaseSensitive(root, "name");
        copy_clean(s->token_id, sizeof(s->token_id), cJSON_IsString(id) ? id->valuestring : "");
        copy_clean(s->name, sizeof(s->name), cJSON_IsString(name) ? name->valuestring : "");
        snprintf(s->server, sizeof(s->server), "%s", core->url.base);
        memcpy(s->used_fp, core->cfg.code_fp, LINK_FP_LEN);
        s->has_used_fp = true;
        s->has_token = true;
    }
    if (cJSON_IsString(token)) {
        link_zeroize(token->valuestring, strlen(token->valuestring));
    }
    cJSON_Delete(root);
    return ok;
}

static void pair_retry(link_core_t *core, int64_t now_ms, int64_t delay_ms, const char *problem)
{
    core->pair_failures++;
    core->pair_next_ms = now_ms + delay_ms;
    core->pair_waiting = true;
    copy_clean(core->pair_problem, sizeof(core->pair_problem), problem);
}

static void pair(link_core_t *core, int64_t now_ms)
{
    snprintf(core->body_buf, sizeof(core->body_buf), "{\"code\":\"%s\"}", core->cfg.code);
    const link_request_t req = {
        .post = true, .url = url_for(core, LINK_PATH_PAIR), .body = core->body_buf, .body_len = strlen(core->body_buf),
    };
    link_response_t resp = {.retry_after_s = -1};
    core->ops.http(core->ops.ctx, &req, &resp);
    link_zeroize(core->body_buf, sizeof(core->body_buf));
    core->pair_waiting = false;

    char problem[SENTINEL_TEXT_MAX];
    switch (resp.status) {
    case 200:
        if (!resp.too_large && parse_pairing(core, &resp)) {
            core->ops.save(core->ops.ctx, &core->store, LINK_SAVE_PAIRED); /* RAM-only on failure. */
            core->pair_problem[0] = '\0';
            start_polling(core);
            return;
        }
        pair_retry(core, now_ms, backoff_ms(core->pair_failures + 1, LINK_PAIR_BACKOFF_MIN_MS,
                                            LINK_PAIR_BACKOFF_MAX_MS), "Unreadable pairing reply from Sentinel");
        return;
    case 401: /* Wrong, expired, used or cancelled: Sentinel does not say which. */
    case 422: /* Not a code at all. */
        memcpy(core->store.rejected_fp, core->cfg.code_fp, LINK_FP_LEN);
        core->store.has_rejected_fp = true;
        core->ops.save(core->ops.ctx, &core->store, LINK_SAVE_REJECTED_CODE);
        if (token_for_server(core)) {
            start_polling(core); /* The token from before still works, perhaps. */
        } else {
            idle(core, SENTINEL_SETUP_CODE_REJECTED, "");
        }
        return;
    case 429:
        pair_retry(core, now_ms, retry_after_ms(resp.retry_after_s), "Too many pairing attempts (HTTP 429)");
        return;
    case 404:
        pair_retry(core, now_ms, LINK_OLD_SERVER_RETRY_MS, "This Sentinel cannot pair boards - update it");
        return;
    case 0:
        snprintf(problem, sizeof(problem), "Cannot reach Sentinel: %.40s", resp.error[0] != '\0' ? resp.error : "no answer");
        break;
    case 503:
        snprintf(problem, sizeof(problem), "Sentinel cannot pair now (HTTP 503)");
        break;
    default:
        snprintf(problem, sizeof(problem), "Sentinel answered HTTP %d", resp.status);
        break;
    }
    pair_retry(core, now_ms, backoff_ms(core->pair_failures + 1, LINK_PAIR_BACKOFF_MIN_MS, LINK_PAIR_BACKOFF_MAX_MS),
               problem);
}

/* Polling ----------------------------------------------------------------------- */

static int64_t *next_of(link_core_t *core, sentinel_doc_t doc)
{
    return doc == SENTINEL_DOC_SUMMARY ? &core->summary_next_ms : &core->view_next_ms;
}

static int64_t *last_of(link_core_t *core, sentinel_doc_t doc)
{
    return doc == SENTINEL_DOC_SUMMARY ? &core->summary_last_ms : &core->view_last_ms;
}

static bool safe_text(const char *id, bool slash)
{
    const size_t len = id != NULL ? strnlen(id, SENTINEL_SUBJECT_MAX) : 0;
    if (len == 0 || len >= SENTINEL_SUBJECT_MAX) {
        return false;
    }
    for (size_t i = 0; i < len; ++i) {
        const char c = id[i];
        if (!((c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9') || c == '_' || c == '-' ||
                c == '.' || (slash && c == '/'))) {
            return false;
        }
    }
    return true;
}

/* The path of a screen's document (main.lua view_path), or false for none or an unsafe subject. */
static bool view_path(const sentinel_want_t *view, char *path, size_t size)
{
    switch (view->doc) {
    case SENTINEL_DOC_SYSTEMS:
        snprintf(path, size, "%s", LINK_PATH_SYSTEMS);
        return true;
    case SENTINEL_DOC_SYSTEM: {
        /* "host/<id>" or "service/<id>": /systems/{kind}/{id} */
        const char *slash = strchr(view->subject, '/');
        const bool kind = slash != NULL && ((slash - view->subject == 4 && strncmp(view->subject, "host", 4) == 0) ||
                                            (slash - view->subject == 7 && strncmp(view->subject, "service", 7) == 0));
        if (!kind || !safe_text(slash + 1, false) || strstr(slash + 1, "..") != NULL) {
            return false;
        }
        snprintf(path, size, "%s/%s", LINK_PATH_SYSTEMS, view->subject);
        return true;
    }
    case SENTINEL_DOC_INCIDENTS:
        snprintf(path, size, "%s", LINK_PATH_INCIDENTS);
        return true;
    case SENTINEL_DOC_INCIDENT:
        if (!safe_text(view->subject, false) || strstr(view->subject, "..") != NULL) {
            return false;
        }
        snprintf(path, size, "%s/%s", LINK_PATH_INCIDENTS, view->subject);
        return true;
    case SENTINEL_DOC_READINESS:
        snprintf(path, size, "%s", LINK_PATH_READINESS);
        return true;
    default:
        return false;
    }
}

/* The answer to an authenticated request: 401 means the token is refused. Not the
 * moment to hammer the server's authentication lockout: try the token again now and
 * then (with the summary), and wait for a new code otherwise. */
static void check_token(link_core_t *core, int status, int64_t now_ms)
{
    if (status == 401) {
        core->token_rejected = true;
        core->summary_next_ms = now_ms + LINK_TOKEN_RETRY_MS;
    }
}

static void exchange(link_core_t *core, bool post, const char *path, const char *body, link_response_t *resp,
                     uint32_t timeout_ms)
{
    const link_request_t req = {
        .post = post, .url = url_for(core, path), .body = body, .body_len = body != NULL ? strlen(body) : 0,
        .bearer = core->store.token, .timeout_ms = timeout_ms,
    };
    *resp = (link_response_t) {
        .retry_after_s = -1
    };
    core->ops.http(core->ops.ctx, &req, resp);
}

/* The summary, what to say, or the shown screen's document (subject: what it is about). */
static void fetch(link_core_t *core, sentinel_doc_t doc, int64_t now_ms)
{
    char path[sizeof(LINK_PATH_INCIDENTS) + SENTINEL_SUBJECT_MAX + 16];
    const char *subject = NULL;
    if (doc == SENTINEL_DOC_SUMMARY) {
        snprintf(path, sizeof(path), "%s", LINK_PATH_SUMMARY);
    } else if (doc == SENTINEL_DOC_VOICE) {
        snprintf(path, sizeof(path), "%s", LINK_PATH_VOICE);
    } else {
        doc = core->view.doc;
        subject = core->view.subject[0] != '\0' ? core->view.subject : NULL;
        if (!view_path(&core->view, path, sizeof(path))) {
            core->view_next_ms = now_ms + core->poll_ms; /* Nothing to ask (or not safely). */
            return;
        }
    }
    link_response_t resp;
    exchange(core, false, path, NULL, &resp, 0);

    sentinel_reply_t reply = {
        .doc = doc, .http_status = resp.status, .body = resp.body, .body_len = resp.body_len,
        .transport_error = resp.error[0] != '\0' ? resp.error : NULL, .subject = subject,
    };
    if (resp.status == 200 && resp.too_large) {
        reply = (sentinel_reply_t) {
            .doc = doc, .transport_error = "reply too large", .subject = subject
        };
    }
    check_token(core, resp.status, now_ms);
    if (doc == SENTINEL_DOC_VOICE) {
        /* What to say: the voice state schedules itself (and the model marks LISTENING). */
        sentinel_voice_answer(&core->voice, reply.http_status, reply.body, reply.body_len, reply.transport_error,
                              core->poll_ms, now_ms);
        core->ops.publish(core->ops.ctx, &reply);
        return;
    }
    /* Also after a failure: asked again on the next poll (main.lua). */
    int64_t delay = core->poll_ms;
    if (resp.status == 429) {
        delay = max64(delay, retry_after_ms(resp.retry_after_s));
    } else if (reply.http_status == 200 && doc == SENTINEL_DOC_SUMMARY) {
        core->summary_ok = true;
        core->token_rejected = false;
    }
    *last_of(core, doc) = now_ms;
    if (resp.status != 401) {
        *next_of(core, doc) = now_ms + delay;
    }
    core->ops.publish(core->ops.ctx, &reply);
}

/* An action's answer (hold to acknowledge or to re-check) goes to the model. */
static void publish_action(link_core_t *core, sentinel_doc_t doc, const char *subject, int status, const char *body,
                           size_t body_len, const char *error)
{
    const sentinel_reply_t reply = {
        .doc = doc, .http_status = status, .body = body, .body_len = body_len, .transport_error = error,
        .subject = subject,
    };
    core->ops.publish(core->ops.ctx, &reply);
}

static void publish_ack(link_core_t *core, int status, const char *body, size_t body_len, const char *error)
{
    publish_action(core, core->action_doc, core->ack_id, status, body, body_len, error);
}

/* POST .../incidents/{id}/ack or .../readiness/{name}/run (finish_action in main.lua). */
static void ack(link_core_t *core, int64_t now_ms)
{
    const bool recheck = core->action_doc == SENTINEL_DOC_RECHECK;
    char path[sizeof(LINK_PATH_INCIDENTS) + SENTINEL_ID_MAX + sizeof("/ack")];
    snprintf(path, sizeof(path), "%s/%s/%s", recheck ? LINK_PATH_READINESS : LINK_PATH_INCIDENTS, core->ack_id,
             recheck ? "run" : "ack");
    core->ack_pending = false;
    link_response_t resp;
    exchange(core, true, path, "{}", &resp, recheck ? LINK_RECHECK_TIMEOUT_MS : 0);
    check_token(core, resp.status, now_ms);
    if (resp.status == 200 && resp.too_large) {
        publish_ack(core, 0, NULL, 0, "reply too large");
    } else {
        publish_ack(core, resp.status, resp.body, resp.body_len, resp.error[0] != '\0' ? resp.error : NULL);
    }
    if (resp.status == 200) {
        core->summary_next_ms = now_ms; /* Refresh the counts and the chip at once. */
    }
}

/* A report, a test or a clip for the voice state (sent once, before the summary). */
static void voice_request(link_core_t *core, const sentinel_voice_req_t *req, int64_t now_ms)
{
    link_response_t resp;
    if (req->kind == SENTINEL_VOICE_REQ_CLIP) {
        if (core->ops.fetch_clip == NULL) {
            sentinel_voice_sent(&core->voice, req->kind, 0, "no audio player", now_ms);
            return;
        }
        /* Clips need no token (the name is the credential); it goes with every device path anyway. */
        const link_request_t rq = {.url = url_for(core, req->path), .bearer = core->store.token};
        resp = (link_response_t) {
            .retry_after_s = -1
        };
        core->ops.fetch_clip(core->ops.ctx, &rq, req->slot, &resp);
        const char *error = resp.too_large ? "clip too large" : resp.error[0] != '\0' ? resp.error : NULL;
        sentinel_voice_sent(&core->voice, req->kind, resp.too_large ? 0 : resp.status, error, now_ms);
        return;
    }
    exchange(core, true, req->path, req->kind == SENTINEL_VOICE_REQ_REPORT ? req->body : NULL, &resp, 0);
    check_token(core, resp.status, now_ms);
    sentinel_voice_sent(&core->voice, req->kind, resp.status, resp.error[0] != '\0' ? resp.error : NULL, now_ms);
}

/* Clips cannot be fetched now: play the chime (and what arrived) rather than wait. */
static void fail_clips(link_core_t *core, const char *why, int64_t now_ms)
{
    sentinel_voice_req_t req;
    while (sentinel_voice_next(&core->voice, &req) && req.kind == SENTINEL_VOICE_REQ_CLIP) {
        sentinel_voice_sent(&core->voice, req.kind, 0, why, now_ms);
    }
}

/* Hand a ready batch to the player; time limits. */
static void voice_step(link_core_t *core, int64_t now_ms)
{
    sentinel_voice_play_t play;
    if (sentinel_voice_take_play(&core->voice, now_ms, &play)) {
        const bool started = core->ops.play != NULL && core->ops.play(core->ops.ctx, &play);
        if (!started) {
            if (core->ops.drop_clips != NULL) {
                core->ops.drop_clips(core->ops.ctx);
            }
            sentinel_voice_played(&core->voice, play.id, false,
                                  core->ops.play != NULL ? "the speaker could not start" : "no audio player", now_ms);
        }
    }
    if (sentinel_voice_check(&core->voice, now_ms) && core->ops.stop != NULL) {
        core->ops.stop(core->ops.ctx);
    }
}

static void poll_step(link_core_t *core, int64_t now_ms)
{
    if (!core->wifi_up) {
        if (core->ack_pending) {
            core->ack_pending = false;
            publish_ack(core, 0, NULL, 0, WIFI_DOWN_REASON);
        }
        fail_clips(core, WIFI_DOWN_REASON, now_ms);
        /* Once Sentinel was asked before, report a due summary as a request would fail,
         * so the data goes stale on the usual schedule. Before that, the setup guide
         * already says the board is joining Wi-Fi. */
        if (core->summary_last_ms >= 0 && now_ms >= core->summary_next_ms) {
            const sentinel_reply_t reply = {.doc = SENTINEL_DOC_SUMMARY, .transport_error = WIFI_DOWN_REASON};
            core->summary_next_ms = now_ms + core->poll_ms;
            core->ops.publish(core->ops.ctx, &reply);
        }
        return;
    }
    if (core->token_rejected) {
        if (core->ack_pending) {
            core->ack_pending = false;
            publish_ack(core, 401, NULL, 0, NULL);
        }
        fail_clips(core, "Device token rejected", now_ms);
        if (now_ms >= core->summary_next_ms) {
            fetch(core, SENTINEL_DOC_SUMMARY, now_ms);
        }
        return;
    }
    /* main.lua's schedule(): an action, voice reports, tests and clips, the summary when
     * due, what to say (once Sentinel answered), then the shown screen's document. One
     * request per step. */
    sentinel_voice_req_t req;
    if (core->ack_pending) {
        ack(core, now_ms);
    } else if (sentinel_voice_next(&core->voice, &req)) {
        voice_request(core, &req, now_ms);
    } else if (now_ms >= core->summary_next_ms) {
        fetch(core, SENTINEL_DOC_SUMMARY, now_ms);
    } else if (core->summary_ok && sentinel_voice_poll_due(&core->voice, now_ms)) {
        fetch(core, SENTINEL_DOC_VOICE, now_ms);
    } else if (core->view.doc < SENTINEL_DOC_COUNT && now_ms >= core->view_next_ms) {
        fetch(core, core->view.doc, now_ms);
    }
}

void link_core_set_poll_ms(link_core_t *core, uint32_t poll_ms)
{
    poll_ms = poll_ms < LINK_POLL_MIN_MS ? LINK_POLL_MIN_MS : poll_ms > LINK_POLL_MAX_MS ? LINK_POLL_MAX_MS : poll_ms;
    if (poll_ms == core->poll_ms) {
        return;
    }
    core->poll_ms = poll_ms;
    /* A shorter interval applies from the last request, not after the old one. */
    static const sentinel_doc_t DOCS[] = {SENTINEL_DOC_SUMMARY, SENTINEL_DOC_SYSTEMS}; /* SYSTEMS: the view's */
    for (size_t i = 0; i < sizeof(DOCS) / sizeof(DOCS[0]); ++i) {
        const int64_t last = *last_of(core, DOCS[i]);
        int64_t *next = next_of(core, DOCS[i]);
        if (last >= 0 && !(DOCS[i] == SENTINEL_DOC_SUMMARY && core->token_rejected)) {
            *next = min64(*next, last + poll_ms);
        }
    }
    sentinel_voice_set_poll_ms(&core->voice, poll_ms);
}

/* Driving ----------------------------------------------------------------------- */

static int64_t next_due(const link_core_t *core, int64_t now_ms)
{
    int64_t next = NEVER;
    if (link_core_wants_wifi(core) && core->wifi_started && !core->wifi_start_failed && !core->wifi_up) {
        if (core->wifi_next_ms != NO_TIME) {
            next = min64(next, core->wifi_next_ms);
        }
        if (core->wifi_attempt_ms != NO_TIME) {
            next = min64(next, core->wifi_attempt_ms + LINK_WIFI_JOIN_TIMEOUT_MS);
        }
    }
    if (core->mode == LINK_MODE_PAIR && core->wifi_up) {
        next = min64(next, core->pair_next_ms);
    } else if (core->mode == LINK_MODE_POLL && link_core_wants_wifi(core)) {
        if (core->wifi_up || core->summary_last_ms >= 0) {
            next = min64(next, core->summary_next_ms);
        }
        if (core->wifi_up && !core->token_rejected) {
            if (core->view.doc < SENTINEL_DOC_COUNT) {
                next = min64(next, core->view_next_ms);
            }
            next = min64(next, sentinel_voice_wake_ms(&core->voice, core->summary_ok, now_ms));
            if (core->ack_pending) {
                next = now_ms;
            }
        }
    }
    return next;
}

int64_t link_core_step(link_core_t *core, int64_t now_ms)
{
    wifi_step(core, now_ms);
    if (core->mode == LINK_MODE_PAIR && core->wifi_up && now_ms >= core->pair_next_ms) {
        pair(core, now_ms);
    } else if (core->mode == LINK_MODE_POLL && link_core_wants_wifi(core)) {
        poll_step(core, now_ms);
        voice_step(core, now_ms);
    }
    return next_due(core, now_ms);
}

/* Voice and actions from the board ------------------------------------------------ */

void link_core_set_voice(link_core_t *core, bool on, uint8_t volume, int64_t now_ms)
{
    sentinel_voice_status_t before;
    sentinel_voice_status(&core->voice, &before);
    if (sentinel_voice_set(&core->voice, on, volume, now_ms)) {
        if (core->ops.stop != NULL) {
            core->ops.stop(core->ops.ctx);
        }
        if (core->ops.drop_clips != NULL) {
            core->ops.drop_clips(core->ops.ctx);
        }
    }
    sentinel_voice_status_t after;
    sentinel_voice_status(&core->voice, &after);
    if ((before.on != after.on || before.volume != after.volume) && core->ops.save_voice != NULL) {
        (void)core->ops.save_voice(core->ops.ctx, after.on, after.volume); /* RAM only on failure. */
    }
}

bool link_core_voice_test(link_core_t *core)
{
    return sentinel_voice_test(&core->voice);
}

void link_core_played(link_core_t *core, uint32_t id, bool ok, const char *error, int64_t now_ms)
{
    sentinel_voice_played(&core->voice, id, ok, error, now_ms);
}

static bool incident_id_ok(const char *id)
{
    const size_t len = id != NULL ? strnlen(id, SENTINEL_ID_MAX) : 0;
    if (len == 0 || len >= SENTINEL_ID_MAX) {
        return false;
    }
    for (size_t i = 0; i < len; ++i) {
        const char c = id[i];
        if (!((c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9') || c == '_' || c == '-' ||
                c == '.')) {
            return false;
        }
    }
    return true;
}

/* Queue an action; a refusal is answered at once (as finish_action would show it). */
static bool queue_action(link_core_t *core, sentinel_doc_t doc, const char *id)
{
    if (core->ack_pending) {
        return false;
    }
    const char *subject = id != NULL && strnlen(id, SENTINEL_ID_MAX) < SENTINEL_ID_MAX ? id : "";
    if (!incident_id_ok(id)) {
        publish_action(core, doc, subject, 404, NULL, 0, NULL);
        return true;
    }
    if (core->mode != LINK_MODE_POLL) {
        publish_action(core, doc, subject, 0, NULL, 0, "not paired with Sentinel");
        return true;
    }
    if (!core->wifi_up) {
        publish_action(core, doc, subject, 0, NULL, 0, WIFI_DOWN_REASON);
        return true;
    }
    snprintf(core->ack_id, sizeof(core->ack_id), "%s", id);
    core->action_doc = doc;
    core->ack_pending = true;
    return true;
}

bool link_core_ack(link_core_t *core, const char *incident_id, int64_t now_ms)
{
    (void)now_ms;
    return queue_action(core, SENTINEL_DOC_ACK, incident_id);
}

bool link_core_recheck(link_core_t *core, const char *name, int64_t now_ms)
{
    (void)now_ms;
    return queue_action(core, SENTINEL_DOC_RECHECK, name);
}

void link_core_set_view(link_core_t *core, const sentinel_want_t *view, int64_t now_ms)
{
    (void)now_ms;
    if (view == NULL || (view->doc == core->view.doc &&
                         strncmp(view->subject, core->view.subject, sizeof(core->view.subject)) == 0)) {
        return;
    }
    core->view.doc = (unsigned)view->doc <= SENTINEL_DOC_COUNT ? view->doc : SENTINEL_DOC_COUNT;
    snprintf(core->view.subject, sizeof(core->view.subject), "%.*s", (int)sizeof(core->view.subject) - 1,
             view->subject);
    core->view_next_ms = 0; /* set_view(): view_next_ms = 0 */
    core->view_last_ms = -1;
}

void link_core_refresh(link_core_t *core, int64_t now_ms)
{
    if (core->mode == LINK_MODE_POLL && !core->token_rejected) {
        core->summary_next_ms = now_ms;
    }
}

void link_core_voice_status(const link_core_t *core, sentinel_voice_status_t *out)
{
    sentinel_voice_status(&core->voice, out);
}

/* Status ------------------------------------------------------------------------ */

static const char *wifi_reason_text(link_wifi_reason_t reason)
{
    switch (reason) {
    case LINK_WIFI_REASON_NOT_FOUND:
        return "network not found";
    case LINK_WIFI_REASON_AUTH:
        return "password rejected";
    case LINK_WIFI_REASON_NO_IP:
        return "no IP address";
    case LINK_WIFI_REASON_LOST:
        return "connection lost";
    case LINK_WIFI_REASON_START:
        return "Wi-Fi did not start";
    default:
        return "connection failed";
    }
}

void link_core_status(const link_core_t *core, sentinel_setup_status_t *out)
{
    memset(out, 0, sizeof(*out));
    /* More shows the server and the board's name whatever the state (a valid server only). */
    const bool no_server = core->mode == LINK_MODE_IDLE && (core->idle_state == SENTINEL_SETUP_UNCONFIGURED ||
                                                            core->idle_state == SENTINEL_SETUP_SERVER_INVALID);
    snprintf(out->server, sizeof(out->server), "%.63s", no_server ? "" : core->url.host);
    snprintf(out->board, sizeof(out->board), "%.63s", core->store.name);
    if (core->mode == LINK_MODE_IDLE) {
        out->state = core->idle_state;
        snprintf(out->problem, sizeof(out->problem), "%s", core->idle_problem);
        return;
    }
    if (!core->cfg.wifi_saved) {
        out->state = SENTINEL_SETUP_NO_WIFI;
        return;
    }
    if (core->wifi_start_failed || (!core->wifi_up && core->wifi_failures > 0)) {
        out->state = SENTINEL_SETUP_WIFI_FAILED;
        snprintf(out->detail, sizeof(out->detail), "%s", wifi_reason_text(core->wifi_reason));
        out->retry_at_ms = core->wifi_start_failed || core->wifi_next_ms == NO_TIME ? 0 : core->wifi_next_ms;
        return;
    }
    if (!core->wifi_up) {
        out->state = SENTINEL_SETUP_WIFI_JOINING;
        return;
    }
    if (core->mode == LINK_MODE_PAIR) {
        out->state = SENTINEL_SETUP_PAIRING;
        snprintf(out->detail, sizeof(out->detail), "%.63s", core->url.host); /* Cut on screen anyway. */
        snprintf(out->problem, sizeof(out->problem), "%s", core->pair_problem);
        out->retry_at_ms = core->pair_waiting ? core->pair_next_ms : 0;
        return;
    }
    if (core->token_rejected) {
        out->state = SENTINEL_SETUP_TOKEN_REJECTED;
        return;
    }
    out->state = SENTINEL_SETUP_READY;
    if (core->store.name[0] != '\0') {
        snprintf(out->detail, sizeof(out->detail), "Paired as %.53s", core->store.name);
    }
}

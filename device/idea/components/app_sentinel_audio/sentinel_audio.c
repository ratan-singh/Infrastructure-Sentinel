// SPDX-License-Identifier: Apache-2.0
/* The speaker side of spoken alerts, a port of voice.lua: a chime first (synthesised,
 * so it sounds without a clip or a network), a short buzz for critical alerts, then
 * each MP3 clip decoded from memory (espressif/esp_audio_codec) and written to the
 * ES8311 through the BSP's esp_codec_dev handle. One batch at a time on its own task,
 * so neither the screen nor the link waits for the speaker; stop ends it between two
 * blocks of samples. The speaker stays open once opened (its I2S channel stays
 * enabled): between batches the DAC is muted and the amplifier switched off. The
 * task's stack and buffers live in PSRAM (the MP3 decoder's state too, above the
 * malloc threshold in sdkconfig): nothing here touches flash, and internal RAM stays
 * for Wi-Fi and the display while a clip plays. Nothing here logs what is said. */

#include "sentinel_audio.h"

#include <math.h>
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "bsp/esp_mosaico.h"
#include "driver/gpio.h"
#include "esp_audio_simple_dec.h"
#include "esp_codec_dev.h"
#include "esp_heap_caps.h"
#include "esp_log.h"
#include "esp_mp3_dec.h"
#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "freertos/idf_additions.h"
#include "freertos/queue.h"
#include "freertos/task.h"

#define TASK_STACK 6144     /* The MP3 decoder keeps its state on the heap. */
#define DATA_CAPS (MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT)
#define PA_SETTLE_MS 20     /* Silence after the amplifier comes on, before the chime. */
#define TASK_PRIORITY 5     /* Above GSP's render task (4): it sleeps in I2S writes; starving it would click. */
#define RATE 24000          /* Sentinel's clips are 24 kHz mono; the chime is made the same way. */
#define BITS 16
#define CHUNK 240           /* Samples per write (10 ms): how soon stop is noticed. */
#define TONE_LEVEL 0.35f    /* About -9 dBFS: a chime is not a siren. */
#define FADE_MS 5           /* Ramp at both ends of a tone: no clicks. */
#define GAP_MS 60           /* Between tones (voice.lua GAP_MS). */
#define CLIP_LEAD_MS 200    /* Chime to the first clip. */
#define CLIP_GAP_MS 400     /* Between clips. */
#define BUZZ_MS 250         /* Critical: vibrate this long with the chime. */
#define PCM_START 4608      /* One MP3 frame of 16-bit stereo; grown if the decoder asks. */
#define TWO_PI 6.28318531f

static const char *TAG = "sentinel_audio";

typedef struct {
    uint16_t hz, ms;
} tone_t;

/* voice.lua CHIMES: { frequency in Hz, duration in ms }. */
static const tone_t CRITICAL[] = {{988, 150}, {1319, 150}, {988, 150}, {1319, 150}, {988, 150}, {1319, 260}};
static const tone_t WARNING[] = {{880, 220}, {660, 300}};
static const tone_t RESOLVED[] = {{784, 160}, {1047, 280}};
static const tone_t TEST[] = {{523, 150}, {659, 150}, {784, 260}};

static const struct {
    const tone_t *tones;
    size_t count;
} CHIMES[] = {
    [SENTINEL_AUDIO_CHIME_TEST] = {TEST, sizeof(TEST) / sizeof(TEST[0])},
    [SENTINEL_AUDIO_CHIME_RESOLVED] = {RESOLVED, sizeof(RESOLVED) / sizeof(RESOLVED[0])},
    [SENTINEL_AUDIO_CHIME_WARNING] = {WARNING, sizeof(WARNING) / sizeof(WARNING[0])},
    [SENTINEL_AUDIO_CHIME_CRITICAL] = {CRITICAL, sizeof(CRITICAL) / sizeof(CRITICAL[0])},
};

typedef struct {
    sentinel_audio_batch_t batch;
    sentinel_audio_done_fn done;
    void *ctx;
} job_t;

struct sentinel_audio {
    QueueHandle_t jobs;  /* Depth 1: the batch waiting for the task. */
    TaskHandle_t task;
    atomic_bool busy;    /* A batch is queued or playing. */
    atomic_bool stop;
    /* Audio task only. */
    esp_codec_dev_handle_t speaker;
    bool open;
    bool awake;          /* Amplifier on, DAC unmuted (a batch is playing). */
    uint32_t rate;
    uint8_t channels;
    uint8_t volume;
    uint32_t buzz_left;  /* Samples until the motor stops; 0 = not buzzing. */
    uint8_t *pcm;
    size_t pcm_cap;
    int16_t chunk[CHUNK];
};

/* The speaker ----------------------------------------------------------------------- */

static bool open_speaker(struct sentinel_audio *a, uint32_t rate, uint8_t channels, char *error, size_t size)
{
    if (a->open && a->rate == rate && a->channels == channels) {
        return true;
    }
    if (a->speaker == NULL) {
        a->speaker = bsp_audio_codec_speaker_init();
        if (a->speaker == NULL) {
            snprintf(error, size, "speaker unavailable");
            return false;
        }
    }
    if (a->open) {
        /* Only a clip in another format gets here (Sentinel's are all 24 kHz mono): the
         * reopen below then disables an already disabled I2S channel, which the driver
         * reports once as an error; it is harmless. */
        (void)esp_codec_dev_close(a->speaker);
        a->open = false;
    }
    esp_codec_dev_sample_info_t format = {
        .bits_per_sample = BITS, .channel = channels, .channel_mask = 0, .sample_rate = rate,
    };
    if (esp_codec_dev_open(a->speaker, &format) != ESP_CODEC_DEV_OK) {
        snprintf(error, size, "speaker busy or unavailable");
        return false;
    }
    (void)esp_codec_dev_set_out_vol(a->speaker, a->volume);
    a->open = true;
    a->awake = true; /* Opening powers the amplifier and unmutes. */
    a->rate = rate;
    a->channels = channels;
    return true;
}

/* The amplifier on and the DAC unmuted for a batch (the speaker is open). */
static void wake_speaker(struct sentinel_audio *a)
{
    if (a->awake) {
        return;
    }
    (void)gpio_set_level(BSP_AUDIO_PA_CTRL, 1);
    vTaskDelay(pdMS_TO_TICKS(PA_SETTLE_MS));
    (void)esp_codec_dev_set_out_mute(a->speaker, false);
    a->awake = true;
}

/* Between batches: the DAC muted and the amplifier off, the speaker left open. Closing it
 * would disable its I2S channel, and esp_codec_dev_open() disables the channel again
 * before reconfiguring it (the driver's "channel has not been enabled yet" error). */
static void quiet_speaker(struct sentinel_audio *a)
{
    if (a->open && a->awake) {
        (void)esp_codec_dev_set_out_mute(a->speaker, true);
        (void)gpio_set_level(BSP_AUDIO_PA_CTRL, 0);
        a->awake = false;
    }
}

static void buzz(struct sentinel_audio *a, bool on)
{
    if (bsp_motor_set(on) != ESP_OK && on) {
        ESP_LOGW(TAG, "vibration motor unavailable");
    }
}

/* Write PCM; false when stopped or the speaker refused it. */
static bool write_pcm(struct sentinel_audio *a, void *data, size_t bytes, char *error, size_t size)
{
    if (atomic_load(&a->stop)) {
        snprintf(error, size, "stopped on the board");
        return false;
    }
    if (esp_codec_dev_write(a->speaker, data, (int)bytes) != ESP_CODEC_DEV_OK) {
        snprintf(error, size, "the speaker stopped working");
        return false;
    }
    if (a->buzz_left > 0) {
        const uint32_t samples = (uint32_t)(bytes / (BITS / 8) / (a->channels > 0 ? a->channels : 1));
        a->buzz_left = samples >= a->buzz_left ? 0 : a->buzz_left - samples;
        if (a->buzz_left == 0) {
            buzz(a, false);
        }
    }
    return true;
}

/* The chime -------------------------------------------------------------------------- */

static bool silence(struct sentinel_audio *a, uint32_t ms, char *error, size_t size)
{
    memset(a->chunk, 0, sizeof(a->chunk));
    for (uint32_t left = a->rate * ms / 1000; left > 0;) {
        const uint32_t n = left < CHUNK ? left : CHUNK;
        if (!write_pcm(a, a->chunk, n * sizeof(int16_t), error, size)) {
            return false;
        }
        left -= n;
    }
    return true;
}

static bool tone(struct sentinel_audio *a, const tone_t *t, char *error, size_t size)
{
    const uint32_t total = a->rate * t->ms / 1000;
    const uint32_t fade = a->rate * FADE_MS / 1000;
    const float step = TWO_PI * (float)t->hz / (float)a->rate;
    for (uint32_t done = 0; done < total;) {
        const uint32_t n = total - done < CHUNK ? total - done : CHUNK;
        for (uint32_t i = 0; i < n; ++i) {
            const uint32_t k = done + i;
            const uint32_t edge = k < total - k ? k : total - k;
            const float ramp = edge < fade ? (float)edge / (float)fade : 1.0f;
            a->chunk[i] = (int16_t)(sinf(step * (float)k) * TONE_LEVEL * ramp * 32767.0f);
        }
        if (!write_pcm(a, a->chunk, n * sizeof(int16_t), error, size)) {
            return false;
        }
        done += n;
    }
    return silence(a, GAP_MS, error, size);
}

static bool chime(struct sentinel_audio *a, sentinel_audio_chime_t which, char *error, size_t size)
{
    const size_t i = (size_t)which < sizeof(CHIMES) / sizeof(CHIMES[0]) ? (size_t)which
                     : SENTINEL_AUDIO_CHIME_WARNING;
    for (size_t t = 0; t < CHIMES[i].count; ++t) {
        if (!tone(a, &CHIMES[i].tones[t], error, size)) {
            return false;
        }
    }
    return true;
}

/* A clip ------------------------------------------------------------------------------ */

static bool grow_pcm(struct sentinel_audio *a, size_t needed)
{
    uint8_t *bigger = heap_caps_realloc_prefer(a->pcm, needed, 2, DATA_CAPS, MALLOC_CAP_DEFAULT);
    if (bigger == NULL) {
        return false;
    }
    a->pcm = bigger;
    a->pcm_cap = needed;
    return true;
}

/* Decode one MP3 from memory to the speaker; false (and why) when it could not be played. */
static bool play_clip(struct sentinel_audio *a, uint8_t *data, size_t len, char *error, size_t size)
{
    esp_audio_simple_dec_cfg_t config = {.dec_type = ESP_AUDIO_SIMPLE_DEC_TYPE_MP3};
    esp_audio_simple_dec_handle_t decoder = NULL;
    if (esp_audio_simple_dec_open(&config, &decoder) != ESP_AUDIO_ERR_OK) {
        snprintf(error, size, "no MP3 decoder (out of memory?)");
        return false;
    }
    esp_audio_simple_dec_raw_t raw = {.buffer = data, .len = (uint32_t)len, .eos = true};
    bool ok = true;
    bool format_known = false;
    while (ok && raw.len > 0) {
        esp_audio_simple_dec_out_t out = {.buffer = a->pcm, .len = (uint32_t)a->pcm_cap};
        const esp_audio_err_t err = esp_audio_simple_dec_process(decoder, &raw, &out);
        if (err == ESP_AUDIO_ERR_BUFF_NOT_ENOUGH) {
            ok = out.needed_size > a->pcm_cap && grow_pcm(a, out.needed_size);
            if (!ok) {
                snprintf(error, size, "out of memory for the clip");
            }
            continue;
        }
        if (err != ESP_AUDIO_ERR_OK) {
            snprintf(error, size, "the clip could not be played");
            ok = false;
            break;
        }
        if (out.decoded_size > 0) {
            if (!format_known) {
                esp_audio_simple_dec_info_t info = {0};
                format_known = esp_audio_simple_dec_get_info(decoder, &info) == ESP_AUDIO_ERR_OK;
                const uint8_t channels = format_known && info.channel > 0 ? info.channel : 1;
                ok = format_known && info.bits_per_sample == BITS &&
                     open_speaker(a, info.sample_rate, channels, error, size);
                if (!ok && error[0] == '\0') {
                    snprintf(error, size, "the clip has an unexpected format");
                }
                if (!ok) {
                    break;
                }
            }
            ok = write_pcm(a, a->pcm, out.decoded_size, error, size);
        }
        if (raw.consumed == 0 && out.decoded_size == 0) {
            break; /* Nothing more in it (a partial frame at the end). */
        }
        raw.buffer += raw.consumed;
        raw.len -= raw.consumed;
    }
    esp_audio_simple_dec_close(decoder);
    return ok;
}

/* The task ------------------------------------------------------------------------------ */

/* voice.lua run(): every clip is tried; the first problem is the batch's. */
static void play_batch(struct sentinel_audio *a, const sentinel_audio_batch_t *b, char *error, size_t size)
{
    a->volume = b->volume > 100 ? 100 : b->volume;
    if (!open_speaker(a, RATE, 1, error, size)) {
        return;
    }
    wake_speaker(a);
    (void)esp_codec_dev_set_out_vol(a->speaker, a->volume);
    if (b->buzz) {
        buzz(a, true);
        a->buzz_left = RATE * BUZZ_MS / 1000;
    }
    bool ok = chime(a, b->chime, error, size);
    for (uint8_t i = 0; ok && i < b->clips; ++i) {
        ok = silence(a, i == 0 ? CLIP_LEAD_MS : CLIP_GAP_MS, error, size);
        char why[64] = "";
        if (ok && !play_clip(a, b->clip[i], b->clip_len[i], why, sizeof(why))) {
            if (error[0] == '\0') {
                snprintf(error, size, "%s", why);
            }
            ok = !atomic_load(&a->stop); /* A bad clip does not end the batch; stop does. */
        }
    }
    if (a->buzz_left > 0) {
        a->buzz_left = 0;
        buzz(a, false);
    }
    quiet_speaker(a); /* The amplifier goes quiet between alerts. */
}

static void audio_task(void *arg)
{
    struct sentinel_audio *a = arg;
    for (;;) {
        job_t job;
        if (xQueueReceive(a->jobs, &job, portMAX_DELAY) != pdTRUE) {
            continue;
        }
        char error[96] = "";
        const int64_t started_us = esp_timer_get_time();
        play_batch(a, &job.batch, error, sizeof(error));
        for (uint8_t i = 0; i < job.batch.clips; ++i) {
            free(job.batch.clip[i]);
        }
        /* For a board run: how long the batch took (never what was said). */
        ESP_LOGI(TAG, "batch %lu: %u clip(s) in %lld ms%s%s", (unsigned long)job.batch.id, (unsigned)job.batch.clips,
                 (long long)((esp_timer_get_time() - started_us) / 1000), error[0] != '\0' ? ": " : "", error);
        atomic_store(&a->stop, false);
        atomic_store(&a->busy, false); /* Before done: the next batch may follow at once. */
        job.done(job.ctx, job.batch.id, error[0] == '\0', error);
    }
}

/* The API ------------------------------------------------------------------------------- */

esp_err_t sentinel_audio_start(sentinel_audio_handle_t *out_handle)
{
    if (out_handle == NULL) {
        return ESP_ERR_INVALID_ARG;
    }
    *out_handle = NULL;
    /* Internal RAM: its atomics (about 500 bytes). */
    struct sentinel_audio *a = heap_caps_calloc(1, sizeof(*a), MALLOC_CAP_INTERNAL | MALLOC_CAP_8BIT);
    if (a == NULL) {
        return ESP_ERR_NO_MEM;
    }
    atomic_init(&a->busy, false);
    atomic_init(&a->stop, false);
    a->jobs = xQueueCreate(1, sizeof(job_t));
    a->pcm = heap_caps_malloc_prefer(PCM_START, 2, DATA_CAPS, MALLOC_CAP_DEFAULT);
    a->pcm_cap = PCM_START;
    /* The stack in PSRAM: the task never touches flash (no NVS, no partition writes). */
    if (a->jobs == NULL || a->pcm == NULL || esp_mp3_dec_register() != ESP_AUDIO_ERR_OK ||
            xTaskCreateWithCaps(audio_task, "sentinel_audio", TASK_STACK, a, TASK_PRIORITY, &a->task, DATA_CAPS) !=
            pdPASS) {
        if (a->jobs != NULL) {
            vQueueDelete(a->jobs);
        }
        free(a->pcm);
        free(a);
        return ESP_ERR_NO_MEM;
    }
    *out_handle = a;
    return ESP_OK;
}

bool sentinel_audio_play(sentinel_audio_handle_t a, const sentinel_audio_batch_t *batch,
                         sentinel_audio_done_fn done, void *done_ctx)
{
    if (a == NULL || batch == NULL || done == NULL || batch->clips > SENTINEL_AUDIO_CLIPS) {
        return false;
    }
    bool idle = false;
    if (!atomic_compare_exchange_strong(&a->busy, &idle, true)) {
        return false;
    }
    atomic_store(&a->stop, false);
    const job_t job = {.batch = *batch, .done = done, .ctx = done_ctx};
    if (xQueueSend(a->jobs, &job, 0) != pdTRUE) {
        atomic_store(&a->busy, false);
        return false;
    }
    return true;
}

void sentinel_audio_stop(sentinel_audio_handle_t a)
{
    if (a != NULL && atomic_load(&a->busy)) {
        atomic_store(&a->stop, true);
    }
}

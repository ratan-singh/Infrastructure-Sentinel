// SPDX-License-Identifier: Apache-2.0
/* The application's memory policy and its heap watch. Internal RAM (one DMA-capable
 * region on the ESP32-S31) is left to the drivers that need it: Wi-Fi, the display's
 * SPI transfers, I2S, USB. Application data and every cJSON tree go to PSRAM. The
 * watch logs one `sentinel_mem` line every period (and one at once when GSP reports a
 * failed display render) so a hardware run shows the headroom over time. */

#include "app_memory.h"

#include <stdarg.h>
#include <stdatomic.h>
#include <stdbool.h>
#include <stdio.h>
#include <string.h>

#include "cJSON.h"
#include "esp_heap_caps.h"
#include "esp_log.h"
#include "esp_memory_utils.h"
#include "freertos/FreeRTOS.h"
#include "freertos/idf_additions.h"
#include "freertos/task.h"
#include "sdkconfig.h"

#define WATCH_STACK 3072        /* Formatting one line; the task table is in PSRAM. */
#define WATCH_PRIORITY 1        /* Just above idle: in nobody's way. */
#define FAIL_LINE_GAP_MS 5000   /* At most one render-fail line this often. */
#define RENDER_FAILED "Display render failed" /* GSP's log line for a frame that did not reach the panel. */
#define DATA_CAPS (MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT)

static const char *TAG = "sentinel_mem";

static atomic_uint s_render_fail;
static TaskHandle_t s_watch;
static vprintf_like_t s_vprintf;

void *app_memory_calloc(size_t count, size_t size)
{
    return heap_caps_calloc_prefer(count, size, 2, DATA_CAPS, MALLOC_CAP_DEFAULT);
}

static void *json_malloc(size_t size)
{
    return heap_caps_malloc_prefer(size, 2, DATA_CAPS, MALLOC_CAP_DEFAULT);
}

static void json_free(void *ptr)
{
    heap_caps_free(ptr);
}

void app_memory_json_in_psram(void)
{
    cJSON_Hooks hooks = {.malloc_fn = json_malloc, .free_fn = json_free};
    cJSON_InitHooks(&hooks);
}

/* The heap line ------------------------------------------------------------------- */

static void heap_line(bool warn, const char *what)
{
    const unsigned fails = atomic_load(&s_render_fail);
    const unsigned dma = MALLOC_CAP_DMA | MALLOC_CAP_INTERNAL;
    const unsigned int_free = (unsigned)heap_caps_get_free_size(MALLOC_CAP_INTERNAL);
    const unsigned int_big = (unsigned)heap_caps_get_largest_free_block(MALLOC_CAP_INTERNAL);
    const unsigned int_min = (unsigned)heap_caps_get_minimum_free_size(MALLOC_CAP_INTERNAL);
    const unsigned dma_free = (unsigned)heap_caps_get_free_size(dma);
    const unsigned dma_big = (unsigned)heap_caps_get_largest_free_block(dma);
    const unsigned ps_free = (unsigned)heap_caps_get_free_size(MALLOC_CAP_SPIRAM);
    const unsigned ps_big = (unsigned)heap_caps_get_largest_free_block(MALLOC_CAP_SPIRAM);
    if (warn) {
        ESP_LOGW(TAG, "%s int_free=%u int_big=%u int_min=%u dma_free=%u dma_big=%u ps_free=%u ps_big=%u "
                 "render_fail=%u", what, int_free, int_big, int_min, dma_free, dma_big, ps_free, ps_big, fails);
    } else {
        ESP_LOGI(TAG, "%s int_free=%u int_big=%u int_min=%u dma_free=%u dma_big=%u ps_free=%u ps_big=%u "
                 "render_fail=%u", what, int_free, int_big, int_min, dma_free, dma_big, ps_free, ps_big, fails);
    }
}

void app_memory_log(const char *stage)
{
    char what[32];
    snprintf(what, sizeof(what), "stage=%s", stage != NULL ? stage : "?");
    heap_line(false, what);
}

/* Each task's number (as `mosaico.py iris memory` lists it), name, priority and the least
 * stack it has had free, in bytes; once, when every task has started. */
static void task_table(void)
{
#if CONFIG_FREERTOS_USE_TRACE_FACILITY
    const UBaseType_t room = uxTaskGetNumberOfTasks() + 4;
    TaskStatus_t *tasks = heap_caps_calloc_prefer(room, sizeof(*tasks), 2, DATA_CAPS, MALLOC_CAP_DEFAULT);
    if (tasks == NULL) {
        return;
    }
    const UBaseType_t found = uxTaskGetSystemState(tasks, room, NULL);
    for (UBaseType_t i = 0; i < found; ++i) {
        ESP_LOGI(TAG, "task #%u %s prio=%u stack_min=%u%s", (unsigned)tasks[i].xTaskNumber, tasks[i].pcTaskName,
                 (unsigned)tasks[i].uxBasePriority, (unsigned)(tasks[i].usStackHighWaterMark * sizeof(StackType_t)),
                 esp_ptr_external_ram(tasks[i].pxStackBase) ? " psram" : "");
    }
    heap_caps_free(tasks);
#endif
}

/* GSP's render failures --------------------------------------------------------------- */

/* Every log line passes here: count GSP's render failures and wake the watch. Never logs. */
static int log_hook(const char *format, va_list args)
{
    if (format != NULL && strstr(format, RENDER_FAILED) != NULL) {
        atomic_fetch_add(&s_render_fail, 1);
        TaskHandle_t watch = s_watch;
        if (watch != NULL) {
            xTaskNotifyGive(watch);
        }
    }
    return s_vprintf(format, args);
}

/* The watch ----------------------------------------------------------------------------- */

static void watch_task(void *arg)
{
    const TickType_t period = (TickType_t)(uintptr_t)arg;
    TickType_t due = xTaskGetTickCount() + period;
    TickType_t last_fail = 0;
    bool any_fail = false;
    bool table = false;
    for (;;) {
        const TickType_t now = xTaskGetTickCount();
        const TickType_t wait = (TickType_t)(due - now) <= period ? due - now : 0;
        if (ulTaskNotifyTake(pdTRUE, wait) > 0) {
            const TickType_t at = xTaskGetTickCount();
            if (!any_fail || at - last_fail >= pdMS_TO_TICKS(FAIL_LINE_GAP_MS)) {
                heap_line(true, "render-fail");
                last_fail = at;
                any_fail = true;
            }
            continue;
        }
        heap_line(false, "tick");
        if (!table) {
            task_table();
            table = true;
        }
        due += period;
    }
}

esp_err_t app_memory_watch_start(uint32_t period_ms)
{
    if (s_watch != NULL) {
        return ESP_ERR_INVALID_STATE;
    }
    const TickType_t period = pdMS_TO_TICKS(period_ms > 1000 ? period_ms : 1000);
    TaskHandle_t task = NULL;
    /* Its stack in PSRAM: it never touches flash (no NVS, no partition writes). */
    if (xTaskCreateWithCaps(watch_task, "sentinel_mem", WATCH_STACK, (void *)(uintptr_t)period, WATCH_PRIORITY,
                            &task, DATA_CAPS) != pdPASS &&
            xTaskCreate(watch_task, "sentinel_mem", WATCH_STACK, (void *)(uintptr_t)period, WATCH_PRIORITY,
                        &task) != pdPASS) {
        return ESP_ERR_NO_MEM;
    }
    s_watch = task;
    s_vprintf = vprintf; /* ESP-IDF's default, until the exchange tells which one was set. */
    const vprintf_like_t previous = esp_log_set_vprintf(log_hook);
    if (previous != NULL && previous != log_hook) {
        s_vprintf = previous;
    }
    return ESP_OK;
}

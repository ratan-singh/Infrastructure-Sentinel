# app_memory

The console's memory policy on the device and the heap watch that shows it working.
Internal RAM on the ESP32-S31 is one DMA-capable region shared by Wi-Fi/lwIP, the
display's SPI transfers, I2S, USB and every task stack; the console's own data goes
to PSRAM so those drivers keep their headroom. ESP-IDF only (no Host build).

Public dependencies: ESP-IDF errors. Private: `heap`, FreeRTOS, `log`, cJSON.
`main` is its only user; no other component depends on it.

```c
app_memory_json_in_psram();        /* first thing in app_main */
app_memory_log("display");         /* after each start-up stage */
app_memory_watch_start(15000);     /* once everything has started */
```

## Policy

| What | Where | How |
| --- | --- | --- |
| Every cJSON tree (the model parses replies of up to 16 KiB on the UI loop: about 2,200 blocks and 30-40 KiB for a full one) | PSRAM, internal only when PSRAM is short | `app_memory_json_in_psram()`: `cJSON_InitHooks()` |
| The link's state and reply buffers, clips, the audio task's stack and PCM buffer | PSRAM | `heap_caps_*` with `MALLOC_CAP_SPIRAM` in those components |
| Any other `malloc()` above 2 KiB (the MP3 decoder, GSP's larger objects, the views, an incident's evidence lines) | PSRAM first | `CONFIG_SPIRAM_MALLOC_ALWAYSINTERNAL=2048` |
| Wi-Fi and lwIP buffers | internal, dynamic (unchanged) | not `CONFIG_SPIRAM_TRY_ALLOCATE_WIFI_LWIP`: it forces 16 static TX buffers and 16 static RX buffers (see `sdkconfig.defaults`) |
| The display path | nothing per frame | [`app_display`](../app_display/README.md): PSRAM DMA, one draw stripe |
| Stacks of tasks that write NVS (the link) or drive the panel (GSP) | internal | unchanged |

`app_memory_calloc()` is the same policy for application data (PSRAM, then the
default heap); never use it for DMA buffers or data touched with the flash cache off.

## The heap watch

One line per period (and per start-up stage), tag `sentinel_mem`, all sizes in bytes:

```text
I (<ms>) sentinel_mem: tick int_free=<n> int_big=<n> int_min=<n> dma_free=<n> dma_big=<n> ps_free=<n> ps_big=<n> render_fail=<count>
```

| Key | Meaning |
| --- | --- |
| `tick` / `stage=<name>` / `render-fail` | Periodic, after a start-up stage, or at once after GSP logged `Display render failed` (at most one every 5 s) |
| `int_free`, `int_big` | Internal RAM free, and its largest free block |
| `int_min` | The least internal RAM free since boot (summed per region) |
| `dma_free`, `dma_big` | DMA-capable internal RAM free and its largest block |
| `ps_free`, `ps_big` | PSRAM free and its largest block |
| `render_fail` | Frames GSP could not hand to the panel since boot |

At the first periodic line the watch also lists every task once:
`task #<n> <name> prio=<p> stack_min=<bytes>[ psram]`, where `<n>` is the number
`mosaico.py iris memory` reports (that command shows numbers, not names; it needs
`CONFIG_FREERTOS_USE_TRACE_FACILITY` and `CONFIG_ESP_IRIS_TASK_MEMORY_OBSERVATION`,
both in `sdkconfig.defaults`). Nothing here logs a token, a code or what is said.

## Contracts

- **Threading.** `app_memory_json_in_psram()` once, before any JSON is parsed (the
  hooks are global; a block may be freed with either allocator). `app_memory_log()`
  from task context. `app_memory_watch_start()` once: a task at priority 1 (3 KiB
  stack in PSRAM; it never touches flash) that also hooks `esp_log_set_vprintf()` to
  count GSP's render failures (it forwards every line unchanged and never logs from
  the hook). A heap line walks the allocator's metadata: not for hot paths.
- **Errors.** `app_memory_watch_start()` returns `ESP_ERR_INVALID_STATE` when called
  twice and `ESP_ERR_NO_MEM` when its task cannot start; the console runs without it.

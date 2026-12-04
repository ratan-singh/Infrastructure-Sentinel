# app_sentinel_audio

The board's speaker for spoken alerts (Sentinel ADR-0021), a port of the Lua console's
`voice.lua`: a chime first, a short vibration for a critical alert, then each MP3
clip Sentinel made for the batch. It knows nothing about Sentinel: the device link
([`app_sentinel_link`](../app_sentinel_link/README.md)) decides what to play, fetches
the clips and confirms them; `main` hands this component to the link as its player.
ESP-IDF only (no Host build); the simulator uses a stub player instead.

Public dependencies: ESP-IDF errors. Private: the ESP-Mosaico BSP (ES8311 speaker
through `esp_codec_dev`, its amplifier pin, the vibration motor),
`espressif/esp_audio_codec` (the simple decoder, MP3 only; pinned in
`main/idf_component.yml`), GPIO, `heap`, FreeRTOS, `esp_timer`.

```c
sentinel_audio_handle_t audio = NULL;
ESP_ERROR_CHECK(sentinel_audio_start(&audio));
sentinel_audio_batch_t batch = {.id = 7, .chime = SENTINEL_AUDIO_CHIME_CRITICAL, .volume = 100,
                                .buzz = true, .clips = 1, .clip = {mp3}, .clip_len = {mp3_len}};
if (!sentinel_audio_play(audio, &batch, done, ctx)) { /* busy: still yours, free(mp3) */ }
```

## Behaviour

- **Chime.** Synthesised sine tones at 24 kHz with 5 ms ramps, about -9 dBFS, 60 ms
  apart, as `voice.lua` CHIMES: critical 988/1319 Hz six times, warning 880-660 Hz,
  resolved 784-1047 Hz, test 523-659-784 Hz. It needs no clip and no network.
- **Buzz.** A critical batch runs the BSP vibration motor for the first 250 ms.
- **Clips.** 200 ms after the chime, 400 ms between clips. Each is decoded from
  memory with `esp_audio_simple_dec` (MP3) and written to the speaker; the speaker is
  opened at 24 kHz mono 16-bit (Sentinel's format) and reopened if a clip says
  otherwise. A clip that cannot be decoded is skipped and its reason kept; the others
  still play.
- **Speaker.** Opened on the first batch and then kept open, its I2S channel enabled:
  between batches the DAC is muted and the amplifier switched off on its enable pin
  (`BSP_AUDIO_PA_CTRL`), and both come back (20 ms of settling) before the next
  chime. Closing it after every batch made each next `esp_codec_dev_open()` disable
  an already disabled channel (`i2s_channel_disable: the channel has not been enabled
  yet`) and reallocate the I2S DMA buffers; now that happens only for a clip in
  another format.
- **Volume.** The batch's 60/80/100 % goes to `esp_codec_dev_set_out_vol()`.
- **Done.** The amplifier is switched off after each batch, the clips are freed, a
  line `batch <id>: <n> clip(s) in <ms> ms[: problem]` is logged (never what was said),
  then `done` is called with the first problem, or ok.

## Contracts

- **Threading.** `sentinel_audio_start()` once, in task context. The audio task
  (priority 5, above GSP's render task: it sleeps in I2S writes most of the time,
  and starving it would click; 6 KiB stack in PSRAM: it never touches flash, so it
  never runs with the cache off) plays one batch at a time.
  `sentinel_audio_play()` and `sentinel_audio_stop()` may be called from any task and
  never block; `done` runs on the audio task and must not block.
- **Ownership.** On `true`, `sentinel_audio_play()` takes the clips (heap memory,
  freed with `free()`) and calls `done` exactly once; on `false` (a batch is queued
  or playing, or bad arguments) the caller keeps them. The handle lives until reboot.
- **Stop.** `sentinel_audio_stop()` ends the batch within one 10 ms block of samples
  (or one MP3 frame); `done` follows with "stopped on the board".
- **Memory.** The task stack and one decode buffer (4.5 KiB, grown on request) in
  PSRAM; the MP3 decoder's state (about 28 KiB, opened and closed per clip, PSRAM
  above `CONFIG_SPIRAM_MALLOC_ALWAYSINTERNAL`); the speaker's I2S DMA buffers (about
  3 KiB internal) from its first batch on; the state (about 500 bytes, internal: its
  atomics). Every clip's memory is back when `done` is called.
- **Errors.** Start returns `ESP_ERR_INVALID_ARG` or `ESP_ERR_NO_MEM` with nothing
  left running (its PSRAM stack is required). Reasons given to `done` are short ASCII: "speaker unavailable",
  "speaker busy or unavailable", "the clip could not be played", "stopped on the
  board"; nothing here logs what is said.

## Needs a board

Loudness at 60/80/100 % (speech is quiet at 100 unless the clip is boosted,
and Sentinel boosts its clips), the codec's mono path and reopening at the clip's rate,
clicks at tone edges, between clips and when the amplifier comes on, idle hiss with
the speaker left open, the motor on LEDC, MP3 decode time with the stack and the
decoder in PSRAM, the task's stack high-water mark (`sentinel_mem` task table,
`mosaico.py iris memory`), and latency from Sentinel's answer to the first sound.

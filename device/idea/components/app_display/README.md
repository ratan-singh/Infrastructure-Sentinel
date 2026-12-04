# app_display

Adapts the BSP panel and optional touch to GSP's display configuration. It owns
application display policy (RGB565, byte order, rotation, TE and render alignment),
not UI behavior.
The public dependency is ESP-GSP; BSP, display-present, LCD and logging are private
implementation dependencies (and, with `CONFIG_APP_DISPLAY_PSRAM_DMA_DIRECT`, a link-time
wrap of `esp_lcd_new_panel_io_spi`). There is no dependency on `app_sentinel` or `main`.

```c
esp_gsp_esp_lcd_config_t display;
esp_err_t err = app_display_init(&display);
/* On ESP_OK, pass &display to esp_gsp_esp_lcd_start with the bundle config. */
```

The CO5300 QSPI panel requires both the refresh window's X origin and width to
be multiples of 4 pixels. `app_display_init()` explicitly sets GSP's
`render_alignment.x_pixels = 4` and `render_alignment.width_pixels = 4` on the
device. Keep both values: GSP defaults to no expansion, and the BSP's area rounder
only handles LVGL. Existing generated applications must apply the same change
to their device display configuration; updating the template does not patch them.

After changing display initialization, verify partial refresh on the physical
panel: repeated counter updates, the celebration animation, and scrolling in
applications that provide it. Check for shifted pixels, corruption and stale
regions. Host simulation and Iris screenshots cannot establish panel alignment;
Iris captures the pixel buffer before the panel transfer.

## Memory on the display path

With TE, GSP renders into one 34-line draw stripe (32 KiB of internal DMA RAM) and
the presenter copies it into a full frame in PSRAM, which goes to the CO5300 in 57
QSPI transfers of 8 KiB. The BSP creates the panel IO with `psram_dma_direct` off,
so ESP-IDF's SPI master copied each transfer into a temporary internal DMA buffer and
held up to ten of them (about 80 KiB) until the next frame; when internal RAM was
fragmented the frame failed with `ESP_ERR_NO_MEM` (`TE ticket N submit failed`,
`Display render failed: -11`) on every retry, and the panel froze. Two settings here:

- `CONFIG_APP_DISPLAY_PSRAM_DMA_DIRECT` (default y, `Kconfig`): `app_display` links
  with `--wrap=esp_lcd_new_panel_io_spi` and turns `psram_dma_direct` on in the BSP's
  call, so the SPI DMA reads the PSRAM frame itself (the S31's GDMA can; the BSP used
  it until a camera-preview change; the 40 MHz QSPI needs 20 MB/s). The display path
  then allocates nothing per frame. Neither the BSP nor ESP-IDF is modified.
- `drawbuf.buffers = 1`: one draw stripe, not the two (and a 4 KiB copy worker) the
  presenter picks when about 192 KiB of internal RAM is free at start; with TE a stripe
  is only copied, never sent, so the second saved little time.

Verify on the panel after changing either: animations (the accent arc, the takeover's
waveform), screen changes and scrolling, with no tearing, shifted pixels or stale
regions; `sentinel_mem` lines must show `render_fail=0`.

Call once from boot, before GSP starts; do not call from ISR or concurrently.
Configuration is copied to caller storage only on success. Hardware handles are
borrowed from the singleton BSP and remain alive until reboot. Optional touch
failure yields `ESP_OK` with `display.touch == NULL`; display failure propagates.
The caller owns configuration storage, not hardware handles; do not free those
handles or reinitialize the BSP while GSP uses them. Resolution, pixel clock (Hz),
rotation and TE wiring come from BSP settings. NULL output returns
`ESP_ERR_INVALID_ARG`; missing panel/io returns `ESP_ERR_INVALID_STATE`; other
display initialization errors propagate from the BSP.
Hardware initialization may block using driver timeouts; there is no additional
application deadline. Partial hardware initialization is not rolled back. Keep
Recovery running if UI startup cannot proceed.

Private helpers remain static in the source file. If private headers become
necessary, put them under `private/` and declare only `PRIV_INCLUDE_DIRS`.

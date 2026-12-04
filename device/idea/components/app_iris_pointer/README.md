# app_iris_pointer

A device-only test hook: it registers ESP-Iris's optional `pointer/v1` RPC profile
(service `0x1001`, method `1`; ESP-Iris `protocol/spec.md`, "Reserved optional RPC
service profiles", and `esp_iris_service_profiles.h`) so that a host can inject
touches into the running console over USB (or Iris's TCP transport), exactly where a
finger would land. It draws nothing and decides nothing; `main` starts it once GSP runs.

Public dependencies: ESP-GSP (the handle in the API). Private: `esp_iris`, FreeRTOS.
It never imports the console, the link or `main`.

| Path | Purpose |
| --- | --- |
| `include/iris_pointer.h` | Start the profile; take the samples it received |
| `iris_pointer.c` | The RPC handler, the sample ring |

## The profile

A request carries one 12-byte little-endian sample `<BBhhHI>`: phase (0 begin, 1 move,
2 end), a reserved 0, x and y in display pixels from the top left, a reserved 0 and a
sequence number. The handler clamps x and y to the display (`width` x `height` given to
`iris_pointer_start()`), hands the sample to GSP with `esp_gsp_inject_touch(x, y,
phase != end)`, and answers the sample as accepted (the clamped coordinates). A
malformed request (another size, phase above 2) is refused with `ESP_ERR_INVALID_SIZE`,
and one that GSP does not accept with `ESP_FAIL`; nothing is kept then.

A tap is a begin and an end at one point; a hold is a begin, a wait above GSP's 500 ms
long press, and an end; a drag is a begin, moves and an end. The host side is
ESP-Iris's gateway (`iris_gateway/hub.py`), which maps its normalised points onto the
display size it reads from SCREEN MEDIA.OPEN.

GSP feeds injected samples to its gesture classifier directly, around the pointer
observer that the console uses to scroll a page (`gsp_app_feed_pointer`), so the handler
also keeps each accepted sample in a 32-deep ring; the console takes them on its UI
loop through `iris_pointer_take()` (wired by `main` as the controller's `pointer`
callback) and scrolls with them. Should a runtime route injected samples through the
observer as well, the controller drops the ring's copies (it ignores them while the
observer reported samples within the last 250 ms).

## Contracts

- **Threading.** `iris_pointer_start()` runs once in task context after GSP started.
  The RPC handler runs on Iris's task: it does not block (`esp_gsp_inject_touch` queues
  the sample; the ring is guarded by a spinlock). `iris_pointer_take()` may run on any
  task and never blocks.
- **Scope.** A test hook for development boards: anyone who can reach Iris (USB, or the
  TCP transport on the board's network) can tap the screen, as they can already update
  the firmware through it. It changes no stored state.
- **Errors.** Start returns `ESP_ERR_INVALID_ARG` (no handle, zero or oversized
  dimensions), `ESP_ERR_INVALID_STATE` (started already) or Iris's registration error.

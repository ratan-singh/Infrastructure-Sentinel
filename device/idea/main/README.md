# main: device composition root

Routes cJSON to PSRAM, initializes platform services, starts Recovery, loads the UI
bundle, prepares the display, starts GSP, starts the speaker and the Sentinel device
link, attaches the console controller to them, registers the Iris pointer/v1 test hook
and starts the heap watch (`sentinel_mem`, every 15 s), in that order; a heap line
follows each stage ([`app_memory`](../components/app_memory/README.md)).
It contains no input handling, animation, drawing or network rules and exports no
headers.

Private dependencies: `app_display`, `app_iris_pointer`, `app_memory`, `app_sentinel`,
`app_sentinel_audio`, `app_sentinel_link`, Iris, Recovery, bundle loading, screen
mirroring, `esp_timer` (the controller's clock, the same one the link uses), NVS and
logging. Shared product/platform components retain
their names. Central dependency pins/overrides live in `idf_component.yml`.

ESP-IDF invokes `app_main()` once in task context; it takes no parameters and
returns after startup. Its private composition context retains only owned opaque
handles; UI, controller and link live until reboot. The link reads Vibe Mode's
shared information itself (see [`app_sentinel_link`](../components/app_sentinel_link/README.md));
`main` only adapts its non-blocking `take` (with the shown screen's document), `status`
and `voice` calls to the controller's source, setup and voice callbacks, and the
controller's actions (acknowledge, re-check, voice on/off and volume, test, refresh) to
the link's calls. Voice is on by default. Touches a host injects over Iris
([`app_iris_pointer`](../components/app_iris_pointer/README.md)) reach GSP like real
ones and the controller's `pointer` callback (for scrolling). If
the link cannot start (out of memory), Home still explains that the network did not
start. Bundle or display initialization failure leaves Recovery reachable; other
unrecoverable initialization errors use ESP-IDF's error-check policy. Build/run the
project through the workspace launcher described in the root README.

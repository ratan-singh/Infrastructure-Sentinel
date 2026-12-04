# Infrastructure Sentinel

Your lab or server room at a glance, on your desk. Sentinel shows the machines, services and test benches that your own
Infrastructure Sentinel server watches, says critical alerts out loud, and lets you acknowledge an incident by holding a
button on the screen.

The board is the console; the monitoring runs on the open-source Sentinel server on your network (a Linux machine, a
Raspberry Pi or a Mac): https://github.com/ratan-singh/Infrastructure-Sentinel

Tested on an ESP-Mosaico with Vibe Mode 0.2.1 and Sentinel server 0.15.0.

# Feature highlights

1. One glance: a ring of every system Sentinel checks, healthy ones in steel and problems in amber or red, with the
   counts of hosts, services and readiness profiles that are fine.
2. Spoken alerts: when an incident turns critical, the board chimes, takes over the screen and says what is wrong
   ("Pardon the interruption. ... is failing."). Hold to acknowledge it right there, or choose Later.
3. Worst first: Systems lists hosts and services with the problems on top; tap one for its details.
4. Incidents in hand: Alerts lists what is open; hold to acknowledge stops the reminders for everyone.
5. Ready or not: Ready shows whether each test bench or environment is ready to use; hold to re-check now.
6. No typing on the board: pair it with a one-time code from the server's dashboard.

# Screens

- Home: the systems ring, hosts / services / ready counts, the most urgent problem and whether voice is on.
- Systems: hosts (CPU, memory, disk, last report) and service checks, worst first; a page for each.
- Alerts: open incidents by severity; a page for each with HOLD TO ACKNOWLEDGE.
- Ready: readiness profiles and their verdicts; HOLD TO RE-CHECK.
- More: voice on or off, volume 60 / 80 / 100 and a test; connection state and refresh; the server and the board's name.

# Quick start

1. Install the Sentinel server on a machine on the same network as the board (see "Quick start" in the GitHub README).
   It listens on port 8710 and has a web dashboard.
2. Optional, for spoken alerts: on the server run `sentinel notify add --name board --kind board` and enable its AI
   provider (an OpenAI API key) for the speech. Without it the board still chimes and shows the alert.
3. Create a pairing code: in the dashboard, Admin > Boards > Pair a board, or on the server
   `sentinel device pair-code --name my-board`. The code is shown once and works once, for 10 minutes.
4. On the board, in Vibe Mode: connect Wi-Fi in Settings > Wi-Fi. Then in Settings > Shared Info, tap + and add two
   entries:
   - `sentinel_server` = `http://<your server's address>:8710`
   - `sentinel_code` = the code (upper or lower case; the dash is optional)
5. Add this IDEA with its code and run it. It pairs within a few seconds and shows Home. The board keeps its own
   device token in the IDEA's private storage, not in Shared Info; the used code is worthless.

To pair again later (a new server, or the board's token was revoked on the server), set a new `sentinel_code` in
Vibe Mode and run the IDEA again.

# Known limitations

- Local network only: the board talks to the server over plain HTTP with its own revocable token. Use it on a network
  you trust.
- The board asks the server for news every 15 seconds, and the server opens a critical incident after one minute of
  failures, so an alert can take a little over a minute to arrive.
- Spoken alerts need an OpenAI API key on the server; each sentence is one text-to-speech request.
- Shared Info can be read by every IDEA on the board. That is why only a short-lived, single-use code goes there.
- The board screens are in English.
- Tested on one board so far.

# Related links

- Source code (server, dashboard, Node Agent, this console): https://github.com/ratan-singh/Infrastructure-Sentinel
- How pairing works: docs/adr/0023-mosaico-idea-and-device-pairing.md in that repository

# Acknowledgements

- Built with the esp-mosaico-vibe toolkit, ESP-GSP and LVGL, with Espressif's audio components for the speaker.
- Fonts under the SIL Open Font License 1.1: Orbitron (here "Sentinel Display Bold"), Rajdhani, and Noto Sans SC (here
  "Sentinel Text SC", for the Chinese name).

Turn the ESP-Mosaico into a desk console for your lab or server room. It shows the machines, services and test
benches that your own Infrastructure Sentinel server watches, speaks critical alerts out loud, and lets you acknowledge
an incident by holding a button on the screen.

The board talks only to your Sentinel server on your local network. The server is open source and runs on a Linux
machine, a Raspberry Pi or a Mac. Tested on one ESP-Mosaico (Vibe Mode 0.2.1) with Sentinel server 0.15.1.

## What it does

- One glance: a ring of every system Sentinel checks. Healthy ones stay grey; problems turn amber or red.
- It tells you: when an incident turns critical, the board chimes, takes over the screen and says what is wrong, for
  example "Lab server 3 is critical: CPU temperature 96 C, above its 90 C limit."
- Hold to acknowledge: acknowledge an incident from the board and the reminders stop for everyone. Each incident shows
  its timeline, its evidence and a suggested check (Sentinel never runs it for you).
- Worst first: Systems lists hosts (CPU, memory, disk, temperature) and service checks with the problems on top. Tap
  one for its own page.
- Ready or not: is the test bench ready to use? One ring per readiness profile; hold to check again now.
- No typing on the board: pair it with a one-time code from the server's dashboard.

## What you need

- An ESP-Mosaico connected to Wi-Fi.
- The Sentinel server, version 0.15.0 or later, on the same network: https://github.com/ratan-singh/Infrastructure-Sentinel
  (Linux, Raspberry Pi or macOS, with Python 3.12 or later).
- Optional, for spoken alerts: an OpenAI API key on the server. Without it the board still chimes and shows the alert.

## Set it up

1. Install the server and open its dashboard on port 8710. The "Quick start" in the GitHub README takes a few minutes.
2. In the dashboard, open Admin > Boards > Pair a board, name the board and copy the code. The code works once, for
   10 minutes.
3. On the board, in Vibe Mode > Settings > Shared Info, tap + and add two entries:
   - `sentinel_server` = `http://<server address>:8710`
   - `sentinel_code` = the code
4. Add this IDEA with its code and run it. It pairs in a few seconds and shows Home.

The board keeps its own token in the IDEA's private storage, not in Shared Info, and a used code is worthless. To pair
again (a new server, or the token was revoked), set a new `sentinel_code` and run the IDEA again.

For spoken alerts, add the board as a notification channel on the server (`sentinel notify add --name board --kind
board`) and enable its AI provider with your OpenAI key.

## Good to know

- Local network only: the board talks to the server over plain HTTP with its own revocable token. Use a network you
  trust.
- An alert can take a little over a minute to arrive: the server opens a critical incident after one minute of
  failures, and the board checks for news every 15 seconds.
- With spoken alerts on, the server sends each sentence to OpenAI to be turned into speech.
- The board screens are in English.

## Source code and licence

The server, dashboard, Node Agent and this console are open source under Apache-2.0:
https://github.com/ratan-singh/Infrastructure-Sentinel. How pairing works: docs/adr/0023 in that repository.

Built with the esp-mosaico-vibe toolkit, ESP-GSP, LVGL and Espressif's audio components. Fonts under the SIL Open Font
License 1.1: Orbitron (as "Sentinel Display Bold"), Rajdhani, and Noto Sans SC (as "Sentinel Text SC").

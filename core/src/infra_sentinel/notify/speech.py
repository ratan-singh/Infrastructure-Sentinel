"""Speech for the board's spoken alerts (ADR-0021): a sentence to an MP3 clip the board's player can stream.

The board's player decodes MP3 only (it has no WAV/PCM decoder) and its speaker is quiet, so clips are made the way
that was tuned by ear on this board (2026-11-24): OpenAI `gpt-4o-mini-tts` with delivery instructions, about +8 dB
RMS with a look-ahead peak limiter (peaks at -1 dBFS), then 24 kHz mono MP3. The default voice is `onyx` as a calm
British AI butler; a plain announcer style is a setting.

Only the announcement is sent to the provider: a sentence written from what the dashboard and Telegram already show
(an incident's title, a short summary, the likely cause). Speech needs the AI provider to be enabled
(SENTINEL_AI_ENABLED with its key file), the same switch that lets incident text leave the core.

This is not AI in the sense of ADR-0008: nothing is generated or decided, the sentence is fixed before it is voiced,
and a missing clip only means the board plays its chime and shows the text. So the notification path still never
imports the AI package: the key file is read here, with the same rules (mode 600, one line, never logged).
"""

from __future__ import annotations

import array
import collections
import importlib.util
import math
import os
import stat
import sys
from pathlib import Path

from infra_sentinel.config import Settings
from infra_sentinel.notify import DeliveryError
from infra_sentinel.notify.http import post_json

ANNOUNCE = "Speak loudly, clearly and a little slower, like a public announcement."
BUTLER = (
    "Voice: a calm, composed, refined British male AI assistant, like a discreet and highly capable butler. "
    "Tone: polite, unflappable and quietly confident, with a hint of dry wit. Accent: received pronunciation. "
    "Delivery: crisp, precise diction at a measured pace, clear enough for a small speaker."
)
STYLES = {"announcer": ANNOUNCE, "butler": BUTLER}  # SENTINEL_VOICE_PERSONA
SAMPLE_RATE = 24000  # OpenAI "pcm": 24 kHz, 16-bit little-endian, mono
MAX_PCM = 8 * 1024 * 1024  # about 170 s of audio; an announcement is a few seconds
TIMEOUT_S = 45.0
GAIN_DB = 12.0  # with the limiter: about +8 dB RMS, tuned by ear on this board
CEILING_DB = -1.0
BIT_RATE = 64


class SpeechError(Exception):
    """No clip: the board then plays its chime and shows the text. The message is safe to show (never the key)."""


def unavailable(settings: Settings) -> str | None:
    """None if clips can be made; otherwise why not, in words for the dashboard."""
    if not settings.ai_enabled or settings.ai_key_file is None:
        return "speech needs the AI provider (SENTINEL_AI_ENABLED and its key file): chime only"
    if importlib.util.find_spec("lameenc") is None:
        return "the MP3 encoder (lameenc) is not installed: chime only"
    return None


def read_key(path: Path | None) -> str:
    """The provider key from its private file. Raises SpeechError naming the problem, never the content."""
    if path is None:
        raise SpeechError("no API key file is configured (SENTINEL_AI_KEY_FILE)")
    try:
        mode = stat.S_IMODE(os.stat(path).st_mode)
        key = path.read_text(encoding="utf-8").strip()
    except OSError as e:
        raise SpeechError(f"API key file unreadable ({e.strerror or type(e).__name__})") from None
    if mode & 0o077:
        raise SpeechError("API key file is accessible to other users (chmod 600)")
    if not key or "\n" in key:
        raise SpeechError("API key file must hold one key")
    return key


def synthesize(settings: Settings, text: str) -> bytes:
    """The MP3 clip for `text`. Raises SpeechError."""
    key = read_key(settings.ai_key_file)
    payload = {
        "model": settings.voice_model,
        "voice": settings.voice_name,
        "input": text,
        "instructions": STYLES[settings.voice_persona],
        "response_format": "pcm",
    }
    url = settings.ai_base_url.rstrip("/") + "/audio/speech"
    timeout = min(float(settings.ai_timeout_s), TIMEOUT_S)
    try:
        _, pcm = post_json(url, payload, {"Authorization": f"Bearer {key}"}, timeout, MAX_PCM)
    except DeliveryError as e:
        raise SpeechError(f"the speech provider did not answer usefully: {str(e).replace(key, '***')}") from None
    if len(pcm) < SAMPLE_RATE // 10:  # under 50 ms of audio
        raise SpeechError("the speech provider returned no audio")
    return to_mp3(boost(pcm))


def boost(pcm: bytes, sr: int = SAMPLE_RATE, gain_db: float = GAIN_DB, ceiling_db: float = CEILING_DB
          ) -> array.array[int]:  # fmt: skip
    """Gain with a look-ahead peak limiter (5 ms look-ahead, instant attack, 120 ms release): louder speech that never
    clips. `pcm` is 16-bit little-endian mono; returns 16-bit samples. Pure Python, about 0.2 s per second of audio."""
    x = array.array("h")
    x.frombytes(pcm[: len(pcm) // 2 * 2])
    if sys.byteorder == "big":
        x.byteswap()
    n = len(x)
    out = array.array("h", bytes(2 * n))
    if not n:
        return out
    gain = 10 ** (gain_db / 20)
    ceil = 10 ** (ceiling_db / 20) * 32767.0
    ahead = max(1, int(sr * 0.005))
    release = math.exp(-1.0 / (sr * 0.120))
    # peak[i]: the loudest gained sample in [i, i + ahead), by a sliding-window maximum walked from the end.
    peak = array.array("f", bytes(4 * n))
    window: collections.deque[int] = collections.deque()
    for j in range(n - 1, -1, -1):
        v = abs(x[j])
        while window and abs(x[window[-1]]) <= v:
            window.pop()
        window.append(j)
        if window[0] >= j + ahead:
            window.popleft()
        peak[j] = abs(x[window[0]]) * gain
    level = 1.0
    for i in range(n):
        need = ceil / peak[i] if peak[i] > ceil else 1.0
        level = need if need < level else need + (level - need) * release
        out[i] = int(max(-ceil, min(ceil, x[i] * gain * level)))
    return out


def to_mp3(samples: array.array[int], sr: int = SAMPLE_RATE) -> bytes:
    import lameenc  # type: ignore[import-not-found]  # no type stubs; a small C extension (ADR-0021)

    encoder = lameenc.Encoder()  # takes 16-bit samples in the machine's own byte order, as `boost` returns them
    encoder.set_bit_rate(BIT_RATE)
    encoder.set_in_sample_rate(sr)
    encoder.set_channels(1)
    encoder.set_quality(2)
    return bytes(encoder.encode(samples.tobytes()) + encoder.flush())

"""OpenAI provider: Chat Completions with a JSON object answer.

The API key is read from its mode-600 file at every call (never stored elsewhere, never logged) and masked out of
every error. The base URL is configurable for OpenAI-compatible endpoints and tests.
"""

from __future__ import annotations

import json
import os
import stat
from typing import Any

from infra_sentinel.ai import AIError
from infra_sentinel.config import Settings
from infra_sentinel.notify import DeliveryError
from infra_sentinel.notify.http import post_json

MAX_REPLY = 512 * 1024


def read_key(settings: Settings) -> str:
    path = settings.ai_key_file
    if path is None:
        raise AIError("no API key file is configured (SENTINEL_AI_KEY_FILE)")
    try:
        mode = stat.S_IMODE(os.stat(path).st_mode)
        key = path.read_text(encoding="utf-8").strip()
    except OSError as e:
        raise AIError(f"API key file unreadable ({e.strerror or type(e).__name__})") from None
    if mode & 0o077:
        raise AIError("API key file is accessible to other users (chmod 600)")
    if not key or "\n" in key:
        raise AIError("API key file must hold one key")
    return key


def complete(settings: Settings, system: str, user: str) -> tuple[Any, int | None]:
    """One request; returns (the parsed JSON answer, total tokens used or None)."""
    key = read_key(settings)
    payload = {
        "model": settings.ai_model,
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
        "response_format": {"type": "json_object"},
    }
    url = settings.ai_base_url.rstrip("/") + "/chat/completions"
    try:
        _, body = post_json(url, payload, {"Authorization": f"Bearer {key}"}, settings.ai_timeout_s, MAX_REPLY)
    except DeliveryError as e:
        raise AIError(f"the AI provider did not answer usefully: {str(e).replace(key, '***')}") from None
    try:
        data = json.loads(body)
        content = data["choices"][0]["message"]["content"]
        usage = data.get("usage", {}).get("total_tokens")
        return json.loads(content), int(usage) if isinstance(usage, int) else None
    except (ValueError, KeyError, IndexError, TypeError):
        raise AIError("the AI provider's reply could not be read") from None

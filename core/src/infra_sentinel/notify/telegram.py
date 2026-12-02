"""Telegram channel: a bot sends the message to one chat (Bot API `sendMessage`).

The bot token (from @BotFather) lives in a mode-600 credential file; the chat id is configuration. The token is part
of the API URL, so it is masked out of every error.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

from infra_sentinel.notify import TELEGRAM_TOKEN_RE, DeliveryError, Message, read_secret
from infra_sentinel.notify.http import post_json

API = "https://api.telegram.org"


def send(params: Mapping[str, Any], message: Message, timeout_s: float) -> None:
    token = read_secret(str(params["credential_file"]))
    if not TELEGRAM_TOKEN_RE.fullmatch(token):
        raise DeliveryError("credential file does not hold a Telegram bot token (digits:secret)")
    payload = {"chat_id": params["chat_id"], "text": message.text, "disable_web_page_preview": True}
    try:
        _, body = post_json(f"{API}/bot{token}/sendMessage", payload, {}, timeout_s)
    except DeliveryError as e:
        raise DeliveryError(str(e).replace(token, "***")) from None
    try:
        ok = json.loads(body).get("ok") is True
    except (ValueError, AttributeError):
        ok = False
    if not ok:
        raise DeliveryError("Telegram did not confirm the message")

"""Generic webhook channel: POSTs JSON with a `text` field (understood by Slack, Mattermost and similar incoming
webhooks) plus structured fields. An optional credential file holds a bearer token sent as `Authorization`."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from infra_sentinel.notify import DeliveryError, Message, read_secret
from infra_sentinel.notify.http import post_json


def send(params: Mapping[str, Any], message: Message, timeout_s: float) -> None:
    headers = {}
    if params.get("credential_file"):
        token = read_secret(str(params["credential_file"]))
        headers["Authorization"] = f"Bearer {token}"
    payload = {
        "text": message.text,
        "source": "infra-sentinel",
        "event": message.event,
        "severity": message.severity,
        "incident": message.incident,
    }
    try:
        post_json(str(params["url"]), payload, headers, timeout_s)
    except DeliveryError as e:
        text = str(e)
        if headers:
            text = text.replace(headers["Authorization"].removeprefix("Bearer "), "***")
        raise DeliveryError(text) from None

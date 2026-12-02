"""Notifications (S3; ADR-0011): channel configuration, message text, quiet hours and the delivery relevance rules.

The in-app channel is the incident list itself (dashboard and board). Remote channels are pluggable senders
(`webhook`, `telegram`) with the same interface: `send(params, message, timeout_s)`, raising DeliveryError. Their
secrets live in a mode-600 file named in the channel's params; they are read at send time and never stored, logged or
put into an error message. The `board` channel (ADR-0021) is pulled, not pushed: the board collects its announcements
when it polls, speaks them and confirms (notify.board); it has no secret.

Delivery is decided twice: when an incident changes (routing by severity, deferral by quiet hours and cooldown) and
again when a message is due (`relevance`): a message whose news is out of date is SUPERSEDED rather than sent.
"""

from __future__ import annotations

import datetime as dt
import ipaddress
import os
import re
import stat
import urllib.parse
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from infra_sentinel.domain.incidents import SEVERITY_RANK
from infra_sentinel.domain.states import Severity

KINDS = ("webhook", "telegram", "board")
PULL_KINDS = ("board",)  # collected by the device, never sent by the dispatcher
OPEN_EVENTS = ("opened", "reopened", "escalated", "reminder")
TELEGRAM_TOKEN_RE = re.compile(r"\d{3,15}:[A-Za-z0-9_-]{20,100}")
MESSAGE_MAX = 1000


class ChannelConfigError(ValueError):
    pass


class DeliveryError(Exception):
    """A failed delivery. The message is safe to store and show: it never contains a URL or a secret."""


@dataclass(frozen=True)
class Message:
    text: str
    event: str
    severity: str | None
    incident: dict[str, Any] | None


Sender = Callable[[Mapping[str, Any], Message, float], None]


# --- Channel configuration ------------------------------------------------------------------------------------------


def normalize_channel(kind: str, params: Mapping[str, Any]) -> dict[str, Any]:
    if kind == "webhook":
        allowed = {"url", "credential_file"}
    elif kind == "telegram":
        allowed = {"chat_id", "credential_file"}
    elif kind == "board":
        unknown = set(params) - {"speech"}
        if unknown:
            raise ChannelConfigError(f"unknown parameters for board: {', '.join(sorted(unknown))}")
        speech = params.get("speech", True)
        if not isinstance(speech, bool):
            raise ChannelConfigError("speech must be true (chime and spoken sentence) or false (chime only)")
        return {"speech": speech}
    else:
        raise ChannelConfigError(f"unknown channel kind {kind!r}; expected one of {', '.join(KINDS)}")
    unknown = set(params) - allowed
    if unknown:
        raise ChannelConfigError(f"unknown parameters for {kind}: {', '.join(sorted(unknown))}")
    out: dict[str, Any] = {}
    cred = params.get("credential_file")
    if cred is not None:
        if not isinstance(cred, str) or not cred.startswith("/"):
            raise ChannelConfigError("credential_file must be an absolute path")
        out["credential_file"] = cred
    if kind == "webhook":
        url = params.get("url")
        parts = urllib.parse.urlsplit(url) if isinstance(url, str) else None
        if parts is None or parts.scheme not in ("http", "https") or not parts.hostname:
            raise ChannelConfigError("url must be an http:// or https:// URL")
        if parts.username or parts.password or parts.fragment:
            raise ChannelConfigError("url must not contain credentials or a fragment (use credential_file)")
        out["url"] = url
    else:
        chat = params.get("chat_id")
        if not isinstance(chat, str) or not re.fullmatch(r"-?\d{1,20}|@[A-Za-z0-9_]{5,64}", chat):
            raise ChannelConfigError("chat_id must be a numeric chat id or @channelname")
        if cred is None:
            raise ChannelConfigError("telegram needs credential_file (a mode-600 file holding the bot token)")
        out["chat_id"] = chat
    return out


def read_secret(path: str) -> str:
    """The first line of a private file. Raises DeliveryError naming the problem, never the content."""
    try:
        info = os.stat(path)
        with open(path, encoding="utf-8") as f:
            value = f.readline().strip()
    except OSError as e:
        raise DeliveryError(f"credential file unreadable ({e.strerror or type(e).__name__})") from None
    if stat.S_IMODE(info.st_mode) & 0o077:
        raise DeliveryError("credential file is accessible to other users (chmod 600)")
    if not value:
        raise DeliveryError("credential file is empty")
    return value


def sender(kind: str) -> Sender:
    """The push sender of a channel kind. A pulled kind (`board`) has none: the device collects its messages."""
    from infra_sentinel.notify import telegram, webhook

    senders: dict[str, Sender] = {"webhook": webhook.send, "telegram": telegram.send}
    return senders[kind]


def is_private_host(host: str) -> bool:
    try:
        address = ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        return host.lower() == "localhost"
    return address.is_loopback or address.is_private or address.is_link_local


# --- Quiet hours ----------------------------------------------------------------------------------------------------


QuietHours = tuple[dt.time, dt.time]


def parse_quiet_hours(value: str) -> QuietHours | None:
    if not value.strip():
        return None
    match = re.fullmatch(r"\s*(\d{1,2}):(\d{2})\s*-\s*(\d{1,2}):(\d{2})\s*", value)
    if not match:
        raise ValueError("expected HH:MM-HH:MM")
    h1, m1, h2, m2 = (int(g) for g in match.groups())
    start, end = dt.time(h1, m1), dt.time(h2, m2)  # raises ValueError when out of range
    if start == end:
        raise ValueError("start and end must differ")
    return start, end


def quiet_until(now: dt.datetime, window: QuietHours | None, tz: dt.tzinfo | None = None) -> dt.datetime | None:
    """If `now` falls in the quiet window (local time, or `tz`), when it ends; otherwise None."""
    if window is None:
        return None
    local = now.astimezone(tz)
    start, end = window
    t = local.timetz().replace(tzinfo=None)
    inside = start <= t < end if start < end else (t >= start or t < end)
    if not inside:
        return None
    end_today = local.replace(hour=end.hour, minute=end.minute, second=0, microsecond=0)
    ends = end_today if end_today > local else end_today + dt.timedelta(days=1)
    return ends.astimezone(dt.UTC)


# --- Message text ---------------------------------------------------------------------------------------------------


def duration_text(delta: dt.timedelta) -> str:
    s = max(0, int(delta.total_seconds()))
    if s < 60:
        return f"{s} s"
    if s < 3600:
        return f"{s // 60} min"
    if s < 86400:
        return f"{s // 3600} h {(s % 3600) // 60} min"
    return f"{s // 86400} d {(s % 86400) // 3600} h"


def local_time(value: str, tz: dt.tzinfo | None = None) -> str:
    return dt.datetime.fromisoformat(value).astimezone(tz).strftime("%H:%M")


def format_message(event: str, incident: Any, now: dt.datetime, tz: dt.tzinfo | None = None,
                   cause: str | None = None) -> str:  # fmt: skip
    """Plain ASCII text for one event about one incident (an IncidentRecord), with its probable cause if known."""
    sev = incident.severity.value
    began = dt.datetime.fromisoformat(incident.started_at)  # durations count from when the condition began
    ref = f"(Sentinel {incident.id})"
    if event == "opened":
        text = f"[{sev}] {incident.title}: {incident.summary}. Since {local_time(incident.started_at, tz)}. {ref}"
    elif event == "escalated":
        text = f"[CRITICAL] {incident.title} escalated from WARNING: {incident.summary}. {ref}"
    elif event == "reopened":
        text = f"[{sev}] {incident.title} is back: {incident.summary}. {ref}"
    elif event == "reminder":
        text = (
            f"[REMINDER] {incident.title} is still {sev} after {duration_text(now - began)} and not acknowledged: "
            f"{incident.summary}. {ref}"
        )
    elif event == "resolved":
        end = dt.datetime.fromisoformat(incident.resolved_at) if incident.resolved_at else now
        text = f"[RESOLVED] {incident.title} ({sev}) after {duration_text(end - began)}: {incident.resolution}. {ref}"
    else:
        raise ValueError(f"unknown event {event!r}")
    if cause and event != "resolved":
        text = text.removesuffix(f" {ref}") + f" Likely cause: {cause}. {ref}"
    return text.encode("ascii", "replace").decode("ascii")[:MESSAGE_MAX]


def incident_payload(incident: Any) -> dict[str, Any]:
    return {
        "id": incident.id,
        "resource": incident.resource_name,
        "resource_kind": incident.resource_kind,
        "severity": incident.severity.value,
        "status": incident.status,
        "title": incident.title,
        "summary": incident.summary,
        "started_at": incident.started_at,
        "opened_at": incident.opened_at,
        "resolved_at": incident.resolved_at,
        "acknowledged": incident.acknowledged_at is not None,
    }


# --- Relevance at send time -----------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Told:
    """What a channel has been told about one incident, from its SENT history."""

    open: bool = False
    severity: Severity | None = None
    last_at: str | None = None
    reminders: int = 0


def told_from(history: Sequence[tuple[str, str | None, str]]) -> Told:
    """`history`: (event, severity, sent_at) of SENT notifications for one incident and channel, oldest first."""
    told = Told()
    for event, severity, at in history:
        if event in OPEN_EVENTS:
            sev = Severity(severity) if severity else Severity.WARNING
            best = sev if told.severity is None or SEVERITY_RANK[sev] > SEVERITY_RANK[told.severity] else told.severity
            told = Told(True, best, at, told.reminders + (event == "reminder"))
        elif event == "resolved":
            told = Told(False, None, at, 0)
    return told


def relevance(event: str, severity: str | None, incident: Any | None, told: Told) -> str | None:
    """None if the message should be sent now; otherwise why it is superseded."""
    if incident is None:
        return "incident no longer exists"
    if event in ("opened", "reopened", "escalated", "reminder") and not incident.active:
        return "resolved before it was sent"
    if event in ("opened", "reopened"):
        sev = Severity(severity) if severity else incident.severity
        if told.open and told.severity is not None and SEVERITY_RANK[told.severity] >= SEVERITY_RANK[sev]:
            return "already notified"
    if event == "escalated" and told.open and told.severity is Severity.CRITICAL:
        return "already notified"
    if event == "reminder" and incident.acknowledged_at is not None:
        return "acknowledged"
    if event == "resolved":
        if incident.active:
            return "active again before it was sent"
        if not told.open:
            return "the channel was never told it was open"
    return None

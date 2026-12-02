"""Notification dispatcher: turns incident changes into messages on the configured channels (ADR-0011).

Runs in the scheduler tick, after the incident engine, and never blocks it: sends happen on a small thread pool and
their outcomes are collected on later ticks.

1. Enqueue (routing): each change becomes one PENDING message per enabled channel whose `min_severity` it meets.
   WARNING news is deferred to the end of quiet hours; a reopened incident is deferred until the cooldown since the
   last message about it to that channel has passed (no alert storms from flapping).
2. Reminders: an unacknowledged CRITICAL incident is re-announced every `notify_remind_every_s` (at most 6 times).
3. Dispatch: due messages are re-checked against the incident as it is *now* (`notify.relevance`): out-of-date news
   is SUPERSEDED, never sent. The text is written at send time.
4. Delivery: each outcome is recorded by the sending thread as soon as the send returns. Failures are retried with
   backoff (30 s, 2 min, 10 min, 30 min) and then marked FAILED; the queue is bounded (oldest PENDING are DROPPED
   beyond 200). Each channel's last success / failure feeds self-health. Delivery is at-least-once: a crash between
   a send and its record (milliseconds) can repeat a message after restart.

The board's spoken alerts (ADR-0021) are routed here like any channel but never sent from here: the board collects
them (notify.board). Each tick only supersedes the board's waiting messages that no longer matter.
"""

from __future__ import annotations

import concurrent.futures
import datetime as dt
import logging
import threading
import time
from collections.abc import Sequence
from dataclasses import dataclass

from infra_sentinel.clock import Clock
from infra_sentinel.config import Settings
from infra_sentinel.correlation import Relation, correlations, probable_cause
from infra_sentinel.db.connection import Database
from infra_sentinel.db.repositories.incidents import IncidentRepository
from infra_sentinel.db.repositories.notifications import ChannelRecord, NotificationRecord, NotificationRepository
from infra_sentinel.domain.incidents import SEVERITY_RANK
from infra_sentinel.domain.states import Severity
from infra_sentinel.incidents import IncidentChange
from infra_sentinel.notify import (
    PULL_KINDS,
    DeliveryError,
    Message,
    QuietHours,
    format_message,
    incident_payload,
    parse_quiet_hours,
    quiet_until,
    relevance,
    sender,
    told_from,
)
from infra_sentinel.notify import board as board_voice

log = logging.getLogger(__name__)

SEND_TIMEOUT_S = 10.0
SEND_GRACE_S = 5.0
RETRY_BACKOFF_S = (30, 120, 600, 1800)
MAX_ATTEMPTS = len(RETRY_BACKOFF_S) + 1
MAX_REMINDERS = 6


@dataclass(frozen=True)
class NotifyPolicy:
    cooldown: dt.timedelta = dt.timedelta(seconds=900)
    remind_every: dt.timedelta | None = dt.timedelta(seconds=3600)
    quiet_hours: QuietHours | None = None
    tz: dt.tzinfo | None = None  # None: the core host's local time


def notify_policy(settings: Settings) -> NotifyPolicy:
    return NotifyPolicy(
        cooldown=dt.timedelta(seconds=settings.notify_cooldown_s),
        remind_every=dt.timedelta(seconds=settings.notify_remind_every_s) if settings.notify_remind_every_s else None,
        quiet_hours=parse_quiet_hours(settings.notify_quiet_hours),
    )


def routes(channel: ChannelRecord, severity: Severity) -> bool:
    return SEVERITY_RANK[severity] >= SEVERITY_RANK[channel.min_severity]


@dataclass
class _InFlight:
    notification: NotificationRecord
    channel: ChannelRecord
    message: Message
    future: concurrent.futures.Future[None]
    started: list[float]
    claimed: bool = False  # its outcome is being recorded (by the sending thread, or by harvest as a timeout)


class Notifier:
    def __init__(self, db: Database, clock: Clock, policy: NotifyPolicy) -> None:
        self.db, self.clock, self.policy = db, clock, policy
        self.pool = concurrent.futures.ThreadPoolExecutor(2, thread_name_prefix="notify")
        self.inflight: dict[int, _InFlight] = {}
        self._lock = threading.Lock()

    def tick(self, changes: Sequence[IncidentChange]) -> None:
        self.harvest()
        self.enqueue(changes)
        self.enqueue_reminders()
        self.dispatch()

    def shutdown(self, wait_s: float = 3.0) -> None:
        """Stop sending. Sends already under way get a few seconds to finish and record their outcome; anything
        still PENDING is sent after the next start (at-least-once delivery)."""
        with self._lock:
            futures = [i.future for i in self.inflight.values()]
        if futures and wait_s > 0:
            concurrent.futures.wait(futures, timeout=wait_s)
        self.pool.shutdown(wait=False, cancel_futures=True)

    # --- 1. Routing ------------------------------------------------------------------------------------------------

    def enqueue(self, changes: Sequence[IncidentChange]) -> int:
        if not changes:
            return 0
        now = self.clock.now()
        count = 0
        with self.db.connect() as conn:
            repo = NotificationRepository(conn, self.clock)
            channels = repo.channels(enabled_only=True)
            for change in changes:
                incident = change.incident
                for channel in channels:
                    if not routes(channel, incident.severity):
                        continue
                    not_before, reason = now, None
                    if incident.severity is Severity.WARNING:
                        quiet_end = quiet_until(now, self.policy.quiet_hours, self.policy.tz)
                        if quiet_end is not None:
                            not_before, reason = quiet_end, "deferred: quiet hours"
                    if change.event == "reopened":
                        told = told_from(repo.sent_history(incident.id, channel.id))
                        if told.last_at is not None:
                            cooldown_end = dt.datetime.fromisoformat(told.last_at) + self.policy.cooldown
                            if cooldown_end > not_before:
                                not_before, reason = cooldown_end, "deferred: cooldown"
                    repo.enqueue(channel.id, incident.id, change.event, incident.severity.value, not_before, reason)
                    count += 1
        return count

    # --- 2. Reminders ----------------------------------------------------------------------------------------------

    def enqueue_reminders(self) -> int:
        if self.policy.remind_every is None:
            return 0
        now = self.clock.now()
        count = 0
        with self.db.connect() as conn:
            notes = NotificationRepository(conn, self.clock)
            channels = notes.channels(enabled_only=True)
            if not channels:
                return 0
            for incident in IncidentRepository(conn, self.clock).active():
                if incident.severity is not Severity.CRITICAL or incident.acknowledged_at is not None:
                    continue
                for channel in channels:
                    told = told_from(notes.sent_history(incident.id, channel.id))
                    if not told.open or told.last_at is None or told.reminders >= MAX_REMINDERS:
                        continue
                    if now - dt.datetime.fromisoformat(told.last_at) < self.policy.remind_every:
                        continue
                    if notes.has_pending(incident.id, channel.id, "reminder"):
                        continue
                    notes.enqueue(channel.id, incident.id, "reminder", incident.severity.value, now)
                    count += 1
        return count

    # --- 3. Dispatch -----------------------------------------------------------------------------------------------

    def dispatch(self) -> int:
        now = self.clock.now()
        submitted = 0
        with self.db.connect() as conn:
            notes = NotificationRepository(conn, self.clock)
            incidents = IncidentRepository(conn, self.clock)
            relations: dict[str, list[Relation]] | None = None  # correlated once, only when something is due
            for item in notes.due(now):
                with self._lock:
                    if item.id in self.inflight:
                        continue
                channel = notes.channel(item.channel_id)
                if channel is None or not channel.enabled:
                    notes.supersede(item.id, "channel disabled")
                    continue
                if item.incident_id is None:
                    notes.supersede(item.id, "not about an incident")
                    continue
                incident = incidents.get(item.incident_id)
                told = told_from(notes.sent_history(item.incident_id, channel.id))
                why_not = relevance(item.event, item.severity, incident, told)
                if why_not is not None or incident is None:
                    notes.supersede(item.id, why_not or "incident no longer exists")
                    continue
                if relations is None:
                    relations = correlations(conn, self.clock)
                cause = probable_cause(relations.get(incident.id, []))
                message = Message(format_message(item.event, incident, now, self.policy.tz, cause), item.event,
                                  incident.severity.value, incident_payload(incident))  # fmt: skip
                self._submit(item, channel, message)
                submitted += 1
            board_voice.sweep(notes, incidents, now)
        return submitted

    def _submit(self, item: NotificationRecord, channel: ChannelRecord, message: Message) -> None:
        started: list[float] = []
        send = sender(channel.kind)

        def work(params: dict[str, object] = channel.params, msg: Message = message, s: list[float] = started) -> None:
            s.append(time.monotonic())
            try:
                send(params, msg, SEND_TIMEOUT_S)
                error = None
            except DeliveryError as e:
                error = str(e)
            except Exception as e:  # a sender bug: a failed delivery, never a silent success
                log.exception("notification sender failed unexpectedly", extra={"channel": channel.name})
                error = f"sender error ({type(e).__name__})"
            # Record the outcome at once, in this thread: a message that went out is marked SENT within
            # milliseconds, so a restart right after sending does not send it again.
            self._finish(item.id, error)

        with self._lock:
            self.inflight[item.id] = _InFlight(item, channel, message, self.pool.submit(work), started)

    def _finish(self, notification_id: int, error: str | None) -> None:
        with self._lock:
            entry = self.inflight.get(notification_id)
            if entry is None or entry.claimed:
                return  # already given up on as timed out by harvest()
            entry.claimed = True
        try:
            with self.db.connect() as conn:
                notes = NotificationRepository(conn, self.clock)
                self._record(notes, entry.notification, entry.channel, entry.message.text, error, self.clock.now())
        finally:
            with self._lock:  # leave `inflight` only once the outcome is stored
                self.inflight.pop(notification_id, None)

    # --- 4. Delivery outcomes --------------------------------------------------------------------------------------

    def harvest(self) -> int:
        """Give up on sends that overran their timeout (their thread may still finish; its result is then ignored)."""
        hung: list[_InFlight] = []
        now_mono = time.monotonic()
        with self._lock:
            for key, item in list(self.inflight.items()):
                if (
                    not item.claimed
                    and not item.future.done()
                    and item.started
                    and now_mono - item.started[0] > SEND_TIMEOUT_S + SEND_GRACE_S
                ):
                    item.claimed = True
                    hung.append(item)
                    del self.inflight[key]
        if not hung:
            return 0
        now = self.clock.now()
        with self.db.connect() as conn:
            notes = NotificationRepository(conn, self.clock)
            for item in hung:
                self._record(notes, item.notification, item.channel, item.message.text, "timed out", now)
        return len(hung)

    def _record(self, notes: NotificationRepository, item: NotificationRecord, channel: ChannelRecord, text: str,
                error: str | None, now: dt.datetime) -> None:  # fmt: skip
        notes.channel_result(channel.id, error, now)
        if error is None:
            notes.mark_sent(item.id, text, now)
            log.info("notification sent", extra={"channel": channel.name, "event": item.event,
                                                  "incident": item.incident_id})  # fmt: skip
            return
        attempts = item.attempts + 1
        retry_at = now + dt.timedelta(seconds=RETRY_BACKOFF_S[attempts - 1]) if attempts < MAX_ATTEMPTS else None
        notes.mark_failed_attempt(item.id, text, error, now, retry_at)
        log.warning(
            "notification failed",
            extra={
                "channel": channel.name,
                "event": item.event,
                "incident": item.incident_id,
                "error": error,
                "attempt": attempts,
                "final": retry_at is None,
            },
        )

    # --- Test messages ---------------------------------------------------------------------------------------------

    def send_test(self, channel: ChannelRecord) -> str | None:
        """Send a test message synchronously and record it. Returns None on success, else the error. A pulled
        channel (the board) is tested with NotificationRepository.enqueue_test instead: the board collects it."""
        if channel.kind in PULL_KINDS:
            raise ValueError(f"a {channel.kind} channel collects its messages; queue a test instead")
        text = f"Sentinel test notification: channel {channel.name} works ({channel.kind})."
        try:
            sender(channel.kind)(channel.params, Message(text, "test", None, None), SEND_TIMEOUT_S)
            error = None
        except DeliveryError as e:
            error = str(e)
        now = self.clock.now()
        with self.db.connect() as conn:
            notes = NotificationRepository(conn, self.clock)
            notes.channel_result(channel.id, error, now)
            notes.record_test(channel.id, text, error, now)
        return error

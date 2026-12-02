-- 0009_board_voice: the board's spoken alerts (ADR-0021) are a notification channel of kind 'board'. The board
-- collects its announcements when it polls, plays them and confirms; its messages use the same outbox and history.
--
-- SQLite cannot change a CHECK constraint, so `notification_channels` is rebuilt with the same columns and data. As in
-- 0005, foreign keys stay enforced: the rows that reference channels (notifications) are set aside, the table is
-- replaced, and they are put back unchanged (same ids).
--
-- Applied by infra_sentinel.db.migrate inside one transaction. Never edit once applied; add a new numbered file.

CREATE TABLE notification_channels_rebuilt (
    id              TEXT PRIMARY KEY CHECK (length(id) = 11 AND id GLOB 'ch_[0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f]'),
    name            TEXT NOT NULL UNIQUE CHECK (length(name) BETWEEN 1 AND 64),
    kind            TEXT NOT NULL CHECK (kind IN ('webhook', 'telegram', 'board')),
    params          TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(params)),
    min_severity    TEXT NOT NULL CHECK (min_severity IN ('WARNING', 'CRITICAL')),
    enabled         INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1)),
    created_at      TEXT NOT NULL,
    created_by      TEXT NOT NULL,
    last_success_at TEXT,
    last_failure_at TEXT,
    last_error      TEXT
) STRICT;

INSERT INTO notification_channels_rebuilt SELECT * FROM notification_channels;

CREATE TEMP TABLE saved_channel_notifications AS SELECT * FROM notifications;
DELETE FROM notifications;

DROP TABLE notification_channels;
ALTER TABLE notification_channels_rebuilt RENAME TO notification_channels;

INSERT INTO notifications SELECT * FROM saved_channel_notifications;
DROP TABLE saved_channel_notifications;

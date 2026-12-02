"""Scoped bearer tokens and secret redaction (see docs/adr/0004-auth-and-lan-transport.md).

A token is `sntl_` + 43 URL-safe characters (256 random bits). Only its SHA-256 hash is stored; the token itself is
shown once when created. Plain SHA-256 (no salt or slow hash) is appropriate because tokens are high-entropy random
values, not human-chosen passwords.
"""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
from collections.abc import Mapping
from enum import StrEnum
from typing import Any

TOKEN_PREFIX = "sntl_"  # noqa: S105 (a public prefix, not a secret)
_TOKEN_RE = re.compile(r"sntl_[A-Za-z0-9_-]{43}")


class Scope(StrEnum):
    ADMIN = "admin"  # everything, including the CLI-equivalent admin API
    DEVICE = "device"  # the Mosaico console: read summaries (later: acknowledge incidents). Never configuration.
    AGENT = "agent"  # reserved for S1: one token per Node Agent
    READ = "read"  # reserved for a later, separately designed read-only consumer (e.g. another app)


ISSUABLE_SCOPES: tuple[Scope, ...] = (Scope.ADMIN, Scope.DEVICE)


def generate_token() -> str:
    return TOKEN_PREFIX + secrets.token_urlsafe(32)


def is_well_formed(token: str) -> bool:
    return _TOKEN_RE.fullmatch(token) is not None


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def hashes_match(a: str, b: str) -> bool:
    return hmac.compare_digest(a.encode("ascii"), b.encode("ascii"))


def scope_allows(granted: Scope, required: Scope) -> bool:
    """admin may call everything; every other scope only its own endpoints."""
    return granted is Scope.ADMIN or granted is required


# --- Redaction --------------------------------------------------------------------------------------------------
# Applied to every log field and every audit value (before JSON encoding), as a second line of defence: code should
# never log secrets in the first place.

_REDACTIONS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"sntl_[A-Za-z0-9_-]+"), "sntl_***"),
    (re.compile(r"(?i)\b(bearer)\s+[A-Za-z0-9._~+/=-]+"), r"\1 ***"),
    (
        re.compile(
            r"(?i)\b(password|passwd|passphrase|secret|api[_-]?key|access[_-]?token|auth[_-]?token|client[_-]?secret)"
            r"(\"?'?\s*[:=]\s*\"?'?)([^\s\"',;}]+)"
        ),
        r"\1\2***",
    ),
)


def redact(text: str) -> str:
    for pattern, replacement in _REDACTIONS:
        text = pattern.sub(replacement, text)
    return text


def redact_value(value: Any) -> Any:
    """Redact every string inside a JSON-like value, *before* it is encoded.

    Redacting already-encoded JSON can cut through escape sequences and produce invalid JSON, so encoders call this on
    the values first. Values of other types are rendered with str() and redacted, so nothing unredacted reaches the
    encoder's fallback.
    """
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        return redact(value)
    if isinstance(value, Mapping):
        return {str(k): redact_value(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [redact_value(v) for v in value]
    return redact(str(value))

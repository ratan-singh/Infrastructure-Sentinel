"""One-time pairing codes for boards (see docs/adr/0023-mosaico-idea-and-device-pairing.md).

A code is 8 characters of Crockford base32 (no I, L, O or U: 40 random bits), shown once as `XXXX-XXXX`. What a
person types is normalised before it is checked: upper case, spaces and dashes dropped, O read as 0, I and L as 1.
Only the SHA-256 of the normalised code is stored. 40 bits suffice because a code lives minutes, works once, and
guessing is rate limited (5 attempts per client per minute, and failures count towards the auth lockout).
"""

from __future__ import annotations

import hashlib
import ipaddress
import secrets
from collections.abc import Iterable

CODE_ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"  # Crockford base32
CODE_LENGTH = 8
_READ_AS = str.maketrans({"O": "0", "I": "1", "L": "1"})
_MAX_INPUT = 32  # longer input is not a code (and is not worth normalising)
ADDRESS_PLACEHOLDER = "<Sentinel address>"


def generate_code() -> str:
    """A new code, normalised (no dash)."""
    return "".join(secrets.choice(CODE_ALPHABET) for _ in range(CODE_LENGTH))


def format_code(code: str) -> str:
    """`ABCD2345` -> `ABCD-2345`, the only form a person is shown."""
    return f"{code[:4]}-{code[4:]}"


def normalize_code(text: str) -> str | None:
    """The code a person meant, or None if the input cannot be a code. Never raises."""
    if not isinstance(text, str) or len(text) > _MAX_INPUT or not text.isascii():
        return None
    cleaned = "".join(text.split()).replace("-", "").upper().translate(_READ_AS)
    if len(cleaned) != CODE_LENGTH or any(c not in CODE_ALPHABET for c in cleaned):
        return None
    return cleaned


def hash_code(code: str) -> str:
    """SHA-256 of a normalised code."""
    return hashlib.sha256(code.encode("ascii")).hexdigest()


def board_server_url(candidates: Iterable[str | None], port: int) -> str:
    """The `sentinel_server` value to suggest: the first candidate a board could reach (not empty, loopback or the
    unspecified address), else a placeholder the person replaces with this server's LAN address."""
    for candidate in candidates:
        if not candidate or candidate == "localhost":
            continue
        try:
            ip = ipaddress.ip_address(candidate)
        except ValueError:
            return f"http://{candidate}:{port}"  # a host name the client used
        if ip.is_loopback or ip.is_unspecified:
            continue
        return f"http://[{ip}]:{port}" if ip.version == 6 else f"http://{ip}:{port}"
    return f"http://{ADDRESS_PLACEHOLDER}:{port}"

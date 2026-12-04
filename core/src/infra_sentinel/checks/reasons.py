"""Why a connection failed, in plain words.

Check results are read on the dashboard, shown on the board and spoken by it, so they
must not carry Python's exception text ("[Errno 61] Connection refused",
"<urlopen error ...>"). `plain_reason` turns the usual network failures into a few
lower-case words that fit after "no response: " or "connection failed: ".
"""

from __future__ import annotations

import http.client
import socket
import ssl


def plain_reason(exc: BaseException) -> str:
    """A short, lower-case reason for a failed connection or request."""
    reason: object = getattr(exc, "reason", exc)  # urllib's URLError wraps the cause in .reason
    if isinstance(reason, str):
        return reason.strip()[:80] or "error"
    if isinstance(reason, TimeoutError):  # also socket.timeout
        return "timed out"
    if isinstance(reason, socket.gaierror):
        return "name does not resolve"
    if isinstance(reason, ssl.SSLCertVerificationError):
        return "certificate not trusted"
    if isinstance(reason, ssl.SSLError):
        return "TLS handshake failed"
    if isinstance(reason, http.client.RemoteDisconnected):
        return "connection closed without a reply"
    if isinstance(reason, http.client.HTTPException):
        return "not an HTTP reply"
    if isinstance(reason, OSError) and reason.strerror:
        text = reason.strerror.strip()[:80]
        return text[:1].lower() + text[1:]
    if isinstance(reason, ValueError):
        return "invalid address"
    return type(reason).__name__

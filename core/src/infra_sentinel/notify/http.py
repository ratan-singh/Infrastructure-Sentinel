"""HTTP POST for notification channels and the optional AI provider (S7): the only module outside the check runners
that opens connections.

Redirects are never followed. Unlike checks, remote notification services are usually on the internet, so the
system's proxy settings are honoured, except for loopback and private addresses, which are always contacted directly.
Errors never contain the URL (it may hold a token, as Telegram's does) or the response body beyond a short,
sanitised description.
"""

from __future__ import annotations

import http.client
import json
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Mapping
from typing import Any

from infra_sentinel.notify import DeliveryError, is_private_host

USER_AGENT = "infra-sentinel-notify/1"
MAX_RESPONSE = 16 * 1024


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


_DIRECT = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect)
_PROXIED = urllib.request.build_opener(_NoRedirect)


def post_json(
    url: str, payload: Mapping[str, Any], headers: Mapping[str, str], timeout_s: float, max_response: int = MAX_RESPONSE
) -> tuple[int, bytes]:
    """POST `payload` as JSON. Returns (status, body) for a 2xx answer; raises DeliveryError otherwise."""
    parts = urllib.parse.urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise DeliveryError("invalid URL")
    opener = _DIRECT if is_private_host(parts.hostname) else _PROXIED
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(  # noqa: S310 (scheme checked above)
        url,
        data=body,
        method="POST",
        headers={"User-Agent": USER_AGENT, "Content-Type": "application/json", **headers},
    )
    try:
        with opener.open(request, timeout=timeout_s) as response:
            return int(response.status), response.read(max_response)
    except urllib.error.HTTPError as e:
        raise DeliveryError(f"HTTP {e.code}{_describe(e.read(MAX_RESPONSE))}") from None
    except urllib.error.URLError as e:
        raise DeliveryError(f"no response ({_reason(e.reason)})") from None
    except TimeoutError:
        raise DeliveryError("timed out") from None
    except (OSError, ValueError, http.client.HTTPException) as e:
        raise DeliveryError(f"no usable response ({type(e).__name__})") from None


def _reason(reason: Any) -> str:
    if isinstance(reason, OSError):
        return reason.strerror or type(reason).__name__
    return type(reason).__name__ if not isinstance(reason, str) else reason[:80]


def _describe(body: bytes) -> str:
    """A short description from a JSON error body (Telegram: `description`), never raw content."""
    try:
        data = json.loads(body)
    except ValueError:
        return ""
    if isinstance(data, dict) and isinstance(data.get("description"), str):
        text = data["description"].encode("ascii", "replace").decode("ascii")
        return f": {text[:120]}"
    return ""

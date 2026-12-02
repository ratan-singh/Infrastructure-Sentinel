"""Secrets that the dashboard hands to Sentinel (a notification channel's bot token, a Jenkins API token).

Each is written once to `<data dir>/secrets/<key>.secret` (directory 700, file 600) and referenced by path from the
check's or channel's parameters, exactly like a credential file an administrator created by hand. Secrets are never
stored in the database, returned by the API, logged or audited. Removing the check or channel removes its file.
"""

from __future__ import annotations

import os
import pathlib
import re
import secrets as stdlib_secrets
import stat

KEY_RE = re.compile(r"[a-z]{2,10}-[0-9a-f]{12}")


def secrets_dir(data_dir: pathlib.Path) -> pathlib.Path:
    return data_dir / "secrets"


def store_secret(data_dir: pathlib.Path, kind: str, value: str) -> pathlib.Path:
    """Write a new secret file and return its path. `kind` names its use (channel, check)."""
    if not re.fullmatch(r"[a-z]{2,10}", kind):
        raise ValueError("invalid secret kind")
    if not value or "\n" in value.strip() or len(value) > 4096:
        raise ValueError("the secret must be a single line of at most 4096 characters")
    folder = secrets_dir(data_dir)
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(folder, 0o700)
    path = folder / f"{kind}-{stdlib_secrets.token_hex(6)}.secret"
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(value.strip() + "\n")
    return path


def delete_secret(data_dir: pathlib.Path, path: str | None) -> bool:
    """Delete a secret file Sentinel stored itself (never a credential file elsewhere). Returns whether it did."""
    if not path:
        return False
    candidate = pathlib.Path(path)
    folder = secrets_dir(data_dir).resolve()
    if candidate.parent.resolve() != folder or not KEY_RE.fullmatch(candidate.name.removesuffix(".secret")):
        return False
    candidate.unlink(missing_ok=True)
    return True


def credential_file_problem(path: pathlib.Path, need_colon: bool = True) -> str | None:
    """A credential file must exist, be private and well formed (Jenkins `user:api-token`, a Telegram bot token
    `digits:secret`; a webhook bearer token is free-form). Returns the problem, never the content."""
    try:
        mode = stat.S_IMODE(path.stat().st_mode)
        content = path.read_text(encoding="utf-8").strip()
    except OSError as e:
        return f"cannot read credential file {path}: {e.strerror or type(e).__name__}"
    if mode & 0o077:
        return f"{path} is accessible to other users; run: chmod 600 {path}"
    if not content:
        return f"{path} is empty"
    if need_colon and ":" not in content:
        return f"{path} must contain user:api-token (Jenkins) or digits:secret (Telegram bot token)"
    return None

#!/bin/bash
# Install or update the Sentinel core on a Linux server as a systemd user service (deploy/linux/README.md). Run it as
# the account that owns the service, never as root; push_release.sh (on your development machine) copies a release
# here and runs it:
#   ~/infra-sentinel/releases/<release>/deploy/linux/install_core.sh --release ~/infra-sentinel/releases/<release>
# Needs ~/.config/infra-sentinel/sentinel.env (README.md). Installs uv (pinned) for this user if missing, builds the
# release's environment (uv downloads Python 3.12 for this user), checks the settings, stops the service, migrates
# the database (with a backup), switches ~/infra-sentinel/current to the release and starts the service, then waits
# until it answers with the release's version; if it does not, it switches back to the previous release.
set -euo pipefail

UV_VERSION=0.12.11
BASE=$HOME/infra-sentinel
CONFIG=$HOME/.config/infra-sentinel
ENV_FILE=$CONFIG/sentinel.env
UNIT=infra-sentinel.service
UNIT_DIR=$HOME/.config/systemd/user
KEEP=3  # releases kept on disk (the current one included)

RELEASE=""
while [ $# -gt 0 ]; do
  case "$1" in
    --release) RELEASE=$(cd "$2" && pwd -P); shift 2 ;;
    *) echo "unknown option: $1" >&2; exit 2 ;;
  esac
done
[ "$(id -u)" -ne 0 ] || { echo "run as the service's own user, not root" >&2; exit 2; }
[ -n "$RELEASE" ] && [ -f "$RELEASE/core/pyproject.toml" ] || { echo "--release <release directory> is required" >&2; exit 2; }
case "$RELEASE" in "$BASE"/releases/*) ;; *) echo "releases live under $BASE/releases" >&2; exit 2 ;; esac
[ -f "$ENV_FILE" ] || { echo "missing $ENV_FILE: write it first (deploy/linux/README.md)" >&2; exit 2; }
chmod 700 "$CONFIG"
chmod 600 "$ENV_FILE"

# uv, pinned, for this user only (shell profiles are not touched).
UV=$HOME/.local/bin/uv
if ! "$UV" --version 2>/dev/null | grep -q "^uv $UV_VERSION"; then
  curl -LsSf "https://astral.sh/uv/$UV_VERSION/install.sh" | env UV_NO_MODIFY_PATH=1 INSTALLER_NO_MODIFY_PATH=1 sh
fi

echo "== environment for $(basename "$RELEASE")"
(cd "$RELEASE/core" && "$UV" sync --locked --no-dev --python 3.12 --quiet)
BIN=$RELEASE/core/.venv/bin/sentinel
VERSION=$("$BIN" --version | awk '{print $2}')
"$BIN" --env-file "$ENV_FILE" check-config >/dev/null

echo "== switching to $VERSION"
PREVIOUS=$(readlink "$BASE/current" 2>/dev/null || true)
systemctl --user stop "$UNIT" 2>/dev/null || true
"$BIN" --env-file "$ENV_FILE" db migrate
ln -sfn "$RELEASE" "$BASE/current"
mkdir -p "$UNIT_DIR" "$BASE/bin"
install -m 0644 "$RELEASE/deploy/linux/$UNIT" "$UNIT_DIR/$UNIT"
# A wrapper for the CLI with this host's settings: ~/infra-sentinel/bin/sentinel <command> ...
printf '#!/bin/sh\nexec "%s/current/core/.venv/bin/sentinel" --env-file "%s" "$@"\n' "$BASE" "$ENV_FILE" > "$BASE/bin/sentinel"
chmod 700 "$BASE/bin/sentinel"
systemctl --user daemon-reload
systemctl --user enable "$UNIT" >/dev/null 2>&1
systemctl --user start "$UNIT"

PORT=$(sed -n 's/^SENTINEL_PORT=//p' "$ENV_FILE" | tail -1)
ADDRESS=$(sed -n 's/^SENTINEL_HOST=//p' "$ENV_FILE" | tail -1)
ADDRESS=${ADDRESS:-127.0.0.1}
case "$ADDRESS" in 0.0.0.0|::) ADDRESS=127.0.0.1 ;; *:*) ADDRESS="[$ADDRESS]" ;; esac
answered=0
for _ in $(seq 60); do
  if curl -fsS -m 2 "http://$ADDRESS:${PORT:-8710}/api/v1/health" 2>/dev/null | grep -q "\"version\":\"$VERSION\""; then
    answered=1
    break
  fi
  sleep 1
done
if [ "$answered" -ne 1 ]; then
  echo "Sentinel $VERSION did not answer within 60 s:" >&2
  journalctl --user -u "$UNIT" -n 30 --no-pager >&2 || true
  if [ -n "$PREVIOUS" ] && [ "$PREVIOUS" != "$RELEASE" ]; then
    echo "switching back to $(basename "$PREVIOUS") (a schema migration, if any, stays applied; its backup is in the data folder)" >&2
    ln -sfn "$PREVIOUS" "$BASE/current"
    systemctl --user restart "$UNIT"
  fi
  exit 1
fi
echo "Sentinel $VERSION is running ($(basename "$RELEASE"))"

# Old releases go (never the current or previous one).
ls -1dt "$BASE"/releases/*/ 2>/dev/null | sed 's:/$::' | tail -n +$((KEEP + 1)) | while read -r old; do
  [ "$old" = "$RELEASE" ] || [ "$old" = "$PREVIOUS" ] || rm -rf -- "$old"
done

if [ "$(loginctl show-user "$USER" -p Linger --value 2>/dev/null)" != yes ]; then
  loginctl enable-linger "$USER" 2>/dev/null \
    || echo "NOTE: to start Sentinel at boot without a login, an administrator must run once: sudo loginctl enable-linger $USER"
fi

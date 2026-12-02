#!/bin/bash
# Ship the committed Sentinel core to a Linux server and install it there as a systemd user service
# (deploy/linux/README.md):
#   deploy/linux/push_release.sh user@host
# A release is a commit: uncommitted changes in this repository are refused. The tarball holds core/ and
# deploy/linux/; it is copied over SSH with the key in $SENTINEL_SSH_KEY (default ~/.ssh/sentinel_ed25519) and
# installed by install_core.sh as that user. Pushing the same commit again only re-runs the installer.
set -euo pipefail

TARGET=${1:?usage: deploy/linux/push_release.sh user@host}
KEY=${SENTINEL_SSH_KEY:-$HOME/.ssh/sentinel_ed25519}
OPTS=(-i "$KEY" -o IdentitiesOnly=yes -o BatchMode=yes -o ConnectTimeout=10)
REPO=$(cd "$(dirname "$0")/../.." && pwd)
cd "$REPO"
if ! git diff --quiet HEAD -- . || [ -n "$(git ls-files --others --exclude-standard -- .)" ]; then
  echo "commit your changes first: a release is a commit" >&2
  exit 1
fi
VERSION=$(sed -n 's/^version = "\(.*\)"/\1/p' core/pyproject.toml)
NAME=$VERSION-$(git rev-parse --short HEAD)
TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT
git archive --format=tar.gz --prefix="$NAME/" -o "$TMP/$NAME.tar.gz" HEAD core deploy/linux

ssh "${OPTS[@]}" "$TARGET" "mkdir -p ~/infra-sentinel/releases"
if ssh "${OPTS[@]}" "$TARGET" "test -d ~/infra-sentinel/releases/$NAME"; then
  echo "release $NAME is already on $TARGET: re-running its installer"
else
  scp "${OPTS[@]}" -q "$TMP/$NAME.tar.gz" "$TARGET:infra-sentinel/releases/"
  ssh "${OPTS[@]}" "$TARGET" "cd ~/infra-sentinel/releases && tar -xzf $NAME.tar.gz && rm $NAME.tar.gz"
fi
ssh "${OPTS[@]}" "$TARGET" "~/infra-sentinel/releases/$NAME/deploy/linux/install_core.sh --release ~/infra-sentinel/releases/$NAME"

#!/usr/bin/env bash
# Copy THIS checkout to a server over SSH and run the installer there.
#
#   scripts/deploy-to-server.sh ubuntu@203.0.113.10
#   scripts/deploy-to-server.sh ubuntu@203.0.113.10 --domain buzzowl.example.com
#   scripts/deploy-to-server.sh ubuntu@203.0.113.10 --no-browser
#
# For trying a checkout on a server before it is released; once the code is on
# GitHub, `git clone` + `./install.sh` on the server does the same.
#
# What is NOT copied (scripts/deploy-exclude.txt): your .env, config.local.yaml
# and data/ - the server generates its own secrets and starts empty - and the
# Git history. Everything after the server address is passed to install.sh.
#
# The server needs Docker and rsync (docs/oracle-cloud.md has the commands).

set -euo pipefail

[ "$#" -ge 1 ] || { sed -n '2,15p' "$0" | sed 's/^# \{0,1\}//'; exit 1; }
SERVER="$1"; shift
case "$SERVER" in
  -*|"") echo "The first argument is the server, e.g. ubuntu@203.0.113.10" >&2; exit 1 ;;
esac
REMOTE_DIR="${BUZZOWL_REMOTE_DIR:-buzzowl}"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

command -v rsync >/dev/null 2>&1 || { echo "rsync is needed on this computer." >&2; exit 1; }

# Arguments for install.sh, quoted for the remote shell.
REMOTE_ARGS=""
for arg in "$@"; do
  REMOTE_ARGS="$REMOTE_ARGS $(printf '%q' "$arg")"
done

echo "==> Copying this checkout to $SERVER:$REMOTE_DIR (without .env, data/ and the Git history)"
rsync -az --delete --exclude-from="$HERE/scripts/deploy-exclude.txt" \
      --filter='protect /.env' --filter='protect /data/' --filter='protect /config.local.yaml' \
      "$HERE/" "$SERVER:$REMOTE_DIR/"

echo "==> Running the installer on $SERVER"
# -t: the installer's progress and the setup link are shown as they come.
ssh -t "$SERVER" "cd $(printf '%q' "$REMOTE_DIR") && ./install.sh --no-open$REMOTE_ARGS"

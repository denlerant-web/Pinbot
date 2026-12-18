#!/usr/bin/env bash
# Runs from cron (every minute): if main on GitHub has new commits, update and rebuild.
set -euo pipefail
cd "$(dirname "$0")"
exec 9>/tmp/pinbot-autoupdate.lock; flock -n 9 || exit 0  # skip if a rebuild is still running
git fetch -q origin main
if [ "$(git rev-parse HEAD)" != "$(git rev-parse origin/main)" ]; then
  git reset -q --hard origin/main
  docker compose up -d --build >/dev/null 2>&1
  echo "$(date -Is) updated to $(git rev-parse --short HEAD)" >> data/autoupdate.log
fi

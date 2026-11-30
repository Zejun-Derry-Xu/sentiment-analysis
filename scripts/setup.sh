#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
if [ ! -f .env ]; then
  umask 077
  python3 - <<'PY'
from pathlib import Path
import secrets
example=Path('.env.example').read_text()
Path('.env').write_text(
    example.replace('replace-with-a-local-random-value', secrets.token_hex(24))
    .replace('LOAD_DEMO_CODE=\n', 'LOAD_DEMO_CODE=' + secrets.token_urlsafe(24) + '\n')
)
PY
fi
# With compose.autoscale.yaml, spare replicas are paused and `up` cannot start a
# paused container. Stop the autoscaler so it does not re-pause them, resume them,
# then `up` restarts the autoscaler. Both commands are no-ops without the overlay.
docker compose stop autoscaler >/dev/null 2>&1 || true
docker compose unpause >/dev/null 2>&1 || true
docker compose up -d --build
echo 'Campus Notes: http://localhost:5180 (unless APP_PORT was changed). First model download may take a few minutes.'

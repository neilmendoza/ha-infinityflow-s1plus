#!/bin/sh
# Run AppDaemon on the laptop against the real MQTT broker (Phase 2).
# Copies the app into dev/appdaemon/run/ (gitignored), the same way it is deployed to HA.
set -e
REPO="$(cd "$(dirname "$0")/.." && pwd)"
RUN="$REPO/dev/appdaemon/run"
rm -rf "$RUN"
mkdir -p "$RUN/apps"
cp "$REPO/dev/appdaemon/appdaemon.yaml" "$RUN/"
cp -R "$REPO/apps/infinityflow_s1plus" "$RUN/apps/"
rm -rf "$RUN/apps/infinityflow_s1plus/__pycache__"
cp "$REPO/dev/appdaemon/apps.yaml" "$RUN/apps/"
# Load dev/.env without shell interpretation (passwords may contain $, quotes, etc.).
eval "$(python - "$REPO/dev/.env" <<'PY'
import shlex, sys
for line in open(sys.argv[1], encoding="utf-8"):
    line = line.strip()
    if line and not line.startswith("#") and "=" in line:
        key, value = line.split("=", 1)
        print("export {}={}".format(key.strip(), shlex.quote(value.strip())))
PY
)"
export AD_APP_DIR="$RUN/apps"
exec appdaemon -c "$RUN" "$@"

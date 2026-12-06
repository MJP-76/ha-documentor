#!/usr/bin/env bash
set -euo pipefail
# opencode-hook-timeout: 60

# Starts the HA Documentor site rebuilder if it is not already running.
# Home Assistant Core cannot run MkDocs; this container can. The watcher is
# detached and not supervised, so it is restarted here on every add-on start.
if pgrep -f '/data/ha_documentor/[w]atch.py' >/dev/null 2>&1; then
    exit 0
fi

if [ ! -x /data/venvs/mkdocs/bin/python ]; then
    echo "ha-documentor: MkDocs venv missing at /data/venvs/mkdocs" >&2
    exit 0
fi

mkdir -p /data/ha_documentor
setsid /data/venvs/mkdocs/bin/python /data/ha_documentor/watch.py \
    >>/data/ha_documentor/watch.log 2>&1 </dev/null &

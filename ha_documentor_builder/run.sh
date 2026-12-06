#!/bin/sh
set -eu

export HA_CONFIG_DIR=/homeassistant
export MKDOCS_BIN=mkdocs
export BUILD_SCRIPT=/build.py
export BUILD_PYTHON=python3

INTERVAL=$(python3 -c "import json;print(json.load(open('/data/options.json')).get('interval',5))")
export WATCH_INTERVAL="$INTERVAL"

echo "ha-documentor-builder: watching /homeassistant/house every ${INTERVAL}s"
exec python3 /watch.py

#!/usr/bin/env python3
"""Rebuild the HA Documentor site when the Markdown changes.

Started detached by a startup hook. It is not supervised: if it dies the site
goes stale until the add-on restarts. Polls mtimes rather than watching inodes,
which survives editors replacing files.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(os.environ.get("HA_CONFIG_DIR", "/homeassistant"))
POINTER = ROOT / "ha_documentor_build.json"
BUILD = Path(os.environ.get("BUILD_SCRIPT", "/data/ha_documentor/build.py"))
PYTHON = os.environ.get(
    "BUILD_PYTHON", "/data/venvs/mkdocs/bin/python"
)
INTERVAL = int(os.environ.get("WATCH_INTERVAL", "5"))
SUFFIXES = {".md", ".yml", ".yaml", ".json"}


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def pointer() -> dict[str, str]:
    try:
        data = json.loads(POINTER.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def snapshot(docs: Path, config: Path) -> str:
    digest = hashlib.sha256()
    if docs.is_dir():
        for path in sorted(docs.rglob("*")):
            if not path.is_file() or path.suffix.lower() not in SUFFIXES:
                continue
            if path.name.startswith("."):
                continue
            try:
                stat = path.stat()
            except OSError:
                continue
            digest.update(
                f"{path.relative_to(docs)}:{stat.st_mtime_ns}:{stat.st_size}".encode()
            )
    try:
        stat = config.stat()
        digest.update(f"config:{stat.st_mtime_ns}:{stat.st_size}".encode())
    except OSError:
        digest.update(b"config:missing")
    return digest.hexdigest()


def build() -> None:
    result = subprocess.run(
        [PYTHON, str(BUILD)], capture_output=True, text=True, check=False
    )
    output = ((result.stdout or "") + (result.stderr or "")).strip()
    print(output or f"{now()} build exited {result.returncode}", flush=True)


def main() -> int:
    print(f"{now()} watcher started", flush=True)
    last = ""
    while True:
        data = pointer()
        docs = ROOT / data.get("docs", "house")
        config = ROOT / data.get("config", "house_mkdocs.yml")
        current = snapshot(docs, config)
        if current and current != last:
            print(f"{now()} change detected, rebuilding", flush=True)
            build()
            last = snapshot(docs, config)
        time.sleep(INTERVAL)


if __name__ == "__main__":
    sys.exit(main())

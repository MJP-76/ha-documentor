#!/usr/bin/env python3
"""Build the HA Documentor MkDocs site.

Runs outside Home Assistant Core, in a container that has MkDocs and Material
installed. The integration writes `ha_documentor_build.json` at the config root
so this works whatever folder the docs were configured to use.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(os.environ.get("HA_CONFIG_DIR", "/homeassistant"))
POINTER = ROOT / "ha_documentor_build.json"
MKDOCS = os.environ.get("MKDOCS_BIN", "/data/venvs/mkdocs/bin/mkdocs")


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def load_pointer() -> dict[str, str]:
    try:
        data = json.loads(POINTER.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def write_stamp(site: Path, ok: bool, returncode: int, detail: str) -> None:
    try:
        site.mkdir(parents=True, exist_ok=True)
        (site / ".build").write_text(
            json.dumps(
                {
                    "built_at": now(),
                    "ok": ok,
                    "returncode": returncode,
                    "detail": detail[-2000:],
                },
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
    except OSError as err:
        print(f"{now()} cannot write build stamp: {err}", flush=True)


def main() -> int:
    pointer = load_pointer()
    config = ROOT / pointer.get("config", "house_mkdocs.yml")
    site = ROOT / pointer.get("site", "house_site")

    if not config.is_file():
        print(f"{now()} no {config}; nothing to build", flush=True)
        write_stamp(site, False, 2, "mkdocs config missing")
        return 2

    result = subprocess.run(
        [MKDOCS, "build", "-f", str(config)],
        capture_output=True,
        text=True,
        check=False,
    )
    detail = (result.stdout or "") + (result.stderr or "")
    ok = result.returncode == 0
    write_stamp(site, ok, result.returncode, "" if ok else detail)

    if ok:
        print(f"{now()} built {site}", flush=True)
    else:
        print(f"{now()} build failed ({result.returncode})", flush=True)
        print(detail, flush=True)
    return result.returncode


if __name__ == "__main__":
    sys.exit(main())

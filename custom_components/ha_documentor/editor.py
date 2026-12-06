"""Read and write the authored knowledge on one documentation page.

Only the front matter and the Notes region are touched. Structural keys are
preserved from the page, so a save can never detach a page from its registry
entry.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from .const import REGION_NOTES
from .generator import parse_front_matter
from .knowledge import EDITABLE, clean_fields, render_page, split_front_matter
from .runtime import DocumentorRuntime


def resolve_page(runtime: DocumentorRuntime, rel_path: str) -> Path:
    """Resolve a panel path, refusing anything outside the docs folder."""
    if not isinstance(rel_path, str) or not rel_path.endswith(".md"):
        raise ValueError("only Markdown pages can be edited")
    if rel_path.startswith("/") or ".." in Path(rel_path).parts:
        raise ValueError("invalid page path")
    root = runtime.output_dir.resolve()
    path = (root / rel_path).resolve()
    if not path.is_relative_to(root):
        raise ValueError("invalid page path")
    if not path.is_file():
        raise FileNotFoundError(rel_path)
    return path


def read_page(runtime: DocumentorRuntime, rel_path: str) -> dict[str, Any]:
    """Return the authored fields and notes for one page (runs in executor)."""
    path = resolve_page(runtime, rel_path)
    text = path.read_text(encoding="utf-8")
    raw, body = split_front_matter(text)
    if raw is None:
        raise ValueError("this page has no authored front matter")
    data = parse_front_matter(raw)

    notes = ""
    begin = f"<!-- ha_documentor:begin {REGION_NOTES} -->"
    end = f"<!-- ha_documentor:end {REGION_NOTES} -->"
    if body.count(begin) == 1 and body.count(end) == 1:
        start = body.index(begin) + len(begin)
        stop = body.index(end)
        notes = body[start:stop].strip("\n")

    return {
        "path": rel_path,
        "kind": data.get("kind") or rel_path.split("/", 1)[0],
        "fields": {key: data.get(key) for key in EDITABLE if key in data},
        "notes": notes,
    }


def write_page(
    runtime: DocumentorRuntime, rel_path: str, payload: dict[str, Any]
) -> dict[str, Any]:
    """Merge submitted fields into one page and rewrite it atomically."""
    path = resolve_page(runtime, rel_path)
    text = path.read_text(encoding="utf-8")
    raw, _ = split_front_matter(text)
    if raw is None:
        raise ValueError("this page has no authored front matter")

    existing = parse_front_matter(raw)
    merged = clean_fields(existing, payload)
    updated = render_page(text, merged, str(payload.get("notes") or ""))

    temp = path.with_name(path.name + ".tmp")
    temp.write_text(updated, encoding="utf-8")
    os.replace(temp, path)
    return {"path": rel_path, "saved": True}

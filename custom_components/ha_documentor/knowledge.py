"""Pure front-matter merging and rendering for the knowledge editor.

No Home Assistant imports, so the rules can be tested in isolation.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import yaml

from .const import REGION_GENERATED, REGION_NOTES

_FRONT_MATTER = re.compile(r"\A---\n(.*?)\n---\n", re.S)
_ENTITY_ID = re.compile(r"^[a-z_]+\.[a-z0-9_]+$")

EDITABLE = (
    "summary",
    "kind",
    "specs",
    "manuals",
    "docs",
    "related",
    "controls",
    "components",
)
_MAX_TEXT = 8000


def split_front_matter(text: str) -> tuple[str | None, str]:
    """Return (front matter, body); front matter is None when absent."""
    match = _FRONT_MATTER.match(text)
    if not match:
        return None, text
    return match.group(1), text[match.end() :]


def clean_fields(
    existing: dict[str, Any], payload: dict[str, Any]
) -> dict[str, Any]:
    """Merge editable fields into the page's existing front matter.

    Structural keys are never taken from the payload, so a save cannot detach a
    page from its device, integration, automation or script.
    """
    merged = dict(existing)

    if "summary" in payload:
        merged["summary"] = str(payload.get("summary") or "")[:_MAX_TEXT].strip()
    if "kind" in payload and str(payload.get("kind") or "").strip():
        merged["kind"] = str(payload["kind"])[:40].strip()

    if "specs" in payload:
        merged["specs"] = _clean_specs(payload.get("specs"))
    if "manuals" in payload:
        merged["manuals"] = _clean_manuals(payload.get("manuals"))
    if "docs" in payload:
        merged["docs"] = _clean_docs(payload.get("docs"))
    if "related" in payload:
        merged["related"] = _clean_related(payload.get("related"))
    if "controls" in payload:
        merged["controls"] = _clean_controls(payload.get("controls"))
    if "components" in payload:
        merged["components"] = _clean_components(payload.get("components"))

    return merged


def render_page(text: str, data: dict[str, Any], notes: str) -> str:
    """Rewrite one page's front matter and Notes region, keeping the rest."""
    raw, body = split_front_matter(text)
    if raw is None:
        raise ValueError("this page has no authored front matter")

    front = (
        "---\n"
        + yaml.safe_dump(data, sort_keys=False, allow_unicode=True)
        + "---\n"
    )
    updated = front + body

    begin = f"<!-- ha_documentor:begin {REGION_NOTES} -->"
    end = f"<!-- ha_documentor:end {REGION_NOTES} -->"
    cleaned = notes.strip("\n")
    if updated.count(begin) == 1 and updated.count(end) == 1:
        start = updated.index(begin) + len(begin)
        stop = updated.index(end)
        updated = updated[:start] + "\n" + cleaned + "\n" + updated[stop:]
    elif cleaned:
        raise ValueError("this page has no unique Notes markers")

    if not re.search(
        r"<!-- ha_documentor:begin " + re.escape(REGION_GENERATED) + r" -->",
        updated,
    ):
        raise ValueError("this page is not a generated page")

    return updated


def _clean_components(value: Any) -> list[dict[str, Any]]:
    """Hardware attached to a device that Home Assistant does not know about."""
    if not isinstance(value, list):
        raise ValueError("components must be a list")
    components: list[dict[str, Any]] = []
    for item in value[:20]:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        if not name:
            continue
        component: dict[str, Any] = {"name": name[:200]}
        kind = str(item.get("type") or "").strip()
        if kind:
            component["type"] = kind[:80]
        summary = str(item.get("summary") or "").strip()
        if summary:
            component["summary"] = summary[:_MAX_TEXT]
        if item.get("specs"):
            component["specs"] = _clean_specs(item["specs"])
        if item.get("manuals"):
            component["manuals"] = _clean_manuals(item["manuals"])
        if item.get("docs"):
            component["docs"] = _clean_docs(item["docs"])
        components.append(component)
    return components


def _clean_specs(value: Any) -> dict[str, str]:
    if not isinstance(value, dict):
        raise ValueError("specs must be a mapping")
    cleaned: dict[str, str] = {}
    for key, item in list(value.items())[:100]:
        label = str(key)[:120].strip()
        if not label:
            continue
        cleaned[label] = str(item)[:400].strip()
    return cleaned


def _clean_manuals(value: Any) -> list[dict[str, str]]:
    if not isinstance(value, list):
        raise ValueError("manuals must be a list")
    manuals: list[dict[str, str]] = []
    for item in value[:50]:
        if not isinstance(item, dict):
            continue
        file = str(item.get("file") or "").strip()
        if not file.startswith("/media/"):
            raise ValueError("manual files must be under /media/")
        manuals.append(
            {
                "title": str(item.get("title") or Path(file).name)[:200],
                "file": file[:400],
            }
        )
    return manuals


def _clean_docs(value: Any) -> list[dict[str, str]]:
    if not isinstance(value, list):
        raise ValueError("docs must be a list")
    docs: list[dict[str, str]] = []
    for item in value[:50]:
        if not isinstance(item, dict):
            continue
        url = str(item.get("url") or "").strip()
        if not url.startswith(("http://", "https://")):
            raise ValueError("reference links must be http or https")
        docs.append(
            {"title": str(item.get("title") or url)[:200], "url": url[:1000]}
        )
    return docs


def _clean_related(value: Any) -> list[dict[str, str]]:
    if not isinstance(value, list):
        raise ValueError("related devices must be a list")
    related: list[dict[str, str]] = []
    for item in value[:50]:
        if not isinstance(item, dict):
            continue
        device_id = str(item.get("device_id") or "").strip()
        if not device_id:
            continue
        related.append(
            {
                "device_id": device_id[:64],
                "note": str(item.get("note") or "")[:300],
            }
        )
    return related


def _clean_controls(value: Any) -> list[str]:
    if not isinstance(value, list):
        raise ValueError("controls must be a list")
    controls: list[str] = []
    for item in value[:100]:
        entity_id = str(item).strip()
        if not entity_id:
            continue
        if not _ENTITY_ID.match(entity_id):
            raise ValueError(f"not an entity ID: {entity_id}")
        controls.append(entity_id)
    return controls

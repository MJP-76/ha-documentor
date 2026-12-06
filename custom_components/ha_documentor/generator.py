"""Build the HA Documentor Markdown from Home Assistant's live registries.

Design rules this module keeps:

* The registries are the source of truth for structure: devices, entities,
  areas, config entries and integrations.
* Authored knowledge lives in a YAML front-matter block at the top of each
  device and area page. The generator reads it and never rewrites it. It carries
  the summary, specification, manual paths, reference links and related devices.
* Only the ``generated`` region is replaced. ``notes`` is hand-owned.
* No live state is written. Entity class and unit come from the entity registry,
  not from state. Readings live only in ``index.json``.
* No secret, token or credential is written.
* Network identifiers are included only when the option enables it, and device
  names are never rewritten.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import tarfile
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import yaml
from homeassistant.core import HomeAssistant
from homeassistant.helpers import (
    area_registry as ar,
    device_registry as dr,
    entity_registry as er,
)
from homeassistant.loader import async_get_integration
from homeassistant.util import dt as dt_util

from .const import (
    DOMAIN,
    REGION_GENERATED,
    REGION_NOTES,
)

_LOGGER = logging.getLogger(__name__)

_INDEX_FILE = "index.json"
_MKDOCS_SUFFIX = "_mkdocs.yml"
_LEGACY_INDEX = "README.md"
_LEGACY_MKDOCS = "mkdocs.yml"
_THEME_SYNC_FILE = "theme-sync.js"
_VERSIONS_SUFFIX = "_versions"
_VERSIONS_URL = "_versions"

_FRONT_MATTER = re.compile(r"\A---\n(.*?)\n---\n", re.S)

_MKDOCS_TEMPLATE = """\
site_name: House documentation
site_description: Devices, entities, manuals and decisions for this house
docs_dir: {docs_dir_name}
site_dir: {site_dir_name}
use_directory_urls: true
not_in_nav: |
  print.md

theme:
  name: material
  palette:
    - media: "(prefers-color-scheme: light)"
      scheme: default
      primary: teal
      accent: indigo
    - media: "(prefers-color-scheme: dark)"
      scheme: slate
      primary: teal
      accent: indigo
  features:
    - navigation.instant
    - navigation.tracking
    - navigation.top
    - navigation.footer
    - search.suggest
    - search.highlight

plugins:
  - search

extra_javascript:
  - theme-sync.js

markdown_extensions:
  - admonition
  - tables
  - attr_list
  - md_in_html
  - pymdownx.details
  - pymdownx.superfences
  - pymdownx.tabbed
  - pymdownx.highlight
"""

_THEME_SYNC_JS = """\
/* Match the HA theme, print on request, and keep external links out of the frame. */
(function () {
  var params = new URLSearchParams(window.location.search);
  var requested = params.get("theme");
  var scheme =
    requested === "dark" ? "slate" : requested === "light" ? "default" : null;

  function apply() {
    if (!scheme || !document.body) return;
    if (document.body.getAttribute("data-md-color-scheme") !== scheme) {
      document.body.setAttribute("data-md-color-scheme", scheme);
    }
    document.documentElement.setAttribute("data-md-color-scheme", scheme);
  }

  if (scheme) {
    apply();
    document.addEventListener("DOMContentLoaded", apply);
    window.addEventListener("load", apply);
    setTimeout(apply, 250);
  }

  if (params.get("print") === "1") {
    window.addEventListener("load", function () {
      setTimeout(function () {
        window.print();
      }, 500);
    });
  }

  function markExternal(anchor) {
    if (!anchor || !anchor.href) return;
    var url;
    try {
      url = new URL(anchor.href, window.location.href);
    } catch (err) {
      return;
    }
    if (url.protocol !== "http:" && url.protocol !== "https:") return;
    var internal =
      url.origin === window.location.origin &&
      url.pathname.indexOf("/ha_documentor_site/") === 0;
    if (!internal) {
      anchor.target = "_blank";
      anchor.rel = "noopener";
    }
  }

  function sweep() {
    document.querySelectorAll("a[href]").forEach(markExternal);
  }

  document.addEventListener("DOMContentLoaded", sweep);
  window.addEventListener("load", sweep);
  if (window.MutationObserver) {
    new MutationObserver(function (mutations) {
      mutations.forEach(function (mutation) {
        mutation.addedNodes.forEach(function (node) {
          if (node.nodeType !== 1) return;
          if (node.tagName === "A") markExternal(node);
          if (node.querySelectorAll) {
            node.querySelectorAll("a[href]").forEach(markExternal);
          }
        });
      });
    }).observe(document.documentElement, { childList: true, subtree: true });
  }
})();
"""

_HELPER_DOMAINS = {
    "input_boolean",
    "input_number",
    "input_text",
    "input_select",
    "input_datetime",
    "input_button",
    "counter",
    "timer",
    "schedule",
}

_MEDIA_PREFIX = "/media/"
_MEDIA_URL_PREFIX = "/media/local/"


@dataclass(slots=True)
class PagePlan:
    """One page to create or update."""

    rel_path: str
    title: str
    kind: str
    device_id: str | None = None
    area_id: str | None = None
    automation_id: str | None = None
    integration_domain: str | None = None
    script_id: str | None = None
    helper_domain: str | None = None
    device_type: str | None = None

    @property
    def has_front_matter(self) -> bool:
        """Whether this page carries authored knowledge."""
        return self.kind in (
            "device",
            "area",
            "automation",
            "script",
            "helper",
            "integration",
        )


@dataclass(slots=True)
class BuildContext:
    """Registry facts gathered once per run."""

    area_names: dict[str, str] = field(default_factory=dict)
    area_paths: dict[str, str] = field(default_factory=dict)
    devices: list[Any] = field(default_factory=list)
    device_paths: dict[str, str] = field(default_factory=dict)
    device_names: dict[str, str] = field(default_factory=dict)
    by_device: dict[str, list[Any]] = field(default_factory=dict)
    automations: list[Any] = field(default_factory=list)
    automation_paths: dict[str, str] = field(default_factory=dict)
    script_paths: dict[str, str] = field(default_factory=dict)
    helper_paths: dict[str, str] = field(default_factory=dict)
    type_paths: dict[str, str] = field(default_factory=dict)
    scripts: list[Any] = field(default_factory=list)
    helpers: dict[str, list[Any]] = field(default_factory=dict)
    device_types: dict[str, list[str]] = field(default_factory=dict)
    component_records: list[dict[str, Any]] = field(default_factory=list)
    component_slugs: set[str] = field(default_factory=set)
    integration_paths: dict[str, str] = field(default_factory=dict)
    integration_meta: dict[str, dict[str, Any]] = field(default_factory=dict)
    device_domains: dict[str, str] = field(default_factory=dict)
    entity_paths: dict[str, str] = field(default_factory=dict)
    entity_devices: dict[str, str] = field(default_factory=dict)
    orphans: list[Any] = field(default_factory=list)
    entries: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class GenerationResult:
    """Outcome of one generation run."""

    generated_at: datetime
    devices_documented: int = 0
    devices_without_description: int = 0
    devices_without_manual: int = 0
    areas_documented: int = 0
    automations_documented: int = 0
    entities_documented: int = 0
    orphan_entities_documented: int = 0
    pages_written: int = 0
    pages_updated: int = 0
    pages_unchanged: int = 0
    content_changes: int = 0
    pages_pruned: int = 0
    conflicts: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    @property
    def pages_total(self) -> int:
        """Total pages present after the run."""
        return (
            self.pages_written
            + self.pages_updated
            + self.pages_unchanged
            + len(self.conflicts)
        )

    def as_dict(self) -> dict[str, Any]:
        """Return a JSON-serialisable summary."""
        return {
            "generated_at": self.generated_at.isoformat(),
            "devices_documented": self.devices_documented,
            "devices_without_description": self.devices_without_description,
            "devices_without_manual": self.devices_without_manual,
            "areas_documented": self.areas_documented,
            "automations_documented": self.automations_documented,
            "entities_documented": self.entities_documented,
            "orphan_entities_documented": self.orphan_entities_documented,
            "pages_written": self.pages_written,
            "pages_updated": self.pages_updated,
            "pages_unchanged": self.pages_unchanged,
            "pages_pruned": self.pages_pruned,
            "pages_total": self.pages_total,
            "conflicts": list(self.conflicts),
            "warnings": list(self.warnings),
            "errors": list(self.errors),
        }


def slugify(value: str) -> str:
    """Turn a display name into a stable file name."""
    normalised = unicodedata.normalize("NFKD", value)
    ascii_value = normalised.encode("ascii", "ignore").decode("ascii")
    slug = re.sub(r"[^a-zA-Z0-9]+", "-", ascii_value).strip("-").lower()
    return slug or "unnamed"


def _begin(region: str) -> str:
    return f"<!-- ha_documentor:begin {region} -->"


def _end(region: str) -> str:
    return f"<!-- ha_documentor:end {region} -->"


def _block(region: str, body: str) -> str:
    return f"{_begin(region)}\n{body.strip(chr(10))}\n{_end(region)}"


def _replace_region(text: str, region: str, body: str) -> str | None:
    """Replace a region's body, keeping every byte outside it."""
    begin, end = _begin(region), _end(region)
    if text.count(begin) != 1 or text.count(end) != 1:
        return None
    start = text.index(begin) + len(begin)
    stop = text.index(end)
    if stop < start:
        return None
    return f"{text[:start]}\n{body.strip(chr(10))}\n{text[stop:]}"


def region_body(text: str, region: str) -> str | None:
    """Return the text inside a marker region, or None if not unique."""
    begin, end = _begin(region), _end(region)
    if text.count(begin) != 1 or text.count(end) != 1:
        return None
    start = text.index(begin) + len(begin)
    stop = text.index(end)
    if stop < start:
        return None
    return text[start:stop].strip()


def split_front_matter(text: str) -> tuple[str | None, str]:
    """Return the raw front matter and the body, or (None, text)."""
    match = _FRONT_MATTER.match(text)
    if not match:
        return None, text
    return match.group(1), text[match.end() :]


def parse_front_matter(raw: str | None) -> dict[str, Any]:
    """Parse a front-matter block, raising ValueError when it is unusable."""
    if raw is None:
        return {}
    try:
        data = yaml.safe_load(raw) or {}
    except yaml.YAMLError as err:
        raise ValueError(f"invalid YAML: {err}") from err
    if not isinstance(data, dict):
        raise ValueError("front matter is not a mapping")
    return data


def dump_front_matter(data: dict[str, Any]) -> str:
    """Render a front-matter block."""
    body = yaml.safe_dump(data, sort_keys=False, allow_unicode=True)
    return f"---\n{body}---\n"


def _cell(value: Any) -> str:
    """Make a value safe inside a Markdown table cell."""
    if value is None:
        return "—"
    if isinstance(value, (list, tuple)):
        value = ", ".join(str(item) for item in value)
    text = str(value).replace("|", "\\|").replace("\n", " ").strip()
    return text or "—"


def _code(value: Any) -> str:
    text = str(value or "")
    return f"`{text}`" if text else "—"


def _link(label: str, url: str) -> str:
    safe_label = str(label).replace("[", "(").replace("]", ")")
    return f"[{safe_label}]({url})"


class DocumentorGenerator:
    """One generation run over the current registries."""

    def __init__(
        self,
        hass: HomeAssistant,
        output_dir: Path,
        include_network: bool,
        enable_versions: bool = False,
    ) -> None:
        self.hass = hass
        self.output_dir = output_dir
        self.include_network = include_network
        self.enable_versions = enable_versions

        self._areas = ar.async_get(hass)
        self._devices = dr.async_get(hass)
        self._entities = er.async_get(hass)
        self._context = BuildContext()
        self._integrations: dict[str, dict[str, Any]] = {}

    # ------------------------------------------------------------------ entry

    async def async_run(self) -> GenerationResult:
        """Read authored knowledge, build every page, then write it."""
        await self._async_resolve_integrations()

        plans = self._plan()
        front_matter = await self.hass.async_add_executor_job(
            self._read_front_matter, plans
        )
        pages, index, result = self._build(plans, front_matter)

        return await self.hass.async_add_executor_job(
            self._write, pages, index, result
        )

    async def _async_resolve_integrations(self) -> None:
        """Resolve integration names and documentation URLs once."""
        for entry in self.hass.config_entries.async_entries():
            if entry.domain in self._integrations:
                continue
            try:
                integration = await async_get_integration(self.hass, entry.domain)
            except Exception:  # noqa: BLE001 - a broken integration must not stop docs
                self._integrations[entry.domain] = {}
                continue
            self._integrations[entry.domain] = {
                "name": integration.name,
                "docs": integration.documentation,
                "issues": integration.issue_tracker,
                "version": integration.version,
            }

    # -------------------------------------------------------------------- plan

    def _plan(self) -> list[PagePlan]:
        """Work out paths and titles, and gather registry facts."""
        ctx = self._context
        ctx.area_paths = {}
        ctx.device_paths = {}
        ctx.automation_paths = {}
        ctx.script_paths = {}
        ctx.helper_paths = {}
        ctx.type_paths = {}
        ctx.integration_paths = {}
        ctx.integration_meta = {}
        ctx.device_domains = {}
        ctx.entity_paths = {}
        ctx.entity_devices = {}
        ctx.device_types = {}
        ctx.component_records = []
        ctx.component_slugs = set()
        ctx.helpers = {}
        ctx.entries = {
            entry.entry_id: entry
            for entry in self.hass.config_entries.async_entries()
        }
        ctx.area_names = {
            area_id: area.name for area_id, area in self._areas.areas.items()
        }

        all_devices = list(self._devices.devices)
        ctx.device_names = {
            device.id: self._device_name(device) for device in all_devices
        }

        # Identifiers are contractually (domain, value), but a custom
        # integration can store a longer tuple (solax_modbus uses three).
        # Never unpack blindly, and report it once per integration.
        non_standard: dict[str, list[str]] = {}
        for device in all_devices:
            for identifier in device.identifiers:
                if identifier and len(identifier) != 2:
                    domain = str(identifier[0])
                    non_standard.setdefault(domain, []).append(
                        self._device_name(device)
                    )
        for domain, names in non_standard.items():
            _LOGGER.warning(
                "%s registers non-standard device identifiers (%d devices, "
                "e.g. %s); only the first part is used",
                domain,
                len(names),
                names[0],
            )
        own_device_ids = {
            device.id
            for device in all_devices
            if any(
                identifier and identifier[0] == DOMAIN
                for identifier in device.identifiers
            )
        }

        by_device: dict[str, list[Any]] = {}
        orphans: list[Any] = []
        for entry in self._entities.entities.values():
            if entry.disabled_by is not None or entry.domain == DOMAIN:
                continue
            if entry.device_id is None:
                if entry.domain in _HELPER_DOMAINS:
                    continue
                if entry.domain not in ("automation", "script"):
                    orphans.append(entry)
                continue
            if entry.device_id in own_device_ids:
                continue
            by_device.setdefault(entry.device_id, []).append(entry)
        ctx.by_device = by_device
        ctx.orphans = orphans
        for device_id, entries in by_device.items():
            for entry in entries:
                bucket = ctx.device_types.setdefault(entry.domain, [])
                if device_id not in bucket:
                    bucket.append(device_id)

        ctx.automations = sorted(
            (
                entry
                for entry in self._entities.entities.values()
                if entry.domain == "automation" and entry.disabled_by is None
            ),
            key=lambda item: self._entity_name(item).lower(),
        )
        ctx.scripts = sorted(
            (
                entry
                for entry in self._entities.entities.values()
                if entry.domain == "script" and entry.disabled_by is None
            ),
            key=lambda item: self._entity_name(item).lower(),
        )
        for entry in self._entities.entities.values():
            if entry.disabled_by is not None:
                continue
            if entry.domain in _HELPER_DOMAINS:
                ctx.helpers.setdefault(entry.domain, []).append(entry)
        for items in ctx.helpers.values():
            items.sort(key=lambda item: self._entity_name(item).lower())

        documentable = [
            device
            for device in all_devices
            if device.disabled_by is None and device.id not in own_device_ids
        ]
        documentable.sort(key=lambda device: self._device_name(device).lower())
        ctx.devices = documentable

        used_slugs: set[str] = set()
        for device in documentable:
            slug = self._unique_slug(slugify(self._device_name(device)), used_slugs)
            ctx.device_paths[device.id] = f"devices/{slug}.md"
        for area_id in sorted(
            ctx.area_names, key=lambda key: ctx.area_names[key].lower()
        ):
            slug = self._unique_slug(slugify(ctx.area_names[area_id]), used_slugs)
            ctx.area_paths[area_id] = f"areas/{slug}.md"

        entry_domains: dict[str, list[Any]] = {}
        for entry in ctx.entries.values():
            entry_domains.setdefault(entry.domain, []).append(entry)

        ctx.device_domains = {}
        for device in documentable:
            entry = ctx.entries.get(device.config_entry_id)
            ctx.device_domains[device.id] = entry.domain if entry else "none"

        domains = set(entry_domains)
        if any(domain == "none" for domain in ctx.device_domains.values()):
            domains.add("none")

        integration_slugs: set[str] = set()
        for domain in sorted(domains):
            slug = self._unique_slug(slugify(domain), integration_slugs)
            ctx.integration_paths[domain] = f"integrations/{slug}.md"

        script_slugs: set[str] = set()
        for entry in ctx.scripts:
            slug = self._unique_slug(
                slugify(self._entity_name(entry)), script_slugs
            )
            ctx.script_paths[entry.entity_id] = f"scripts/{slug}.md"

        helper_slugs: set[str] = set()
        for domain in sorted(ctx.helpers):
            slug = self._unique_slug(slugify(domain), helper_slugs)
            ctx.helper_paths[domain] = f"helpers/{slug}.md"

        type_slugs: set[str] = set()
        for domain in sorted(ctx.device_types):
            slug = self._unique_slug(slugify(domain), type_slugs)
            ctx.type_paths[domain] = f"types/{slug}.md"

        for domain in domains:
            if domain == "none":
                ctx.integration_meta[domain] = {
                    "name": "No integration",
                    "docs": None,
                    "issues": None,
                    "entries": 0,
                    "version": None,
                }
                continue
            info = self._integrations.get(domain, {})
            domain_entries = entry_domains.get(domain, [])
            ctx.integration_meta[domain] = {
                "name": info.get("name")
                or (domain_entries[0].title if domain_entries else domain),
                "docs": info.get("docs"),
                "issues": info.get("issues"),
                "entries": len(domain_entries),
                "version": info.get("version"),
            }

        plans = [
            PagePlan(
                rel_path="index.md",
                title="Overview",
                kind="index",
            )
        ]
        for area_id, area_name in sorted(
            ctx.area_names.items(), key=lambda item: item[1].lower()
        ):
            plans.append(
                PagePlan(
                    rel_path=ctx.area_paths[area_id],
                    title=area_name,
                    kind="area",
                    area_id=area_id,
                )
            )
        plans.append(
            PagePlan(
                rel_path="areas/index.md",
                title="All areas",
                kind="areas-index",
            )
        )

        for domain in sorted(
            domains, key=lambda item: ctx.integration_meta[item]["name"].lower()
        ):
            plans.append(
                PagePlan(
                    rel_path=ctx.integration_paths[domain],
                    title=ctx.integration_meta[domain]["name"],
                    kind="integration",
                    integration_domain=domain,
                )
            )
        plans.append(
            PagePlan(
                rel_path="integrations/index.md",
                title="All integrations",
                kind="integrations-index",
            )
        )

        for entry in ctx.scripts:
            plans.append(
                PagePlan(
                    rel_path=ctx.script_paths[entry.entity_id],
                    title=self._entity_name(entry),
                    kind="script",
                    script_id=entry.entity_id,
                )
            )
        plans.append(
            PagePlan(rel_path="scripts.md", title="Scripts", kind="scripts")
        )

        for domain in sorted(ctx.helpers):
            plans.append(
                PagePlan(
                    rel_path=ctx.helper_paths[domain],
                    title=domain.replace("_", " ").title(),
                    kind="helper",
                    helper_domain=domain,
                )
            )
        plans.append(
            PagePlan(
                rel_path="helpers/index.md",
                title="All helpers",
                kind="helpers-index",
            )
        )

        for domain in sorted(ctx.device_types):
            plans.append(
                PagePlan(
                    rel_path=ctx.type_paths[domain],
                    title=domain.replace("_", " ").title(),
                    kind="device-type",
                    device_type=domain,
                )
            )
        plans.append(
            PagePlan(
                rel_path="types/index.md",
                title="All types",
                kind="types-index",
            )
        )

        for device in documentable:
            plans.append(
                PagePlan(
                    rel_path=ctx.device_paths[device.id],
                    title=self._device_name(device),
                    kind="device",
                    device_id=device.id,
                )
            )
        plans.append(
            PagePlan(
                rel_path="devices/index.md",
                title="All devices",
                kind="devices-index",
            )
        )

        for entry in ctx.automations:
            slug = self._unique_slug(
                slugify(self._entity_name(entry)), used_slugs
            )
            path = f"automations/{slug}.md"
            ctx.automation_paths[entry.entity_id] = path
            plans.append(
                PagePlan(
                    rel_path=path,
                    title=self._entity_name(entry),
                    kind="automation",
                    automation_id=entry.entity_id,
                )
            )

        ctx.entity_paths = {
            entry.entity_id: ctx.device_paths[device_id]
            for device_id, entries in by_device.items()
            if device_id in ctx.device_paths
            for entry in entries
        }
        ctx.entity_devices = {
            entry.entity_id: device_id
            for device_id, entries in by_device.items()
            for entry in entries
        }

        plans.append(
            PagePlan(
                rel_path="automations.md",
                title="Automations",
                kind="automations",
            )
        )
        plans.append(
            PagePlan(
                rel_path="unassigned-entities.md",
                title="Unassigned entities",
                kind="orphans",
            )
        )
        return plans

    def _read_front_matter(
        self, plans: list[PagePlan]
    ) -> dict[str, tuple[str | None, dict[str, Any], str | None]]:
        """Read the authored block from each existing page (runs in executor)."""
        stored: dict[str, tuple[str | None, dict[str, Any], str | None]] = {}
        for plan in plans:
            if not plan.has_front_matter:
                stored[plan.rel_path] = (None, {}, None)
                continue
            path = self.output_dir / plan.rel_path
            if not path.exists():
                stored[plan.rel_path] = (None, {}, None)
                continue
            text = path.read_text(encoding="utf-8")
            raw, _ = split_front_matter(text)
            if raw is None and text.startswith("---"):
                stored[plan.rel_path] = (None, {}, "unterminated front matter")
                continue
            try:
                data = parse_front_matter(raw)
            except ValueError as err:
                stored[plan.rel_path] = (None, {}, str(err))
                continue
            stored[plan.rel_path] = (raw, data, None)
        return stored

    # ------------------------------------------------------------------- build

    def _build(
        self,
        plans: list[PagePlan],
        front_matter: dict[str, tuple[str | None, dict[str, Any], str | None]],
    ) -> tuple[list[tuple[PagePlan, str, str]], dict[str, Any], GenerationResult]:
        """Build every page body. Pure in-memory work on the event loop."""
        result = GenerationResult(generated_at=dt_util.utcnow())
        ctx = self._context
        pages: list[tuple[PagePlan, str, str]] = []

        device_records: list[dict[str, Any]] = []
        area_records: list[dict[str, Any]] = []
        automation_records: list[dict[str, Any]] = []
        integration_records: list[dict[str, Any]] = []
        script_records: list[dict[str, Any]] = []
        helper_records: list[dict[str, Any]] = []
        type_records: list[dict[str, Any]] = []

        for plan in plans:
            raw, data, error = front_matter.get(
                plan.rel_path, (None, {}, None)
            )
            if error is not None:
                result.conflicts.append(f"{plan.rel_path} ({error})")
                data = {}

            if plan.kind == "device":
                body, record = self._device_body(plan, data, result)
                device_records.append(record)
            elif plan.kind == "area":
                body, record = self._area_body(plan, data, result)
                area_records.append(record)
            elif plan.kind == "automation":
                body, record = self._automation_body(plan, data, result)
                automation_records.append(record)
            elif plan.kind == "integration":
                body, record = self._integration_body(plan, data, result)
                integration_records.append(record)
            elif plan.kind == "areas-index":
                body = self._areas_index_body(area_records)
            elif plan.kind == "devices-index":
                body = self._devices_index_body(device_records)
            elif plan.kind == "integrations-index":
                body = self._integrations_index_body(integration_records)
            elif plan.kind == "script":
                body, record = self._script_body(plan, data, result)
                script_records.append(record)
            elif plan.kind == "scripts":
                body = self._scripts_body(script_records)
            elif plan.kind == "helper":
                body, record = self._helper_body(plan, data, result)
                helper_records.append(record)
            elif plan.kind == "helpers-index":
                body = self._helpers_index_body(helper_records)
            elif plan.kind == "device-type":
                body, record = self._type_body(plan, data, result)
                type_records.append(record)
            elif plan.kind == "types-index":
                body = self._types_index_body(type_records)
            elif plan.kind == "automations":
                body = self._automations_body(ctx.automations)
            elif plan.kind == "orphans":
                body = self._orphans_body(ctx.orphans, ctx.area_names)
            else:
                body = ""

            pages.append((plan, self._front_matter_text(plan, data), body))

        for component in ctx.component_records:
            pages.append(
                (
                    PagePlan(
                        rel_path=component["path"],
                        title=component["name"],
                        kind="component",
                    ),
                    "",
                    self._component_body(component, result),
                )
            )

        counts = {
            "devices": len(ctx.devices),
            "components": len(ctx.component_records),
            "areas": len(ctx.area_names),
            "integrations": len(integration_records),
            "automations": len(ctx.automations),
            "scripts": len(ctx.scripts),
            "helpers": sum(len(items) for items in ctx.helpers.values()),
            "types": len(type_records),
            "entities": sum(len(items) for items in ctx.by_device.values()),
            "orphans": len(ctx.orphans),
        }
        index = {
            "generated_at": result.generated_at.isoformat(),
            "structure": {"hash": self._structure_hash(), "counts": counts},
            "include_network": self.include_network,
            "counts": counts,
            "areas": area_records,
            "integrations": integration_records,
            "components": ctx.component_records,
            "scripts": script_records,
            "helpers": helper_records,
            "types": type_records,
            "devices": device_records,
            "automations": automation_records,
            "unassigned_entities": [
                {
                    "entity_id": entry.entity_id,
                    "name": self._entity_name(entry),
                }
                for entry in ctx.orphans
            ],
        }

        result.devices_documented = len(device_records)
        result.devices_without_description = sum(
            1 for record in device_records if not record["summary"]
        )
        result.devices_without_manual = sum(
            1 for record in device_records if not record["manuals"]
        )
        result.areas_documented = len(area_records)
        result.automations_documented = len(ctx.automations)
        result.entities_documented = counts["entities"]
        result.orphan_entities_documented = counts["orphans"]

        # The index page is built last so it can carry the final counts.
        index_plan = PagePlan(
            rel_path="index.md", title="Overview", kind="index"
        )
        pages[0] = (index_plan, "", self._index_body(index))

        return pages, index, result

    def _front_matter_text(self, plan: PagePlan, data: dict[str, Any]) -> str:
        """Return the block to write for a new or migrated page."""
        if not plan.has_front_matter:
            return ""
        # Only ever written for a page that has no block yet, so the defaults are
        # used. An existing block is preserved byte for byte by the writer.
        return dump_front_matter(self._front_matter_defaults(plan))

    def _front_matter_defaults(self, plan: PagePlan) -> dict[str, Any]:
        if plan.kind == "script":
            return {
                "script_id": plan.script_id,
                "summary": "",
                "controls": [],
                "docs": [],
                "related": [],
            }
        if plan.kind == "helper":
            return {
                "domain": plan.helper_domain,
                "summary": "",
                "docs": [],
            }
        if plan.kind == "integration":
            return {
                "domain": plan.integration_domain,
                "summary": "",
                "docs": [],
            }
        if plan.kind == "automation":
            return {
                "automation_id": plan.automation_id,
                "summary": "",
                "controls": [],
                "docs": [],
                "related": [],
            }
        if plan.kind == "area":
            return {
                "area_id": plan.area_id,
                "kind": "area",
                "summary": "",
            }
        device = self._find_device(plan.device_id)
        entry = self._context.entries.get(
            getattr(device, "config_entry_id", None) or ""
        )
        return {
            "device_id": plan.device_id,
            "kind": self._derived_kind(device, entry),
            "summary": "",
            "specs": {},
            "manuals": [],
            "docs": [],
            "related": [],
        }

    # ------------------------------------------------------------- device body

    def _device_body(
        self,
        plan: PagePlan,
        data: dict[str, Any],
        result: GenerationResult,
    ) -> tuple[str, dict[str, Any]]:
        device = self._find_device(plan.device_id)
        if device is None:
            return "_Device no longer exists._", {}

        ctx = self._context
        entry = ctx.entries.get(device.config_entry_id)
        entry_domain = entry.domain if entry else None
        info = self._integrations.get(entry_domain or "", {})
        integration_name = info.get("name")
        integration_docs = info.get("docs")
        if entry_domain == "hassio" and entry is not None:
            integration_name = entry.title
        if entry is not None and integration_name is None:
            integration_name = entry.title

        area_id = self._device_area_id(device)
        area_label = ctx.area_names.get(area_id or "", "Unassigned")

        summary = str(data.get("summary") or "").strip()
        kind = str(data.get("kind") or self._derived_kind(device, entry))

        rows: list[tuple[str, str]] = []
        if area_id in ctx.area_paths:
            rows.append(
                ("Area", _link(area_label, f"../{ctx.area_paths[area_id]}"))
            )
        else:
            rows.append(("Area", "Unassigned"))
        rows.append(("Type", kind.replace("_", " ").capitalize()))

        if integration_name:
            label = str(integration_name)
            integration_path = self._context.integration_paths.get(
                entry_domain or ""
            )
            if integration_path:
                rows.append(
                    ("Integration", _link(label, f"../{integration_path}"))
                )
            elif integration_docs:
                rows.append(("Integration", _link(label, integration_docs)))
            else:
                rows.append(("Integration", _cell(label)))

        type_links = []
        for domain in sorted(
            {item.domain for item in ctx.by_device.get(device.id, [])}
        ):
            path = ctx.type_paths.get(domain)
            if path:
                type_links.append(
                    _link(domain.replace("_", " ").title(), f"../{path}")
                )
        if type_links:
            rows.append(("Types", ", ".join(type_links)))

        for label, value in (
            ("Manufacturer", device.manufacturer),
            ("Model", device.model),
            ("Model ID", device.model_id),
            ("Firmware", device.sw_version),
            ("Hardware", device.hw_version),
        ):
            if value:
                rows.append((label, _cell(value)))

        if device.via_device_id:
            parent = ctx.device_names.get(device.via_device_id)
            if parent:
                rows.append(("Connected via", _cell(parent)))

        rows.append(("Device ID", _code(device.id)))
        rows.extend(self._network_rows(device))

        lines = [summary or "_No summary yet._", ""]
        lines.extend(["| Field | Value |", "| --- | --- |"])
        lines.extend(f"| **{label}** | {value} |" for label, value in rows)
        lines.append("")

        lines.append("### Specification")
        lines.append("")
        specs = data.get("specs") or {}
        if isinstance(specs, dict) and specs:
            lines.append("| Item | Value |")
            lines.append("| --- | --- |")
            for key, value in specs.items():
                lines.append(f"| {_cell(key)} | {_cell(value)} |")
        else:
            lines.append("_No specification recorded yet._")
        lines.append("")

        lines.append("### Manuals and references")
        lines.append("")
        manuals = self._manual_rows(data.get("manuals"), result)
        docs = self._doc_rows(data.get("docs"))
        if manuals or docs:
            if manuals:
                lines.append("| Document | Open |")
                lines.append("| --- | --- |")
                lines.extend(manuals)
            for doc in docs:
                lines.append(f"- {doc}")
        else:
            lines.append("_No manual or reference recorded yet._")
        lines.append("")

        related = self._related_rows(data.get("related"), result, "devices")
        if related:
            lines.append("### Related devices")
            lines.append("")
            lines.extend(f"- {item}" for item in related)
            lines.append("")

        components = data.get("components") or []
        device_components: list[dict[str, Any]] = []
        if isinstance(components, list) and components:
            lines.extend(["### Components", ""])
            for component in components:
                if not isinstance(component, dict):
                    continue
                name = str(component.get("name") or "").strip()
                if not name:
                    continue
                slug = self._unique_slug(slugify(name), ctx.component_slugs)
                path = f"components/{slug}.md"
                summary = str(component.get("summary") or "").strip()
                component_type = str(component.get("type") or "").strip()
                specs = component.get("specs") or {}
                manuals = component.get("manuals") or []
                docs = component.get("docs") or []

                lines.append(f"#### {name}")
                lines.append("")
                if component_type:
                    lines.append(f"**Type:** {component_type}  ")
                lines.append(
                    f"**Component page:** {_link(name, f'../{path}')}"
                )
                lines.append("")
                if summary:
                    lines.extend([summary, ""])
                if isinstance(specs, dict) and specs:
                    lines.extend(["| Item | Value |", "| --- | --- |"])
                    for key, value in specs.items():
                        lines.append(f"| {_cell(key)} | {_cell(value)} |")
                    lines.append("")
                manual_rows = self._manual_rows(manuals, result)
                if manual_rows:
                    lines.extend(["| Document | Open |", "| --- | --- |"])
                    lines.extend(manual_rows)
                    lines.append("")
                doc_rows = self._doc_rows(docs)
                if doc_rows:
                    lines.extend(doc_rows)
                    lines.append("")

                ctx.component_records.append(
                    {
                        "name": name,
                        "type": component_type or None,
                        "summary": summary or None,
                        "specs": specs if isinstance(specs, dict) else {},
                        "manuals": self._manual_records(manuals, result),
                        "docs": self._doc_records(docs),
                        "controller_id": device.id,
                        "controller_name": self._device_name(device),
                        "controller_path": plan.rel_path,
                        "path": path,
                    }
                )
                device_components.append(
                    {
                        "name": name,
                        "path": path,
                        "type": component_type or None,
                    }
                )

        entities = sorted(
            ctx.by_device.get(device.id, []),
            key=lambda item: self._entity_name(item).lower(),
        )
        lines.append(f"### Entities ({len(entities)})")
        lines.append("")
        entity_records: list[dict[str, Any]] = []
        if entities:
            lines.append("| Entity | Name | Class | Unit |")
            lines.append("| --- | --- | --- | --- |")
            for registered in entities:
                device_class = (
                    getattr(registered, "device_class", None)
                    or getattr(registered, "original_device_class", None)
                )
                unit = getattr(registered, "unit_of_measurement", None)
                lines.append(
                    "| "
                    + " | ".join(
                        (
                            _code(registered.entity_id),
                            _cell(self._entity_name(registered)),
                            _cell(device_class),
                            _cell(unit),
                        )
                    )
                    + " |"
                )
                entity_records.append(
                    {
                        "entity_id": registered.entity_id,
                        "name": self._entity_name(registered),
                        "device_class": device_class,
                        "unit": unit,
                        "category": str(registered.entity_category)
                        if registered.entity_category
                        else None,
                    }
                )
        else:
            lines.append("_No enabled entities are attached to this device._")

        record = {
            "id": device.id,
            "name": plan.title,
            "path": plan.rel_path,
            "area_id": area_id,
            "area": ctx.area_names.get(area_id or ""),
            "kind": kind,
            "summary": summary or None,
            "manufacturer": device.manufacturer,
            "model": device.model,
            "integration": {
                "name": integration_name,
                "docs": integration_docs,
                "domain": entry_domain,
            },
            "specs": specs if isinstance(specs, dict) else {},
            "manuals": self._manual_records(data.get("manuals"), result),
            "docs": self._doc_records(data.get("docs")),
            "related": self._related_records(data.get("related")),
            "components": device_components,
            "entities": entity_records,
        }
        return "\n".join(lines), record

    def _manual_rows(
        self, manuals: Any, result: GenerationResult
    ) -> list[str]:
        rows: list[str] = []
        for item in self._manual_items(manuals):
            title = item.get("title") or Path(str(item.get("file", ""))).name
            file = item.get("file")
            if not file:
                result.warnings.append(f"manual without a file: {title}")
                continue
            url, exists = self._manual_url(str(file))
            label = _link(str(title), url) if url else _cell(title)
            if exists:
                rows.append(f"| {label} | `{file}` |")
            else:
                result.warnings.append(f"manual file not found: {file}")
                rows.append(f"| {label} | missing: `{file}` |")
        return rows

    def _manual_records(
        self, manuals: Any, result: GenerationResult
    ) -> list[dict[str, Any]]:
        records: list[dict[str, Any]] = []
        for item in self._manual_items(manuals):
            file = str(item.get("file") or "")
            url, exists = self._manual_url(file)
            records.append(
                {
                    "title": item.get("title") or Path(file).name,
                    "file": file or None,
                    "url": url,
                    "exists": exists,
                }
            )
        return records

    @staticmethod
    def _manual_items(manuals: Any) -> list[dict[str, Any]]:
        if not isinstance(manuals, list):
            return []
        return [item for item in manuals if isinstance(item, dict)]

    @staticmethod
    def _manual_url(file: str) -> tuple[str | None, bool]:
        if not file.startswith(_MEDIA_PREFIX):
            return None, False
        relative = file[len(_MEDIA_PREFIX) :]
        path = Path("/media") / relative
        return f"{_MEDIA_URL_PREFIX}{relative}", path.is_file()

    def _doc_rows(self, docs: Any) -> list[str]:
        return [
            f"- {_link(item.get('title') or item.get('url'), str(item.get('url')))}"
            for item in self._doc_records(docs)
            if item.get("url")
        ]

    @staticmethod
    def _doc_records(docs: Any) -> list[dict[str, Any]]:
        if not isinstance(docs, list):
            return []
        return [
            {"title": item.get("title"), "url": item.get("url")}
            for item in docs
            if isinstance(item, dict)
        ]

    def _related_rows(
        self, related: Any, result: GenerationResult, from_dir: str = ""
    ) -> list[str]:
        rows: list[str] = []
        for item in self._related_records(related):
            device_id = item.get("device_id")
            if not device_id:
                continue
            name = self._context.device_names.get(device_id)
            path = self._context.device_paths.get(device_id)
            if not name or not path:
                result.warnings.append(f"related device not found: {device_id}")
                continue
            label = _link(name, os.path.relpath(path, from_dir or "."))
            note = item.get("note")
            rows.append(f"{label} — {note}" if note else label)
        return rows

    @staticmethod
    def _related_records(related: Any) -> list[dict[str, Any]]:
        if not isinstance(related, list):
            return []
        return [item for item in related if isinstance(item, dict)]

    # ------------------------------------------------------------- scripts

    def _script_body(
        self,
        plan: PagePlan,
        data: dict[str, Any],
        result: GenerationResult,
    ) -> tuple[str, dict[str, Any]]:
        ctx = self._context
        entry = next(
            (item for item in ctx.scripts if item.entity_id == plan.script_id),
            None,
        )
        if entry is None:
            return "_Script no longer exists._", {}

        record = self._automation_record(entry)
        summary = str(data.get("summary") or "").strip()

        lines = [summary or "_No summary yet._", ""]
        lines.extend(["| Field | Value |", "| --- | --- |"])
        lines.append(f"| **Entity** | {_code(entry.entity_id)} |")
        lines.append(f"| **Script ID** | {_code(record['id'])} |")
        lines.append(f"| **Mode** | {_cell(record['mode'])} |")
        lines.append("")

        lines.append("### Controls")
        lines.append("")
        controls = data.get("controls") or []
        if isinstance(controls, list) and controls:
            for control in controls:
                control_id = str(control)
                path = ctx.entity_paths.get(control_id)
                if path:
                    device_id = ctx.entity_devices.get(control_id)
                    label = ctx.device_names.get(device_id or "", control_id)
                    lines.append(
                        f"- {_code(control_id)} — "
                        f"{_link(label, os.path.relpath(path, 'scripts'))}"
                    )
                else:
                    lines.append(f"- {_code(control_id)}")
        else:
            lines.append("_No controls recorded yet._")
        lines.append("")

        docs = self._doc_rows(data.get("docs"))
        if docs:
            lines.extend(["### References", ""])
            lines.extend(docs)
            lines.append("")

        related = self._related_rows(data.get("related"), result, "scripts")
        if related:
            lines.extend(["### Related devices", ""])
            lines.extend(f"- {item}" for item in related)
            lines.append("")

        return "\n".join(lines), {
            "entity_id": entry.entity_id,
            "id": record["id"],
            "name": plan.title,
            "path": plan.rel_path,
            "mode": record["mode"],
            "summary": summary or None,
            "controls": [str(item) for item in controls]
            if isinstance(controls, list)
            else [],
            "last_triggered": record["last_triggered"],
            "status": record["status"],
        }

    def _scripts_body(self, records: list[dict[str, Any]]) -> str:
        lines = [f"**Scripts:** {len(records)}", ""]
        if not records:
            lines.append("_No scripts are defined._")
            return "\n".join(lines)
        lines.extend(
            [
                "| Script | Entity | Mode | Last triggered | Status |",
                "| --- | --- | --- | --- | --- |",
            ]
        )
        for record in records:
            name = _link(record["name"], record["path"])
            lines.append(
                "| "
                + " | ".join(
                    (
                        name,
                        _code(record["entity_id"]),
                        _cell(record["mode"]),
                        _cell(record["last_triggered"]),
                        _cell(record["status"]),
                    )
                )
                + " |"
            )
        return "\n".join(lines)

    # -------------------------------------------------------------- helpers

    def _helper_body(
        self,
        plan: PagePlan,
        data: dict[str, Any],
        result: GenerationResult,
    ) -> tuple[str, dict[str, Any]]:
        ctx = self._context
        domain = plan.helper_domain or ""
        entries = ctx.helpers.get(domain, [])
        summary = str(data.get("summary") or "").strip()

        lines = [summary or "_No summary yet._", ""]
        lines.extend(["| Field | Value |", "| --- | --- |"])
        lines.append(f"| **Domain** | {_code(domain)} |")
        lines.append(f"| **Helpers** | {len(entries)} |")
        lines.append("")

        lines.append("### Helpers")
        lines.append("")
        if entries:
            lines.extend(
                [
                    "| Helper | Entity | Area |",
                    "| --- | --- | --- |",
                ]
            )
            for entry in entries:
                lines.append(
                    "| "
                    + " | ".join(
                        (
                            _cell(self._entity_name(entry)),
                            _code(entry.entity_id),
                            _cell(
                                ctx.area_names.get(entry.area_id or "", "—")
                            ),
                        )
                    )
                    + " |"
                )
        else:
            lines.append("_None._")
        lines.append("")

        docs = self._doc_rows(data.get("docs"))
        if docs:
            lines.extend(["### References", ""])
            lines.extend(docs)
            lines.append("")

        return "\n".join(lines), {
            "domain": domain,
            "name": plan.title,
            "path": plan.rel_path,
            "summary": summary or None,
            "helpers": [entry.entity_id for entry in entries],
        }

    def _helpers_index_body(self, records: list[dict[str, Any]]) -> str:
        lines = [
            "Helpers are input and utility entities that have no device.",
            "",
            "| Type | Domain | Helpers |",
            "| --- | --- | --- |",
        ]
        for record in sorted(records, key=lambda item: item["name"].lower()):
            label = _link(record["name"], Path(record["path"]).name)
            lines.append(
                f"| {label} | {_code(record['domain'])} | "
                f"{len(record['helpers'])} |"
            )
        return "\n".join(lines)

    # ---------------------------------------------------------- device types

    def _type_body(
        self,
        plan: PagePlan,
        data: dict[str, Any],
        result: GenerationResult,
    ) -> tuple[str, dict[str, Any]]:
        ctx = self._context
        domain = plan.device_type or ""
        ids = set(ctx.device_types.get(domain, []))
        members = [device for device in ctx.devices if device.id in ids]

        lines = [
            f"Devices that expose at least one {_code(domain)} entity.",
            "",
            f"**Devices:** {len(members)}",
            "",
        ]
        if members:
            lines.extend(
                [
                    "| Device | Manufacturer | Model | Area | Integration |",
                    "| --- | --- | --- | --- | --- |",
                ]
            )
            for device in sorted(
                members, key=lambda item: self._device_name(item).lower()
            ):
                path = ctx.device_paths.get(device.id)
                label = (
                    _link(self._device_name(device), f"../{path}")
                    if path
                    else _cell(self._device_name(device))
                )
                integration_domain = ctx.device_domains.get(device.id, "")
                integration_path = ctx.integration_paths.get(integration_domain)
                integration = (
                    _link(
                        ctx.integration_meta[integration_domain]["name"],
                        os.path.relpath(integration_path, "types"),
                    )
                    if integration_path
                    else _cell(
                        ctx.integration_meta.get(integration_domain, {}).get(
                            "name"
                        )
                    )
                )
                area = ctx.area_names.get(
                    self._device_area_id(device) or "", "Unassigned"
                )
                lines.append(
                    "| "
                    + " | ".join(
                        (
                            label,
                            _cell(device.manufacturer),
                            _cell(device.model),
                            _cell(area),
                            integration,
                        )
                    )
                    + " |"
                )
        else:
            lines.append("_No devices expose this entity type._")

        return "\n".join(lines), {
            "domain": domain,
            "name": plan.title,
            "path": plan.rel_path,
            "devices": len(members),
        }

    def _types_index_body(self, records: list[dict[str, Any]]) -> str:
        lines = [
            "Devices grouped by the kinds of entities they expose.",
            "",
            "| Type | Domain | Devices |",
            "| --- | --- | --- |",
        ]
        for record in sorted(records, key=lambda item: item["name"].lower()):
            label = _link(record["name"], Path(record["path"]).name)
            lines.append(
                f"| {label} | {_code(record['domain'])} | "
                f"{record['devices']} |"
            )
        return "\n".join(lines)

    # --------------------------------------------------------- automation page

    def _automation_body(
        self,
        plan: PagePlan,
        data: dict[str, Any],
        result: GenerationResult,
    ) -> tuple[str, dict[str, Any]]:
        ctx = self._context
        entry = next(
            (
                item
                for item in ctx.automations
                if item.entity_id == plan.automation_id
            ),
            None,
        )
        if entry is None:
            return "_Automation no longer exists._", {}

        record = self._automation_record(entry)
        summary = str(data.get("summary") or "").strip()

        lines = [summary or "_No summary yet._", ""]
        lines.extend(["| Field | Value |", "| --- | --- |"])
        lines.append(f"| **Entity** | {_code(entry.entity_id)} |")
        lines.append(f"| **Automation ID** | {_code(record['id'])} |")
        lines.append(f"| **Mode** | {_cell(record['mode'])} |")
        lines.append("")

        lines.append("### Controls")
        lines.append("")
        controls = data.get("controls") or []
        if isinstance(controls, list) and controls:
            for control in controls:
                control_id = str(control)
                path = ctx.entity_paths.get(control_id)
                if path:
                    device_id = ctx.entity_devices.get(control_id)
                    label = ctx.device_names.get(device_id or "", control_id)
                    lines.append(
                        f"- {_code(control_id)} — "
                        f"{_link(label, os.path.relpath(path, 'automations'))}"
                    )
                else:
                    lines.append(f"- {_code(control_id)}")
        else:
            lines.append("_No controls recorded yet._")
        lines.append("")

        docs = self._doc_rows(data.get("docs"))
        if docs:
            lines.extend(["### References", ""])
            lines.extend(docs)
            lines.append("")

        related = self._related_rows(data.get("related"), result, "automations")
        if related:
            lines.extend(["### Related devices", ""])
            lines.extend(f"- {item}" for item in related)
            lines.append("")

        return "\n".join(lines), {
            "entity_id": entry.entity_id,
            "id": record["id"],
            "name": plan.title,
            "path": plan.rel_path,
            "mode": record["mode"],
            "summary": summary or None,
            "controls": [str(item) for item in controls]
            if isinstance(controls, list)
            else [],
            "last_triggered": record["last_triggered"],
            "status": record["status"],
        }

    # --------------------------------------------------------------- area body

    def _area_body(
        self,
        plan: PagePlan,
        data: dict[str, Any],
        result: GenerationResult,
    ) -> tuple[str, dict[str, Any]]:
        ctx = self._context
        members = [
            device
            for device in ctx.devices
            if self._device_area_id(device) == plan.area_id
        ]
        entity_total = sum(len(ctx.by_device.get(device.id, [])) for device in members)

        groups: dict[str, list[Any]] = {}
        for device in members:
            domain = ctx.device_domains.get(device.id, "none")
            groups.setdefault(domain, []).append(device)

        automations = [
            entry
            for entry in ctx.automations
            if entry.area_id == plan.area_id
        ]
        scripts = [
            entry for entry in ctx.scripts if entry.area_id == plan.area_id
        ]
        helpers = [
            entry
            for entries in ctx.helpers.values()
            for entry in entries
            if entry.area_id == plan.area_id
        ]

        summary = str(data.get("summary") or "").strip()
        lines = [
            summary or "_No summary yet._",
            "",
            f"**Devices:** {len(members)}  ",
            f"**Integrations:** {len(groups)}  ",
            f"**Automations:** {len(automations)}  ",
            f"**Scripts:** {len(scripts)}  ",
            f"**Helpers:** {len(helpers)}",
            "",
            "### Integrations",
            "",
        ]
        if groups:
            lines.extend(
                [
                    "| Integration | Devices |",
                    "| --- | --- |",
                ]
            )
            for domain in sorted(
                groups, key=lambda item: ctx.integration_meta[item]["name"].lower()
            ):
                path = ctx.integration_paths.get(domain)
                name = ctx.integration_meta.get(domain, {}).get("name", domain)
                label = _link(name, f"../{path}") if path else _cell(name)
                lines.append(f"| {label} | {len(groups[domain])} |")
        else:
            lines.append("_No integrations are represented in this area._")

        lines.extend(["", "### Devices", ""])
        if groups:
            for domain in sorted(
                groups, key=lambda item: ctx.integration_meta[item]["name"].lower()
            ):
                name = ctx.integration_meta.get(domain, {}).get("name", domain)
                lines.extend([f"#### {name}", ""])
                lines.extend(
                    [
                        "| Device | Model | Entities |",
                        "| --- | --- | --- |",
                    ]
                )
                for device in sorted(
                    groups[domain], key=lambda item: self._device_name(item).lower()
                ):
                    path = ctx.device_paths.get(device.id)
                    device_name = self._device_name(device)
                    label = (
                        _link(device_name, f"../{path}")
                        if path
                        else _cell(device_name)
                    )
                    lines.append(
                        f"| {label} | {_cell(device.model)} | "
                        f"{len(ctx.by_device.get(device.id, []))} |"
                    )
                lines.append("")
        else:
            lines.append("_No devices are assigned to this area._")
            lines.append("")

        lines.extend(["### Automations", ""])
        if automations:
            lines.extend(
                ["| Automation | Entity |", "| --- | --- |"]
            )
            for entry in automations:
                path = ctx.automation_paths.get(entry.entity_id)
                label = (
                    _link(self._entity_name(entry), f"../{path}")
                    if path
                    else _cell(self._entity_name(entry))
                )
                lines.append(f"| {label} | {_code(entry.entity_id)} |")
        else:
            lines.append("_None._")
        lines.append("")

        lines.extend(["### Scripts", ""])
        if scripts:
            lines.extend(["| Script | Entity |", "| --- | --- |"])
            for entry in scripts:
                path = ctx.script_paths.get(entry.entity_id)
                label = (
                    _link(self._entity_name(entry), f"../{path}")
                    if path
                    else _cell(self._entity_name(entry))
                )
                lines.append(f"| {label} | {_code(entry.entity_id)} |")
        else:
            lines.append("_None._")
        lines.append("")

        lines.extend(["### Helpers", ""])
        if helpers:
            lines.extend(
                ["| Helper | Entity | Type |", "| --- | --- | --- |"]
            )
            for entry in helpers:
                lines.append(
                    "| "
                    + " | ".join(
                        (
                            _cell(self._entity_name(entry)),
                            _code(entry.entity_id),
                            _cell(
                                entry.domain.replace("_", " ").title()
                            ),
                        )
                    )
                    + " |"
                )
        else:
            lines.append("_None._")

        record = {
            "id": plan.area_id,
            "name": plan.title,
            "path": plan.rel_path,
            "summary": summary or None,
            "devices": [device.id for device in members],
            "integrations": sorted(groups),
            "automations": [entry.entity_id for entry in automations],
            "scripts": [entry.entity_id for entry in scripts],
            "helpers": [entry.entity_id for entry in helpers],
        }
        return "\n".join(lines), record

    # -------------------------------------------------------- automations etc.

    def _automations_body(self, automations: list[Any]) -> str:
        lines = [f"**Automations:** {len(automations)}", ""]
        if not automations:
            lines.append("_No automations are defined._")
            return "\n".join(lines)

        lines.extend(
            [
                "| Automation | Entity | ID | Mode | Last triggered | Status |",
                "| --- | --- | --- | --- | --- | --- |",
            ]
        )
        for entry in automations:
            record = self._automation_record(entry)
            path = self._context.automation_paths.get(entry.entity_id)
            name = _link(record["name"], path) if path else _cell(record["name"])
            lines.append(
                "| "
                + " | ".join(
                    (
                        name,
                        _code(record["entity_id"]),
                        _code(record["id"]),
                        _cell(record["mode"]),
                        _cell(record["last_triggered"]),
                        _cell(record["status"]),
                    )
                )
                + " |"
            )
        return "\n".join(lines)

    def _orphans_body(
        self, orphans: list[Any], area_names: dict[str, str]
    ) -> str:
        lines = [
            "Entities that are enabled but not attached to a device. They are",
            "listed here because no device page could own them.",
            "",
            f"**Entities:** {len(orphans)}",
            "",
        ]
        if not orphans:
            lines.append("_None._")
            return "\n".join(lines)

        lines.extend(
            [
                "| Entity | Name | Class | Unit | Area |",
                "| --- | --- | --- | --- | --- |",
            ]
        )
        for entry in orphans:
            device_class = (
                getattr(entry, "device_class", None)
                or getattr(entry, "original_device_class", None)
            )
            unit = getattr(entry, "unit_of_measurement", None)
            lines.append(
                "| "
                + " | ".join(
                    (
                        _code(entry.entity_id),
                        _cell(self._entity_name(entry)),
                        _cell(device_class),
                        _cell(unit),
                        _cell(area_names.get(entry.area_id or "", "—")),
                    )
                )
                + " |"
            )
        return "\n".join(lines)

    # ------------------------------------------------------------- index page

    def _integration_body(
        self,
        plan: PagePlan,
        data: dict[str, Any],
        result: GenerationResult,
    ) -> tuple[str, dict[str, Any]]:
        ctx = self._context
        domain = plan.integration_domain
        meta = ctx.integration_meta.get(domain or "")
        if meta is None:
            return "_Integration no longer exists._", {}

        summary = str(data.get("summary") or "").strip()
        members = [
            device
            for device in ctx.devices
            if ctx.device_domains.get(device.id) == domain
        ]

        lines = [summary or "_No summary yet._", ""]
        lines.extend(["| Field | Value |", "| --- | --- |"])
        lines.append(f"| **Domain** | {_code(domain)} |")
        if meta.get("docs"):
            lines.append(
                f"| **Documentation** | {_link(meta['name'], meta['docs'])} |"
            )
        if meta.get("issues"):
            lines.append(
                f"| **Issues / repository** | "
                f"{_link('Issue tracker', meta['issues'])} |"
            )
        if meta.get("version"):
            lines.append(f"| **Version** | {_code(meta['version'])} |")
        lines.append(f"| **Devices** | {len(members)} |")
        lines.append(f"| **Config entries** | {meta.get('entries', 0)} |")
        lines.append("")

        area_counts: dict[str, int] = {}
        for device in members:
            area_id = self._device_area_id(device) or "unassigned"
            area_counts[area_id] = area_counts.get(area_id, 0) + 1
        lines.append("### Areas")
        lines.append("")
        if area_counts:
            lines.extend(["| Area | Devices |", "| --- | --- |"])
            for area_id in sorted(
                area_counts,
                key=lambda item: ctx.area_names.get(item, "Unassigned").lower(),
            ):
                name = ctx.area_names.get(area_id, "Unassigned")
                path = ctx.area_paths.get(area_id)
                label = _link(name, f"../{path}") if path else _cell(name)
                lines.append(f"| {label} | {area_counts[area_id]} |")
        else:
            lines.append("_No devices are assigned to this integration._")
        lines.append("")

        lines.append("### Devices")
        lines.append("")
        if members:
            lines.extend(
                [
                    "| Device | Manufacturer | Model | Area |",
                    "| --- | --- | --- | --- |",
                ]
            )
            for device in sorted(
                members, key=lambda item: self._device_name(item).lower()
            ):
                path = ctx.device_paths.get(device.id)
                label = (
                    _link(self._device_name(device), f"../{path}")
                    if path
                    else _cell(self._device_name(device))
                )
                area = ctx.area_names.get(
                    self._device_area_id(device) or "", "Unassigned"
                )
                lines.append(
                    "| "
                    + " | ".join(
                        (
                            label,
                            _cell(device.manufacturer),
                            _cell(device.model),
                            _cell(area),
                        )
                    )
                    + " |"
                )
        else:
            lines.append("_No devices are assigned to this integration._")
        lines.append("")

        docs = self._doc_rows(data.get("docs"))
        if docs:
            lines.extend(["### References", ""])
            lines.extend(docs)
            lines.append("")

        record = {
            "domain": domain,
            "name": meta["name"],
            "path": plan.rel_path,
            "summary": summary or None,
            "docs": meta.get("docs"),
            "issues": meta.get("issues"),
            "version": meta.get("version"),
            "entries": meta.get("entries", 0),
            "devices": len(members),
            "device_ids": [device.id for device in members],
        }
        return "\n".join(lines), record

    def _integrations_index_body(self, records: list[dict[str, Any]]) -> str:
        lines = [
            "Every integration with a configuration entry, and the devices it",
            "owns.",
            "",
            "| Integration | Domain | Version | Devices | Documentation |",
            "| --- | --- | --- | --- | --- |",
        ]
        for record in sorted(records, key=lambda item: item["name"].lower()):
            label = _link(record["name"], Path(record["path"]).name)
            docs = (
                f"[Documentation]({record['docs']})"
                if record.get("docs")
                else "—"
            )
            lines.append(
                f"| {label} | {_code(record['domain'])} | "
                f"{_code(record.get('version'))} | {record['devices']} | {docs} |"
            )
        return "\n".join(lines)

    def _component_body(
        self, record: dict[str, Any], result: GenerationResult
    ) -> str:
        lines = [record.get("summary") or "_No summary yet._", ""]
        lines.extend(["| Field | Value |", "| --- | --- |"])
        if record.get("type"):
            lines.append(f"| **Type** | {_cell(record['type'])} |")
        controller_link = _link(
            record["controller_name"], f"../{record['controller_path']}"
        )
        lines.append(f"| **Controller** | {controller_link} |")
        lines.append("")

        lines.extend(["### Specification", ""])
        specs = record.get("specs") or {}
        if specs:
            lines.extend(["| Item | Value |", "| --- | --- |"])
            for key, value in specs.items():
                lines.append(f"| {_cell(key)} | {_cell(value)} |")
        else:
            lines.append("_No specification recorded yet._")
        lines.append("")

        lines.extend(["### Manuals and references", ""])
        manuals = record.get("manuals") or []
        docs = record.get("docs") or []
        if manuals:
            lines.extend(["| Document | Open |", "| --- | --- |"])
            for manual in manuals:
                title = manual.get("title") or "Manual"
                label = (
                    _link(title, manual["url"])
                    if manual.get("url")
                    else _cell(title)
                )
                detail = (
                    f"`{manual['file']}`"
                    if manual.get("exists")
                    else f"missing: `{manual.get('file')}`"
                )
                lines.append(f"| {label} | {detail} |")
        for doc in docs:
            if doc.get("url"):
                lines.append(
                    f"- {_link(doc.get('title') or doc['url'], doc['url'])}"
                )
        if not manuals and not docs:
            lines.append("_No manual or reference recorded yet._")

        return "\n".join(lines)

    def _components_index_body(self, records: list[dict[str, Any]]) -> str:
        lines = [
            "# All components",
            "",
            "Hardware that Home Assistant does not know about, listed under the",
            "device that controls it.",
            "",
            "| Component | Type | Controller | Manual |",
            "| --- | --- | --- | --- |",
        ]
        for record in sorted(records, key=lambda item: item["name"].lower()):
            label = _link(record["name"], Path(record["path"]).name)
            controller = _link(
                record["controller_name"], f"../{record['controller_path']}"
            )
            manual = "yes" if record.get("manuals") else "—"
            lines.append(
                f"| {label} | {_cell(record.get('type'))} | "
                f"{controller} | {manual} |"
            )
        if not records:
            lines.append("| _None_ | — | — | — |")
        return "\n".join(lines)

    def _areas_index_body(self, records: list[dict[str, Any]]) -> str:
        lines = [
            "| Area | Devices | Integrations |",
            "| --- | --- | --- |",
        ]
        for record in sorted(records, key=lambda item: item["name"].lower()):
            label = _link(record["name"], Path(record["path"]).name)
            lines.append(
                f"| {label} | {len(record['devices'])} | "
                f"{len(record['integrations'])} |"
            )
        return "\n".join(lines)

    def _devices_index_body(self, records: list[dict[str, Any]]) -> str:
        lines = [
            "Every device, with its integration and area.",
            "",
            "| Device | Integration | Area | Model |",
            "| --- | --- | --- | --- |",
        ]
        for record in sorted(
            records, key=lambda item: (item["name"].lower())
        ):
            label = _link(record["name"], Path(record["path"]).name)
            integration = (record.get("integration") or {}).get("name")
            lines.append(
                "| "
                + " | ".join(
                    (
                        label,
                        _cell(integration),
                        _cell(record.get("area") or "Unassigned"),
                        _cell(record.get("model")),
                    )
                )
                + " |"
            )
        return "\n".join(lines)

    def _index_body(self, index: dict[str, Any]) -> str:
        counts = index["counts"]
        missing_summary = sum(1 for d in index["devices"] if not d["summary"])
        missing_manual = sum(1 for d in index["devices"] if not d["manuals"])

        lines = [
            "This folder is generated from the live Home Assistant registries by",
            "the `ha_documentor` integration. It records what the house contains,",
            "what each device is for, its specification, and where its manual is.",
            "Agents should treat it as the reference instead of guessing.",
            "",
            "## What is here",
            "",
            "| Path | Contents |",
            "| --- | --- |",
            "| `devices/` | One page per device: knowledge, spec, manuals, entities |",
            "| `integrations/` | One page per integration, with its devices |",
            "| `areas/` | One page per area: which devices live there |",
            "| `automations.md` | Every automation |",
            "| `unassigned-entities.md` | Enabled entities with no device |",
            "| `index.json` | The same knowledge as data, for agents |",
            "",
            "## Totals",
            "",
            f"- Devices: **{counts['devices']}**",
            f"- Areas: **{counts['areas']}**",
            f"- Integrations: **{counts['integrations']}**",
            f"- Components: **{counts['components']}**",
            f"- Device types: **{counts['types']}**",
            f"- Automations: **{counts['automations']}**",
            f"- Scripts: **{counts['scripts']}**",
            f"- Helpers: **{counts['helpers']}**",
            f"- Entities: **{counts['entities']}**",
            f"- Unassigned entities: **{counts['orphans']}**",
            f"- Devices without a summary: **{missing_summary}**",
            f"- Devices without a manual: **{missing_manual}**",
            "",
            "## Adding knowledge",
            "",
            "Each device and area page opens with a YAML block. Edit it, not the",
            "generated tables:",
            "",
            "```yaml",
            "kind: physical",
            "summary: What it is and what it controls.",
            "specs:",
            "  Capacity: 200 L",
            "manuals:",
            "  - title: Installation manual",
            "    file: /media/manuals/example.pdf",
            "docs:",
            "  - title: Product page",
            "    url: https://example.com",
            "related:",
            "  - device_id: \"<device id>\"",
            "    note: What the relationship is",
            "```",
            "",
            "Manuals are PDFs under `/media/` and are linked through Home",
            "Assistant's media view, so login still applies.",
            "",
            "## Editing rules",
            "",
            "Only the region marked `ha_documentor:begin generated` is replaced.",
            "Everything else, including the whole YAML block and Notes, is yours.",
            "A page with broken markers or broken YAML is reported and left alone.",
            "",
            "## Decisions",
            "",
            "Durable decisions are not copied here. They live in the OpenCode",
            "add-on's decision notes, read with `recall_decisions`.",
            "",
            "## Browse",
            "",
            "| View | Shows |",
            "| --- | --- |",
            "| [Areas](areas/index.md) | Rooms, with their integrations and devices |",
            "| [Integrations](integrations/index.md) | Installed integrations and their devices |",
            "| [Device types](types/index.md) | Devices grouped by the entities they expose |",
            "| [Devices](devices/index.md) | Every device with its integration and area |",
            "| [Automations](automations.md) | Every automation, with last triggered |",
            "| [Scripts](scripts.md) | Every script, with last triggered |",
            "| [Helpers](helpers/index.md) | Input helpers grouped by type |",
            "| [Components](components/index.md) | Hardware with no HA device, under its controller |",
            "",
            "## Areas",
            "",
            "| Area | Devices |",
            "| --- | --- |",
        ]
        for area in index["areas"]:
            lines.append(
                f"| {_link(area['name'], area['path'])} | "
                f"{len(area['devices'])} |"
            )

        lines.extend(
            [
                "",
                "## Devices",
                "",
                "Grouped by integration: "
                "[Integrations](integrations/index.md).",
                "",
                "| Device | Integration | Manufacturer | Area | Model | Manual |",
                "| --- | --- | --- | --- | --- | --- |",
            ]
        )
        ordered = sorted(
            index["devices"],
            key=lambda item: (
                ((item.get("integration") or {}).get("name") or "").lower(),
                (item.get("manufacturer") or "").lower(),
                item["name"].lower(),
            ),
        )
        for device in ordered:
            manual = "yes" if device["manuals"] else "—"
            lines.append(
                "| "
                + " | ".join(
                    (
                        _link(device["name"], device["path"]),
                        _cell((device.get("integration") or {}).get("name")),
                        _cell(device.get("manufacturer")),
                        _cell(device.get("area") or "Unassigned"),
                        _cell(device.get("model")),
                        manual,
                    )
                )
                + " |"
            )
        lines.extend(["", f"Network identifiers: {'included' if self.include_network else 'hidden'}."])
        return "\n".join(lines)

    # ------------------------------------------------------------------ write

    def _write(
        self,
        pages: list[tuple[PagePlan, str, str]],
        index: dict[str, Any],
        result: GenerationResult,
    ) -> GenerationResult:
        try:
            self.output_dir.mkdir(parents=True, exist_ok=True)
        except OSError as err:
            result.errors.append(f"cannot create {self.output_dir}: {err}")
            return result

        for plan, front_matter, body in pages:
            path = self.output_dir / plan.rel_path
            try:
                path.parent.mkdir(parents=True, exist_ok=True)
                if not path.exists():
                    text = self._scaffold(plan, front_matter, body)
                    _atomic_write(path, text)
                    result.pages_written += 1
                    if plan.kind != "automations":
                        result.content_changes += 1
                    merged = text
                else:
                    existing = path.read_text(encoding="utf-8")
                    original = existing
                    if plan.kind == "index" and existing.startswith(
                        "# House documentation\n"
                    ):
                        existing = existing.replace(
                            "# House documentation\n", "# Overview\n", 1
                        )
                    if plan.kind == "integrations-index" and existing.startswith(
                        "# Integrations\n"
                    ):
                        existing = existing.replace(
                            "# Integrations\n", "# All integrations\n", 1
                        )

                    if plan.has_front_matter:
                        raw, _ = split_front_matter(existing)
                        if raw is None and existing.startswith("---"):
                            result.conflicts.append(
                                f"{plan.rel_path} (unterminated front matter)"
                            )
                            continue
                        if raw is None:
                            existing = front_matter + "\n" + existing
                    merged = _replace_region(existing, REGION_GENERATED, body)
                    if merged is None:
                        result.conflicts.append(
                            f"{plan.rel_path} (missing generated markers)"
                        )
                        _LOGGER.warning(
                            "HA Documentor left %s untouched: its %s markers "
                            "are missing or duplicated",
                            plan.rel_path,
                            REGION_GENERATED,
                        )
                        continue
                    if merged == original:
                        result.pages_unchanged += 1
                    else:
                        _atomic_write(path, merged)
                        result.pages_updated += 1
                        if plan.kind != "automations":
                            result.content_changes += 1
            except OSError as err:
                result.errors.append(f"{plan.rel_path}: {err}")

        legacy_grouped = self.output_dir / "devices-by-integration.md"
        if legacy_grouped.is_file():
            try:
                legacy_grouped.unlink()
            except OSError as err:
                result.warnings.append(
                    f"could not remove devices-by-integration.md: {err}"
                )

        legacy = self.output_dir / _LEGACY_INDEX
        if legacy.is_file():
            try:
                if _begin(REGION_GENERATED) in legacy.read_text(encoding="utf-8"):
                    legacy.unlink()
                    _LOGGER.info("Removed legacy %s; the home page is index.md", _LEGACY_INDEX)
            except OSError as err:
                result.warnings.append(f"could not remove {_LEGACY_INDEX}: {err}")

        theme_sync = self.output_dir / _THEME_SYNC_FILE
        try:
            if (
                not theme_sync.exists()
                or theme_sync.read_text(encoding="utf-8") != _THEME_SYNC_JS
            ):
                _atomic_write(theme_sync, _THEME_SYNC_JS)
        except OSError as err:
            result.warnings.append(f"could not write {_THEME_SYNC_FILE}: {err}")

        legacy_mkdocs = self.output_dir / _LEGACY_MKDOCS
        if legacy_mkdocs.is_file():
            try:
                if "site_name: House documentation" in legacy_mkdocs.read_text(
                    encoding="utf-8"
                ):
                    legacy_mkdocs.unlink()
            except OSError as err:
                result.warnings.append(f"could not remove legacy mkdocs.yml: {err}")

        config_path = (
            self.output_dir.parent / f"{self.output_dir.name}{_MKDOCS_SUFFIX}"
        )
        if not config_path.exists():
            try:
                _atomic_write(
                    config_path,
                    _MKDOCS_TEMPLATE.format(
                        docs_dir_name=self.output_dir.name,
                        site_dir_name=f"{self.output_dir.name}_site",
                    ),
                )
            except OSError as err:
                result.warnings.append(f"could not write {config_path.name}: {err}")

        if config_path.exists():
            try:
                config_text = config_path.read_text(encoding="utf-8")
                site_title = self._site_title()
                updated = re.sub(
                    r"^site_name:.*$",
                    f"site_name: {json.dumps(site_title)}",
                    config_text,
                    count=1,
                    flags=re.M,
                )
                if updated != config_text:
                    _atomic_write(config_path, updated)
            except OSError as err:
                result.warnings.append(f"could not update site_name: {err}")

        try:
            _atomic_write(
                self.output_dir.parent / "ha_documentor_build.json",
                json.dumps(
                    {
                        "config": config_path.name,
                        "docs": self.output_dir.name,
                        "site": f"{self.output_dir.name}_site",
                        "versions": f"{self.output_dir.name}_versions",
                    },
                    indent=2,
                )
                + "\n",
            )
        except OSError as err:
            result.warnings.append(f"could not write build pointer: {err}")

        try:
            (self.output_dir / "components").mkdir(parents=True, exist_ok=True)
            _atomic_write(
                self.output_dir / "components" / "index.md",
                self._components_index_body(index.get("components", [])),
            )
        except OSError as err:
            result.warnings.append(f"could not write components index: {err}")

        try:
            print_md = self._print_document(pages)
            _atomic_write(self.output_dir / "print.md", print_md)
        except OSError as err:
            result.warnings.append(f"could not write print.md: {err}")

        previous = self._read_previous_index()
        index["versioning"] = self.enable_versions
        version = previous.get("version") or "1.0.0"

        if self.enable_versions:
            structural = index["structure"]["hash"] != (
                previous.get("structure", {}) or {}
            ).get("hash")
            content = result.content_changes > 0
            version = self._next_version(previous, structural, content)
            index["version"] = version
            index["previous_version"] = previous.get("version")
            index["change"] = self._change_summary(
                previous, index, structural, content
            )
        else:
            index["version"] = version
            index["change"] = "versioning disabled"

        try:
            _atomic_write(
                self.output_dir / _INDEX_FILE,
                json.dumps(index, indent=2, ensure_ascii=False) + "\n",
            )
        except OSError as err:
            result.errors.append(f"{_INDEX_FILE}: {err}")
        else:
            if self.enable_versions:
                try:
                    if version != previous.get("version"):
                        manifest = self._snapshot(version, index)
                    else:
                        manifest = self._read_manifest()
                    _atomic_write(
                        self.output_dir / "versions.md",
                        self._versions_document(manifest),
                    )
                except OSError as err:
                    result.warnings.append(
                        f"could not archive {version}: {err}"
                    )
            else:
                stale = self.output_dir / "versions.md"
                try:
                    if stale.exists():
                        stale.unlink()
                except OSError as err:
                    result.warnings.append(
                        f"could not remove versions.md: {err}"
                    )

        try:
            self._prune_stale(pages, result)
        except OSError as err:
            result.warnings.append(f"could not prune stale pages: {err}")

        return result

    def _prune_stale(
        self,
        pages: list[tuple[PagePlan, str, str]],
        result: GenerationResult,
    ) -> None:
        """Remove generated pages whose device, area or automation is gone.

        A page that carries authored knowledge is kept and reported, never
        deleted. Every removal is recoverable from the version archives.
        """
        planned = {plan.rel_path for plan, _, _ in pages}
        planned.add("components/index.md")
        for folder in ("devices", "areas", "automations", "integrations"):
            directory = self.output_dir / folder
            if not directory.is_dir():
                continue
            for path in sorted(directory.glob("*.md")):
                rel_path = f"{folder}/{path.name}"
                if rel_path in planned:
                    continue
                try:
                    text = path.read_text(encoding="utf-8")
                except OSError:
                    continue
                if _begin(REGION_GENERATED) not in text:
                    result.warnings.append(
                        f"stale page kept (not a generated page): {rel_path}"
                    )
                    continue
                if self._has_authored_content(text):
                    result.warnings.append(
                        f"stale page kept (has authored content): {rel_path}"
                    )
                    continue
                path.unlink(missing_ok=True)
                result.pages_pruned += 1
                _LOGGER.info("Pruned stale page %s", rel_path)

    @staticmethod
    def _has_authored_content(text: str) -> bool:
        raw, body = split_front_matter(text)
        try:
            data = parse_front_matter(raw)
        except ValueError:
            return True
        for key in ("summary", "specs", "manuals", "docs", "related", "controls"):
            if data.get(key):
                return True
        notes = region_body(body, REGION_NOTES)
        return bool(notes and notes.strip())

    def _structure_hash(self) -> str:
        """Fingerprint the registry structure, ignoring live values."""
        ctx = self._context
        items: list[str] = []
        for device in ctx.devices:
            items.append(
                f"device|{device.id}|{self._device_name(device)}|"
                f"{self._device_area_id(device) or ''}"
            )
        for area_id, name in ctx.area_names.items():
            items.append(f"area|{area_id}|{name}")
        for device_id, entries in ctx.by_device.items():
            for entry in entries:
                items.append(f"entity|{entry.entity_id}|{device_id}")
        for entry in ctx.orphans:
            items.append(f"entity|{entry.entity_id}|")
        for entry in ctx.automations:
            items.append(
                f"automation|{entry.entity_id}|{getattr(entry, 'unique_id', '') or ''}"
                f"|{self._entity_name(entry)}"
            )
        for entry in ctx.scripts:
            items.append(f"script|{entry.entity_id}|{self._entity_name(entry)}")
        for domain, entries in ctx.helpers.items():
            for entry in entries:
                items.append(f"helper|{domain}|{entry.entity_id}")
        for domain, meta in ctx.integration_meta.items():
            items.append(f"integration|{domain}|{meta.get('entries', 0)}")
        return hashlib.sha256("\n".join(sorted(items)).encode("utf-8")).hexdigest()[:16]

    def _versions_dir(self) -> Path:
        return self.output_dir.parent / f"{self.output_dir.name}{_VERSIONS_SUFFIX}"

    def _read_previous_index(self) -> dict[str, Any]:
        path = self.output_dir / _INDEX_FILE
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def _read_manifest(self) -> dict[str, Any]:
        path = self._versions_dir() / "manifest.json"
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {"current": None, "versions": []}
        if not isinstance(data, dict):
            return {"current": None, "versions": []}
        data.setdefault("versions", [])
        return data

    @staticmethod
    def _next_version(
        previous: dict[str, Any], structural: bool, content: bool
    ) -> str:
        old = str(previous.get("version") or "0.0.0")
        try:
            major, minor, patch = (int(part) for part in old.split("."))
        except ValueError:
            major = minor = patch = 0
        if major == 0:
            return "1.0.0"
        if structural:
            return f"{major}.{minor + 1}.0"
        if content:
            return f"{major}.{minor}.{patch + 1}"
        return old

    def _change_summary(
        self,
        previous: dict[str, Any],
        index: dict[str, Any],
        structural: bool,
        content: bool,
    ) -> str:
        if not previous:
            return "initial version"
        if not structural:
            return "content updated" if content else "no change"
        parts: list[str] = []
        old_counts = previous.get("counts", {}) or {}
        new_counts = index.get("counts", {})
        for key in ("devices", "areas", "entities", "automations"):
            before = old_counts.get(key, 0)
            after = new_counts.get(key, 0)
            if after != before:
                diff = after - before
                parts.append(f"{key} {'+' if diff > 0 else ''}{diff}")
        return ", ".join(parts) if parts else "structure changed"

    def _snapshot(self, version: str, index: dict[str, Any]) -> dict[str, Any]:
        versions_dir = self._versions_dir()
        versions_dir.mkdir(parents=True, exist_ok=True)
        archive = versions_dir / f"{version}.tar.gz"
        with tarfile.open(archive, "w:gz") as tar:
            for path in sorted(self.output_dir.rglob("*")):
                if path.is_file() and not path.name.endswith(".tmp"):
                    tar.add(path, arcname=str(path.relative_to(self.output_dir)))

        manifest = self._read_manifest()
        entry = {
            "version": version,
            "created_at": index.get("generated_at"),
            "counts": index.get("counts", {}),
            "change": index.get("change"),
            "archive": archive.name,
            "size": archive.stat().st_size,
        }
        versions = [
            item
            for item in manifest.get("versions", [])
            if item.get("version") != version
        ]
        versions.insert(0, entry)
        manifest = {"current": version, "versions": versions}
        _atomic_write(
            versions_dir / "manifest.json",
            json.dumps(manifest, indent=2, ensure_ascii=False) + "\n",
        )
        return manifest

    def _versions_document(self, manifest: dict[str, Any]) -> str:
        lines = [
            "# Versions",
            "",
            "Each version archives the documentation at that point. Download an",
            "archive to inspect or restore it by hand; nothing is restored",
            "automatically.",
            "",
            "| Version | Created | Devices | Areas | Entities | Automations | Change | Archive |",
            "| --- | --- | --- | --- | --- | --- | --- | --- |",
        ]
        for entry in manifest.get("versions", []):
            counts = entry.get("counts", {}) or {}
            created = str(entry.get("created_at") or "")[:19].replace("T", " ")
            archive = entry.get("archive")
            link = (
                f"[{archive}](/ha_documentor_site/{_VERSIONS_URL}/{archive})"
                if archive
                else "—"
            )
            lines.append(
                f"| {entry.get('version', '')} | {created} | "
                f"{counts.get('devices', '')} | {counts.get('areas', '')} | "
                f"{counts.get('entities', '')} | {counts.get('automations', '')} | "
                f"{_cell(entry.get('change'))} | {link} |"
            )
        return "\n".join(lines) + "\n"

    def _site_title(self) -> str:
        """The name set in Home Assistant, then the Supervisor host name."""
        base = "Home Assistant documentation"
        host = self._host_name()
        return f"{base} - {host}" if host else base

    def _host_name(self) -> str | None:
        """Read the host name from the Supervisor, when available."""
        try:
            from homeassistant.components.hassio import get_host_info
            from homeassistant.components.hassio.exceptions import (
                HassioNotReadyError,
            )
        except ImportError:
            return None
        try:
            info = get_host_info(self.hass)
        except HassioNotReadyError:
            return None
        except Exception:  # noqa: BLE001 - never let docs generation fail
            return None
        host = info.get("hostname") if isinstance(info, dict) else None
        return str(host) if host else None

    def _print_document(
        self, pages: list[tuple[PagePlan, str, str]]
    ) -> str:
        """One page containing every document, for printing to PDF."""
        order: list[str] = [
            plan.rel_path for plan, _, _ in pages if plan.kind == "index"
        ]
        for prefix in ("areas/", "devices/"):
            order.extend(
                plan.rel_path
                for plan, _, _ in pages
                if plan.rel_path.startswith(prefix)
            )
        order.extend(
            plan.rel_path
            for plan, _, _ in pages
            if plan.kind in (
                "integration",
                "automation",
                "script",
                "helper",
                "component",
            )
        )
        order.extend(
            plan.rel_path
            for plan, _, _ in pages
            if plan.kind in ("automations", "orphans")
        )

        title = self._site_title()
        chunks = [
            "---",
            "search:",
            "  exclude: true",
            "---",
            f"# {title}",
            "",
            "_Complete documentation, combined for printing._",
            "",
        ]
        for rel_path in order:
            path = self.output_dir / rel_path
            try:
                text = path.read_text(encoding="utf-8")
            except OSError:
                continue
            _, content = split_front_matter(text)
            content = self._rebase_links(
                content, str(Path(rel_path).parent)
            )
            chunks.extend([content.strip(), "", "---", ""])
        return "\n".join(chunks)

    @staticmethod
    def _rebase_links(text: str, page_dir: str) -> str:
        """Make a page's relative links valid from the root, for print.md."""
        def replace(match: re.Match[str]) -> str:
            target = match.group(1)
            if not target or target.startswith(
                ("http://", "https://", "mailto:", "tel:", "/", "#")
            ):
                return match.group(0)
            path, _, anchor = target.partition("#")
            if not path or not path.endswith(".md"):
                return match.group(0)
            rebased = os.path.normpath(os.path.join(page_dir, path))
            rebased = rebased.replace(os.sep, "/")
            if anchor:
                rebased = f"{rebased}#{anchor}"
            return f"]({rebased})"

        return re.sub(r"\]\(([^)\s]+)\)", replace, text)

    @staticmethod
    def _scaffold(plan: PagePlan, front_matter: str, body: str) -> str:
        lines: list[str] = []
        if front_matter:
            lines.append(front_matter.rstrip("\n"))
            lines.append("")
        lines.append(f"# {plan.title}")
        lines.append("")
        lines.extend(["## Details", "", _block(REGION_GENERATED, body), ""])
        lines.extend(["## Notes", "", _block(REGION_NOTES, ""), ""])
        return "\n".join(lines)

    # ----------------------------------------------------------------- helpers

    def _find_device(self, device_id: str | None):
        if device_id is None:
            return None
        return self._devices.async_get(device_id)

    def _device_name(self, device: Any) -> str:
        return (
            device.name_by_user
            or device.name
            or device.model
            or device.manufacturer
            or "Unnamed device"
        )

    def _derived_kind(self, device: Any, entry: Any) -> str:
        if entry is not None and entry.domain == "hassio":
            return "app"
        if getattr(device, "entry_type", None) == dr.DeviceEntryType.SERVICE:
            return "service"
        if entry is not None and entry.domain == DOMAIN:
            return "service"
        return "physical"

    def _device_area_id(self, device: Any) -> str | None:
        """Device area, falling back to the area most of its entities use."""
        if device.area_id:
            return device.area_id
        counts: dict[str, int] = {}
        for entry in self._context.by_device.get(device.id, []):
            if entry.area_id:
                counts[entry.area_id] = counts.get(entry.area_id, 0) + 1
        if not counts:
            return None
        return max(counts, key=counts.get)

    def _entity_name(self, entry: Any) -> str:
        return entry.name or entry.original_name or entry.entity_id

    def _entity_state(self, entity_id: str) -> str | None:
        state = self.hass.states.get(entity_id)
        return state.state if state else None

    def _network_rows(self, device: Any) -> list[tuple[str, str]]:
        macs = [
            connection[1]
            for connection in device.connections
            if len(connection) >= 2
            and connection[0] == dr.CONNECTION_NETWORK_MAC
        ]
        url = device.configuration_url or ""
        host = urlparse(url).hostname if url else None

        if not macs and not host:
            return []
        if not self.include_network:
            return [
                (
                    "Network",
                    "Hidden — enable “Include IP and MAC addresses” in the "
                    "integration options",
                )
            ]

        rows: list[tuple[str, str]] = []
        for mac in sorted(macs):
            rows.append(("MAC", _code(mac)))
        if host:
            rows.append(("IP / host", _code(host)))
        return rows

    def _automation_record(self, entry: Any) -> dict[str, Any]:
        state = self.hass.states.get(entry.entity_id)
        attributes = state.attributes if state else {}
        last = attributes.get("last_triggered")
        if isinstance(last, datetime):
            days = (dt_util.utcnow() - last).days
            last_text = dt_util.as_local(last).strftime("%Y-%m-%d")
            if days > 90:
                status = "Stale"
            elif days > 30:
                status = "Aging"
            else:
                status = "Active"
        else:
            days = None
            last_text = "Never"
            status = "Never run"
        return {
            "entity_id": entry.entity_id,
            "name": attributes.get("friendly_name") or self._entity_name(entry),
            "id": attributes.get("id") or entry.unique_id,
            "mode": attributes.get("mode"),
            "last_triggered": last_text,
            "days_since": days,
            "status": status,
        }

    @staticmethod
    def _unique_slug(base: str, used: set[str]) -> str:
        slug = base
        counter = 2
        while slug in used:
            slug = f"{base}-{counter}"
            counter += 1
        used.add(slug)
        return slug


def _atomic_write(path: Path, content: str) -> None:
    temp = path.with_name(path.name + ".tmp")
    temp.write_text(content, encoding="utf-8")
    os.replace(temp, path)

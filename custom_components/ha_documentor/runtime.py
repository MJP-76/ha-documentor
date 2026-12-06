"""Runtime state for HA Documentor: options, statistics and file access."""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.storage import Store

from .const import (
    CONF_ENABLE_VERSIONS,
    CONF_INCLUDE_NETWORK,
    CONF_OUTPUT_DIR,
    DEFAULT_ENABLE_VERSIONS,
    DEFAULT_INCLUDE_NETWORK,
    DEFAULT_OUTPUT_DIR,
    DOMAIN,
    SIGNAL_UPDATED,
    STORAGE_VERSION,
)
from .generator import DocumentorGenerator, GenerationResult

_LOGGER = logging.getLogger(__name__)

_MAX_READ_BYTES = 2 * 1024 * 1024
_READABLE_SUFFIXES = {".md", ".json"}


class DocumentorRuntime:
    """Holds the configuration entry's state for the life of the entry."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        self.hass = hass
        self.entry = entry
        self._store: Store[dict[str, Any]] = Store(
            hass, STORAGE_VERSION, f"{DOMAIN}.{entry.entry_id}"
        )
        self._state: dict[str, Any] = {}
        self._lock = asyncio.Lock()

    # ----------------------------------------------------------------- options

    def _option(self, key: str, default: Any) -> Any:
        if key in self.entry.options:
            return self.entry.options[key]
        return self.entry.data.get(key, default)

    @property
    def output_folder(self) -> str:
        """Folder, relative to the configuration directory."""
        return str(self._option(CONF_OUTPUT_DIR, DEFAULT_OUTPUT_DIR))

    @property
    def output_dir(self) -> Path:
        """Absolute output directory, refusing anything outside /config."""
        base = Path(self.hass.config.path()).resolve()
        candidate = (base / self.output_folder).resolve()
        if not candidate.is_relative_to(base):
            raise ValueError(
                f"output folder {self.output_folder!r} escapes the configuration "
                "directory"
            )
        return candidate

    @property
    def include_network(self) -> bool:
        """Whether IP and MAC addresses may be written."""
        return bool(self._option(CONF_INCLUDE_NETWORK, DEFAULT_INCLUDE_NETWORK))

    @property
    def versioning_enabled(self) -> bool:
        """Whether version archives are kept."""
        return bool(
            self._option(CONF_ENABLE_VERSIONS, DEFAULT_ENABLE_VERSIONS)
        )

    @property
    def site_dir(self) -> Path:
        """Where the MkDocs build output lives, beside the Markdown."""
        root = self.output_dir
        return root.parent / f"{root.name}_site"

    @property
    def versions_dir(self) -> Path:
        """Where version archives and their manifest live."""
        root = self.output_dir
        return root.parent / f"{root.name}_versions"

    # ------------------------------------------------------------------- state

    async def async_initialize(self) -> None:
        """Restore the last run's statistics from storage."""
        stored = await self._store.async_load()
        self._state = stored if isinstance(stored, dict) else {}

    @property
    def state(self) -> dict[str, Any]:
        """Last generation summary, or an empty dict before the first run."""
        return dict(self._state)

    # ----------------------------------------------------------------- generate

    async def async_generate(self) -> dict[str, Any]:
        """Run one generation and publish the result."""
        async with self._lock:
            result = await DocumentorGenerator(
                self.hass,
                self.output_dir,
                self.include_network,
                self.versioning_enabled,
            ).async_run()
            self._state = result.as_dict()
            await self._store.async_save(self._state)

        async_dispatcher_send(self.hass, SIGNAL_UPDATED)
        return self._state

    # -------------------------------------------------------------- file access

    def _resolve(self, rel_path: str) -> Path:
        """Resolve a panel-supplied path, refusing anything outside the folder."""
        if not rel_path or rel_path.startswith(("/", "\\")):
            raise ValueError("invalid path")
        root = self.output_dir.resolve()
        candidate = (root / rel_path).resolve()
        if not candidate.is_relative_to(root):
            raise ValueError("invalid path")
        if candidate.suffix.lower() not in _READABLE_SUFFIXES:
            raise ValueError("only Markdown and JSON can be read")
        return candidate

    async def async_list_files(self) -> list[dict[str, Any]]:
        """List the readable files, newest paths sorted for a stable menu."""
        return await self.hass.async_add_executor_job(self._list_files)

    def _list_files(self) -> list[dict[str, Any]]:
        root = self.output_dir
        if not root.is_dir():
            return []
        files: list[dict[str, Any]] = []
        for path in sorted(root.rglob("*")):
            if not path.is_file() or path.suffix.lower() not in _READABLE_SUFFIXES:
                continue
            stat = path.stat()
            files.append(
                {
                    "path": path.relative_to(root).as_posix(),
                    "name": path.stem.replace("-", " ").title(),
                    "size": stat.st_size,
                    "modified": stat.st_mtime,
                    "root": len(path.relative_to(root).parts) == 1,
                }
            )
        files.sort(key=lambda item: (not item["root"], item["path"]))
        return files

    async def async_read_file(self, rel_path: str) -> str:
        """Read one page for the panel."""
        path = self._resolve(rel_path)
        return await self.hass.async_add_executor_job(self._read_file, path)

    @staticmethod
    def _read_file(path: Path) -> str:
        if not path.is_file():
            raise FileNotFoundError(path.name)
        if path.stat().st_size > _MAX_READ_BYTES:
            raise ValueError("file is too large to display")
        return path.read_text(encoding="utf-8")

    # ------------------------------------------------------------------ helpers

    def describe(self, result: GenerationResult) -> str:
        """One-line summary used in logs."""
        return (
            f"{result.pages_written} written, {result.pages_updated} updated, "
            f"{result.pages_unchanged} unchanged, {len(result.conflicts)} conflicts"
        )

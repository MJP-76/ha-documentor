"""Config and options flow for HA Documentor."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import voluptuous as vol
from homeassistant import config_entries
from homeassistant.core import callback
from homeassistant.data_entry_flow import FlowResult
from homeassistant.helpers.selector import (
    BooleanSelector,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from .const import (
    CONF_ENABLE_VERSIONS,
    CONF_INCLUDE_NETWORK,
    CONF_OUTPUT_DIR,
    DEFAULT_ENABLE_VERSIONS,
    DEFAULT_INCLUDE_NETWORK,
    DEFAULT_OUTPUT_DIR,
    DOMAIN,
    NAME,
)

# Folders that must never become the docs output: served publicly, owned by
# Home Assistant, or already a Python package directory.
_RESERVED_FOLDERS = {
    "www",
    "media",
    "custom_components",
    "deps",
    "tts",
    ".storage",
    ".cloud",
    "backups",
}


def _validate_folder(value: str) -> str:
    """Normalise and check the output folder."""
    folder = value.strip()
    if folder.startswith("/"):
        raise vol.Invalid("Enter a folder relative to the configuration directory")
    folder = folder.strip("/")
    if not folder:
        raise vol.Invalid("Enter a folder name")

    parts = Path(folder).parts
    if any(part == ".." or part.startswith(".") for part in parts):
        raise vol.Invalid("Folder names cannot be hidden or contain '..'")
    if parts[0].lower() in _RESERVED_FOLDERS:
        raise vol.Invalid(f"'{parts[0]}' is reserved by Home Assistant")
    return folder


def _schema(current: dict[str, Any] | None = None) -> vol.Schema:
    current = current or {}
    return vol.Schema(
        {
            vol.Required(
                CONF_OUTPUT_DIR,
                default=current.get(CONF_OUTPUT_DIR, DEFAULT_OUTPUT_DIR),
            ): TextSelector(TextSelectorConfig(type=TextSelectorType.TEXT)),
            vol.Required(
                CONF_INCLUDE_NETWORK,
                default=current.get(
                    CONF_INCLUDE_NETWORK, DEFAULT_INCLUDE_NETWORK
                ),
            ): BooleanSelector(),
            vol.Required(
                CONF_ENABLE_VERSIONS,
                default=current.get(
                    CONF_ENABLE_VERSIONS, DEFAULT_ENABLE_VERSIONS
                ),
            ): BooleanSelector(),
        }
    )


class DocumentorConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Set up HA Documentor once."""

    VERSION = 1

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Ask where the documentation belongs."""
        if self._async_current_entries():
            return self.async_abort(reason="already_configured")

        errors: dict[str, str] = {}
        if user_input is not None:
            try:
                folder = _validate_folder(user_input[CONF_OUTPUT_DIR])
            except vol.Invalid:
                errors[CONF_OUTPUT_DIR] = "invalid_folder"
            else:
                return self.async_create_entry(
                    title=NAME,
                    data={
                        CONF_OUTPUT_DIR: folder,
                        CONF_INCLUDE_NETWORK: bool(
                            user_input[CONF_INCLUDE_NETWORK]
                        ),
                        CONF_ENABLE_VERSIONS: bool(
                            user_input[CONF_ENABLE_VERSIONS]
                        ),
                    },
                )

        return self.async_show_form(
            step_id="user",
            data_schema=_schema(user_input),
            errors=errors,
        )

    @staticmethod
    @callback
    def async_get_options_flow(
        config_entry: config_entries.ConfigEntry,
    ) -> DocumentorOptionsFlow:
        """Return the options flow."""
        return DocumentorOptionsFlow(config_entry)


class DocumentorOptionsFlow(config_entries.OptionsFlow):
    """Change the output folder or whether network addresses are written."""

    def __init__(self, config_entry: config_entries.ConfigEntry) -> None:
        self._config_entry = config_entry

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Manage the options."""
        current = dict(self._config_entry.options) or dict(self._config_entry.data)
        errors: dict[str, str] = {}

        if user_input is not None:
            try:
                folder = _validate_folder(user_input[CONF_OUTPUT_DIR])
            except vol.Invalid:
                errors[CONF_OUTPUT_DIR] = "invalid_folder"
            else:
                return self.async_create_entry(
                    title="",
                    data={
                        CONF_OUTPUT_DIR: folder,
                        CONF_INCLUDE_NETWORK: bool(
                            user_input[CONF_INCLUDE_NETWORK]
                        ),
                        CONF_ENABLE_VERSIONS: bool(
                            user_input[CONF_ENABLE_VERSIONS]
                        ),
                    },
                )

        return self.async_show_form(
            step_id="init",
            data_schema=_schema(user_input or current),
            errors=errors,
        )

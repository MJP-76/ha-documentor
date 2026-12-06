"""The HA Documentor integration.

Generates Markdown documentation from the live Home Assistant registries into a
folder inside the configuration directory, and exposes it through a sidebar
panel. The generated text is the only part that is ever rewritten; hand-written
descriptions and notes survive every run.
"""

from __future__ import annotations

import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from .const import DATA_RUNTIME, DOMAIN, PLATFORMS
from .panel import (
    async_register_panel,
    async_register_site_view,
    async_register_websocket,
    async_remove_ha_documentor_panel,
)
from .runtime import DocumentorRuntime
from .services import async_register_services, async_unregister_services
from .status import async_register_status_view

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up HA Documentor from a config entry."""
    runtime = DocumentorRuntime(hass, entry)
    await runtime.async_initialize()

    entry.runtime_data = runtime
    hass.data.setdefault(DOMAIN, {})[DATA_RUNTIME] = runtime

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    await async_register_panel(hass)
    async_register_site_view(hass)
    async_register_status_view(hass)
    async_register_websocket(hass)
    async_register_services(hass)

    entry.async_on_unload(entry.add_update_listener(_async_update_listener))

    _LOGGER.debug(
        "HA Documentor ready; writing to %s (network identifiers %s)",
        runtime.output_folder,
        "included" if runtime.include_network else "hidden",
    )
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload HA Documentor."""
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok:
        hass.data.get(DOMAIN, {}).pop(DATA_RUNTIME, None)
        async_remove_ha_documentor_panel(hass)
        async_unregister_services(hass)
        entry.runtime_data = None
    return unload_ok


async def _async_update_listener(
    hass: HomeAssistant, entry: ConfigEntry
) -> None:
    """Reload after an options change."""
    await hass.config_entries.async_reload(entry.entry_id)

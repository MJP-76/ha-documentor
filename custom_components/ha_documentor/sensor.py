"""Sensors describing the last HA Documentor run."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.util import dt as dt_util

from .const import DOMAIN, SIGNAL_UPDATED
from .runtime import DocumentorRuntime

_ATTRIBUTE_KEYS = (
    "areas_documented",
    "automations_documented",
    "entities_documented",
    "devices_without_manual",
    "pages_total",
    "conflicts",
    "warnings",
    "errors",
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the three summary sensors."""
    runtime: DocumentorRuntime = entry.runtime_data
    async_add_entities(
        [
            LastGeneratedSensor(runtime),
            DevicesDocumentedSensor(runtime),
            DevicesWithoutDescriptionSensor(runtime),
        ]
    )


class DocumentorSensor(SensorEntity):
    """Base for the sensors that read the runtime's last result."""

    _attr_has_entity_name = True
    _attr_should_poll = False
    _key: str = ""

    def __init__(self, runtime: DocumentorRuntime) -> None:
        self._runtime = runtime
        self._attr_translation_key = self._key
        self._attr_unique_id = f"{runtime.entry.entry_id}_{self._key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, runtime.entry.entry_id)},
            name="HA Documentor",
            manufacturer="HA Documentor",
            model="Documentation generator",
            entry_type=DeviceEntryType.SERVICE,
        )

    async def async_added_to_hass(self) -> None:
        """Update when a generation finishes."""
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass, SIGNAL_UPDATED, self._handle_update
            )
        )

    @callback
    def _handle_update(self) -> None:
        self.async_write_ha_state()

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Counts from the last run."""
        state = self._runtime.state
        return {key: state.get(key) for key in _ATTRIBUTE_KEYS if key in state}


class LastGeneratedSensor(DocumentorSensor):
    """When the documentation was last generated."""

    _key = "last_generated"
    _attr_device_class = SensorDeviceClass.TIMESTAMP
    _attr_icon = "mdi:clock-check-outline"

    @property
    def native_value(self) -> datetime | None:
        raw = self._runtime.state.get("generated_at")
        if not isinstance(raw, str):
            return None
        return dt_util.parse_datetime(raw)


class DevicesDocumentedSensor(DocumentorSensor):
    """How many device pages exist."""

    _key = "devices_documented"
    _attr_icon = "mdi:home-assistant"
    _attr_native_unit_of_measurement = "devices"

    @property
    def native_value(self) -> int | None:
        value = self._runtime.state.get("devices_documented")
        return value if isinstance(value, int) else None


class DevicesWithoutDescriptionSensor(DocumentorSensor):
    """Devices whose Description region is still empty."""

    _key = "devices_without_description"
    _attr_icon = "mdi:text-box-remove-outline"
    _attr_native_unit_of_measurement = "devices"

    @property
    def native_value(self) -> int | None:
        value = self._runtime.state.get("devices_without_description")
        return value if isinstance(value, int) else None

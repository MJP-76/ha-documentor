"""The ha_documentor.generate service."""

from __future__ import annotations

import logging

import voluptuous as vol
from homeassistant.core import HomeAssistant, ServiceCall, ServiceResponse, SupportsResponse
from homeassistant.exceptions import HomeAssistantError

from .const import (
    DATA_RUNTIME,
    DATA_SERVICES_REGISTERED,
    DOMAIN,
    SERVICE_DIAGNOSE,
    SERVICE_GENERATE,
)
from .runtime import DocumentorRuntime
from .status import async_status

_LOGGER = logging.getLogger(__name__)


def async_register_services(hass: HomeAssistant) -> None:
    """Register ha_documentor.generate once."""
    data = hass.data.setdefault(DOMAIN, {})
    if data.get(DATA_SERVICES_REGISTERED):
        return

    async def _async_generate(call: ServiceCall) -> ServiceResponse:
        runtime = data.get(DATA_RUNTIME)
        if not isinstance(runtime, DocumentorRuntime):
            raise HomeAssistantError("HA Documentor is not loaded")
        try:
            result = await runtime.async_generate()
        except (OSError, ValueError) as err:
            _LOGGER.exception("HA Documentor generation failed")
            raise HomeAssistantError(
                f"HA Documentor generation failed: {err}"
            ) from err
        _LOGGER.debug("HA Documentor generated: %s", result)
        return result

    async def _async_diagnose(call: ServiceCall) -> ServiceResponse:
        return await async_status(hass)

    hass.services.async_register(
        DOMAIN,
        SERVICE_DIAGNOSE,
        _async_diagnose,
        schema=vol.Schema({}),
        supports_response=SupportsResponse.ONLY,
    )
    hass.services.async_register(
        DOMAIN,
        SERVICE_GENERATE,
        _async_generate,
        schema=vol.Schema({}),
        supports_response=SupportsResponse.OPTIONAL,
    )
    data[DATA_SERVICES_REGISTERED] = True


def async_unregister_services(hass: HomeAssistant) -> None:
    """Remove the service when the last entry unloads."""
    data = hass.data.get(DOMAIN, {})
    if data.pop(DATA_SERVICES_REGISTERED, False):
        hass.services.async_remove(DOMAIN, SERVICE_GENERATE)
        hass.services.async_remove(DOMAIN, SERVICE_DIAGNOSE)

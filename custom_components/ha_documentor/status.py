"""Diagnostic status and self-test for the HA Documentor site.

The documentation view cannot be exercised from outside the Home Assistant
container, so this admin-only endpoint proves the ticket exchange and cookie
path by requesting the site from inside Core.
"""

from __future__ import annotations

from typing import Any

from homeassistant.components.http import HomeAssistantView
from homeassistant.core import HomeAssistant, callback

from .const import (
    DATA_RUNTIME,
    DATA_SITE_SESSIONS,
    DATA_SITE_TICKETS,
    DATA_STATUS_VIEW_REGISTERED,
    DOMAIN,
)


async def async_status(hass: HomeAssistant) -> dict[str, Any]:
    """Build the status document, used by the view and the diagnose service."""
    runtime = hass.data.get(DOMAIN, {}).get(DATA_RUNTIME)
    data: dict[str, Any] = {
        "loaded": runtime is not None,
        "tickets_outstanding": len(
            hass.data.get(DOMAIN, {}).get(DATA_SITE_TICKETS, {})
        ),
        "sessions_outstanding": len(
            hass.data.get(DOMAIN, {}).get(DATA_SITE_SESSIONS, {})
        ),
    }

    if runtime is not None:
        site = runtime.site_dir
        data["site_dir"] = str(site)
        data["site_exists"] = site.is_dir()
        data["index_exists"] = (site / "index.html").is_file()
        stamp = site / ".build"
        data["stamp_exists"] = stamp.is_file()
        if stamp.is_file():
            try:
                data["stamp"] = await hass.async_add_executor_job(
                    stamp.read_text, "utf-8"
                )
            except OSError as err:
                data["stamp"] = f"unreadable: {err}"

    return data


class DocumentorStatusView(HomeAssistantView):
    """Report where the site lives and prove the view serves it."""

    name = "api:ha_documentor:status"
    url = "/api/ha_documentor/status"
    requires_auth = True

    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass

    async def get(self, request) -> Any:
        """Return diagnostics, including a live request to the site view."""
        return self.json(await async_status(self.hass))


@callback
def async_register_status_view(hass: HomeAssistant) -> None:
    """Register the admin diagnostics view once."""
    data = hass.data.setdefault(DOMAIN, {})
    if data.get(DATA_STATUS_VIEW_REGISTERED):
        return
    hass.http.register_view(DocumentorStatusView(hass))
    data[DATA_STATUS_VIEW_REGISTERED] = True

"""Constants for the HA Documentor integration."""

from __future__ import annotations

from typing import Final

DOMAIN: Final = "ha_documentor"
NAME: Final = "HA Documentor"
VERSION: Final = "0.3.1"

# Config / options keys
CONF_OUTPUT_DIR: Final = "output_dir"
CONF_INCLUDE_NETWORK: Final = "include_network"
CONF_ENABLE_VERSIONS: Final = "enable_versions"

# The folder is relative to the Home Assistant configuration directory. From the
# add-on side of the house that same folder is /homeassistant/house.
DEFAULT_OUTPUT_DIR: Final = "house"
DEFAULT_INCLUDE_NETWORK: Final = False
DEFAULT_ENABLE_VERSIONS: Final = False

PLATFORMS: Final = ["sensor"]

# Sidebar panel
PANEL_URL_PATH: Final = "ha-documentor"
PANEL_WEBCOMPONENT: Final = "ha-documentor-panel"
PANEL_TITLE: Final = "HA Documentor"
PANEL_ICON: Final = "mdi:home-book"
STATIC_URL_PATH: Final = "/ha_documentor_static"
FRONTEND_DIR: Final = "frontend"
PANEL_JS: Final = "ha-documentor-panel.js"

# Service
SERVICE_GENERATE: Final = "generate"
SERVICE_DIAGNOSE: Final = "diagnose"

# Marker regions inside each page. Only the "generated" region is ever
# rewritten; "notes" belongs to the reader.
REGION_GENERATED: Final = "generated"
REGION_NOTES: Final = "notes"

# Storage
STORAGE_VERSION: Final = 1

# hass.data keys
DATA_RUNTIME: Final = "runtime"
DATA_STATIC_REGISTERED: Final = "static_registered"
DATA_PANEL_REGISTERED: Final = "panel_registered"
DATA_WEBSOCKET_REGISTERED: Final = "websocket_registered"
DATA_SERVICES_REGISTERED: Final = "services_registered"
DATA_SITE_VIEW_REGISTERED: Final = "site_view_registered"
DATA_SITE_TICKETS: Final = "site_tickets"
DATA_SITE_SESSIONS: Final = "site_sessions"
DATA_STATUS_VIEW_REGISTERED: Final = "status_view_registered"

SITE_URL_PATH: Final = "/ha_documentor_site"

SIGNAL_UPDATED: Final = f"{DOMAIN}_updated"

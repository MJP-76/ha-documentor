"""The HA Documentor sidebar panel and its websocket API."""

from __future__ import annotations

import hashlib
import logging
import secrets
import time
from pathlib import Path
from typing import Any

import voluptuous as vol
from aiohttp import web

from homeassistant.components import panel_custom, websocket_api
from homeassistant.components.frontend import async_remove_panel
from homeassistant.components.http import HomeAssistantView, StaticPathConfig
from homeassistant.core import HomeAssistant, callback

from .const import (
    DATA_PANEL_REGISTERED,
    DATA_RUNTIME,
    DATA_SITE_SESSIONS,
    DATA_SITE_TICKETS,
    DATA_SITE_VIEW_REGISTERED,
    DATA_STATIC_REGISTERED,
    DATA_WEBSOCKET_REGISTERED,
    DOMAIN,
    FRONTEND_DIR,
    PANEL_ICON,
    PANEL_JS,
    PANEL_TITLE,
    PANEL_URL_PATH,
    PANEL_WEBCOMPONENT,
    SITE_URL_PATH,
    STATIC_URL_PATH,
    VERSION,
)
from .runtime import DocumentorRuntime

_LOGGER = logging.getLogger(__name__)

_FRONTEND_PATH = Path(__file__).parent / FRONTEND_DIR
_PANEL_COPY_PREFIX = "ha-documentor-panel-"


async def _async_panel_module_url(hass: HomeAssistant) -> str:
    """Serve the panel under a content-hashed name.

    A fixed URL is cached by browsers and by any CDN in front of Home
    Assistant (Cloudflare caches .js), so an edited panel would keep running
    the old code. Hashing the content makes every edit a new URL.
    """
    source = _FRONTEND_PATH / PANEL_JS
    content = await hass.async_add_executor_job(source.read_text, "utf-8")
    digest = hashlib.sha256(content.encode("utf-8")).hexdigest()[:12]
    name = f"{_PANEL_COPY_PREFIX}{digest}.js"
    target = _FRONTEND_PATH / name

    def _sync() -> None:
        if not target.exists():
            target.write_text(content, encoding="utf-8")
        for old in _FRONTEND_PATH.glob(f"{_PANEL_COPY_PREFIX}*.js"):
            if old.name != name:
                old.unlink(missing_ok=True)

    await hass.async_add_executor_job(_sync)
    return f"{STATIC_URL_PATH}/{name}"


async def async_register_panel(hass: HomeAssistant) -> None:
    """Serve the panel script and add the sidebar entry."""
    data = hass.data.setdefault(DOMAIN, {})

    if not data.get(DATA_STATIC_REGISTERED):
        await hass.http.async_register_static_paths(
            [StaticPathConfig(STATIC_URL_PATH, str(_FRONTEND_PATH), False)]
        )
        data[DATA_STATIC_REGISTERED] = True

    if data.get(DATA_PANEL_REGISTERED):
        return

    await panel_custom.async_register_panel(
        hass,
        frontend_url_path=PANEL_URL_PATH,
        webcomponent_name=PANEL_WEBCOMPONENT,
        sidebar_title=PANEL_TITLE,
        sidebar_icon=PANEL_ICON,
        module_url=await _async_panel_module_url(hass),
        config={"version": VERSION},
        require_admin=False,
    )
    data[DATA_PANEL_REGISTERED] = True


@callback
def async_remove_ha_documentor_panel(hass: HomeAssistant) -> None:
    """Remove the sidebar entry when the entry is unloaded."""
    if hass.data.get(DOMAIN, {}).pop(DATA_PANEL_REGISTERED, False):
        async_remove_panel(hass, PANEL_URL_PATH)


class DocumentorSiteView(HomeAssistantView):
    """Serve the built MkDocs site behind a ticket-exchanged cookie.

    Home Assistant authenticates views by Authorization header or signed URL
    only; an iframe can send neither. The panel therefore asks the authenticated
    WebSocket for a single-use ticket, exchanges it here for an HttpOnly cookie
    scoped to the site path, and every later asset or navigation request carries
    that cookie.
    """

    name = "api:ha_documentor:site"
    url = f"{SITE_URL_PATH}/{{path:.*}}"
    requires_auth = False
    _COOKIE = "ha_documentor_session"
    _TICKET_TTL = 120
    _SESSION_TTL = 12 * 3600

    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass

    async def get(self, request: web.Request, path: str) -> web.StreamResponse:
        """Exchange a ticket, or serve a file to a valid session."""
        ticket = request.query.get("ticket")
        if ticket:
            if not self._consume_ticket(ticket):
                raise web.HTTPNotFound
            token = secrets.token_urlsafe(32)
            self._sessions()[token] = time.time() + self._SESSION_TTL
            response = web.HTTPFound(f"{SITE_URL_PATH}/")
            response.set_cookie(
                self._COOKIE,
                token,
                max_age=self._SESSION_TTL,
                httponly=True,
                samesite="Lax",
                secure=request.secure,
                path=SITE_URL_PATH,
            )
            return response

        if not self._valid_session(request.cookies.get(self._COOKIE)):
            # 404, never 401: Home Assistant's ban middleware treats 401 as a
            # failed login and would ban the reverse proxy's address.
            raise web.HTTPNotFound

        runtime = _runtime(self.hass)
        if runtime is None:
            raise web.HTTPNotFound

        relative = path.strip("/")
        if relative == "_status":
            return self.json({"ok": True, "site": runtime.site_dir.is_dir()})

        root = runtime.site_dir
        if relative == "_versions" or relative.startswith("_versions/"):
            root = runtime.versions_dir
            relative = relative[len("_versions") :].lstrip("/")

        try:
            target = await self.hass.async_add_executor_job(
                self._resolve, root, relative
            )
        except (OSError, ValueError):
            raise web.HTTPNotFound
        return web.FileResponse(target)

    def _store(self, name: str) -> dict[str, float]:
        data = self.hass.data.setdefault(DOMAIN, {})
        store: dict[str, float] = data.setdefault(name, {})
        return store

    def _sessions(self) -> dict[str, float]:
        return self._store(DATA_SITE_SESSIONS)

    def _consume_ticket(self, ticket: str) -> bool:
        tickets = self._store(DATA_SITE_TICKETS)
        expiry = tickets.pop(ticket, None)
        return expiry is not None and expiry > time.time()

    def _valid_session(self, token: str | None) -> bool:
        if not token:
            return False
        sessions = self._sessions()
        expiry = sessions.get(token)
        if expiry is None:
            return False
        if expiry < time.time():
            sessions.pop(token, None)
            return False
        return True

    @staticmethod
    def _resolve(root: Path, path: str) -> Path:
        base = root.resolve()
        relative = path.strip("/")
        candidate = (base / relative).resolve() if relative else base

        for attempt in (candidate, base / relative / "index.html"):
            resolved = attempt.resolve()
            if not resolved.is_relative_to(base):
                raise ValueError("path escapes the site directory")
            if resolved.is_file():
                return resolved
            if resolved.is_dir() and (resolved / "index.html").is_file():
                return resolved / "index.html"

        raise FileNotFoundError(relative)


@websocket_api.websocket_command(
    {vol.Required("type"): "ha_documentor/site_ticket"}
)
@websocket_api.async_response
async def ws_site_ticket(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Issue a single-use ticket that buys a site session cookie."""
    if _runtime(hass) is None:
        connection.send_error(msg["id"], "not_loaded", "HA Documentor is not loaded")
        return

    ticket = issue_site_ticket(hass)
    connection.send_result(
        msg["id"], {"url": f"{SITE_URL_PATH}/?ticket={ticket}"}
    )


def issue_site_ticket(hass: HomeAssistant) -> str:
    """Create a single-use ticket and prune expired ones."""
    data = hass.data.setdefault(DOMAIN, {})
    tickets: dict[str, float] = data.setdefault(DATA_SITE_TICKETS, {})
    now = time.time()
    for key, expiry in list(tickets.items()):
        if expiry < now:
            tickets.pop(key, None)
    sessions: dict[str, float] = data.setdefault(DATA_SITE_SESSIONS, {})
    for key, expiry in list(sessions.items()):
        if expiry < now:
            sessions.pop(key, None)

    ticket = secrets.token_urlsafe(32)
    tickets[ticket] = now + DocumentorSiteView._TICKET_TTL
    return ticket


@callback
def async_register_site_view(hass: HomeAssistant) -> None:
    """Register the authenticated site view once."""
    data = hass.data.setdefault(DOMAIN, {})
    if data.get(DATA_SITE_VIEW_REGISTERED):
        return
    hass.http.register_view(DocumentorSiteView(hass))
    data[DATA_SITE_VIEW_REGISTERED] = True


def _runtime(hass: HomeAssistant) -> DocumentorRuntime | None:
    runtime = hass.data.get(DOMAIN, {}).get(DATA_RUNTIME)
    return runtime if isinstance(runtime, DocumentorRuntime) else None


@callback
def async_register_websocket(hass: HomeAssistant) -> None:
    """Register the panel's commands once per Home Assistant run."""
    data = hass.data.setdefault(DOMAIN, {})
    if data.get(DATA_WEBSOCKET_REGISTERED):
        return
    websocket_api.async_register_command(hass, ws_list)
    websocket_api.async_register_command(hass, ws_get)
    websocket_api.async_register_command(hass, ws_generate)
    websocket_api.async_register_command(hass, ws_site_ticket)
    websocket_api.async_register_command(hass, ws_page)
    websocket_api.async_register_command(hass, ws_save_page)
    data[DATA_WEBSOCKET_REGISTERED] = True


@websocket_api.websocket_command({vol.Required("type"): "ha_documentor/list"})
@websocket_api.async_response
async def ws_list(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """List the generated pages."""
    runtime = _runtime(hass)
    if runtime is None:
        connection.send_error(msg["id"], "not_loaded", "HA Documentor is not loaded")
        return

    try:
        files = await runtime.async_list_files()
    except (OSError, ValueError) as err:
        connection.send_error(msg["id"], "not_readable", str(err))
        return

    connection.send_result(
        msg["id"], {"files": files, "state": runtime.state}
    )


@websocket_api.websocket_command(
    {
        vol.Required("type"): "ha_documentor/get",
        vol.Required("path"): str,
    }
)
@websocket_api.async_response
async def ws_get(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Return one page's Markdown."""
    runtime = _runtime(hass)
    if runtime is None:
        connection.send_error(msg["id"], "not_loaded", "HA Documentor is not loaded")
        return

    try:
        content = await runtime.async_read_file(msg["path"])
    except (OSError, ValueError) as err:
        connection.send_error(msg["id"], "not_readable", str(err))
        return

    connection.send_result(msg["id"], {"content": content})


@websocket_api.websocket_command({vol.Required("type"): "ha_documentor/generate"})
@websocket_api.require_admin
@websocket_api.async_response
async def ws_generate(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Regenerate every page. Admin only: it writes into the configuration."""
    runtime = _runtime(hass)
    if runtime is None:
        connection.send_error(msg["id"], "not_loaded", "HA Documentor is not loaded")
        return

    try:
        state = await runtime.async_generate()
    except (OSError, ValueError) as err:
        _LOGGER.exception("HA Documentor generation failed")
        connection.send_error(msg["id"], "generation_failed", str(err))
        return

    connection.send_result(msg["id"], {"state": state})


@websocket_api.websocket_command(
    {
        vol.Required("type"): "ha_documentor/page",
        vol.Required("path"): str,
    }
)
@websocket_api.require_admin
@websocket_api.async_response
async def ws_page(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Return the authored knowledge for one page."""
    runtime = _runtime(hass)
    if runtime is None:
        connection.send_error(msg["id"], "not_loaded", "HA Documentor is not loaded")
        return

    try:
        data = await hass.async_add_executor_job(read_page, runtime, msg["path"])
    except (OSError, ValueError) as err:
        connection.send_error(msg["id"], "not_editable", str(err))
        return

    connection.send_result(msg["id"], data)


@websocket_api.websocket_command(
    {
        vol.Required("type"): "ha_documentor/save_page",
        vol.Required("path"): str,
        vol.Required("fields"): dict,
        vol.Optional("notes", default=""): str,
    }
)
@websocket_api.require_admin
@websocket_api.async_response
async def ws_save_page(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Save authored knowledge and regenerate the documentation."""
    runtime = _runtime(hass)
    if runtime is None:
        connection.send_error(msg["id"], "not_loaded", "HA Documentor is not loaded")
        return

    payload = dict(msg["fields"])
    payload["notes"] = msg.get("notes", "")
    try:
        await hass.async_add_executor_job(
            write_page, runtime, msg["path"], payload
        )
        state = await runtime.async_generate()
    except (OSError, ValueError) as err:
        _LOGGER.exception("HA Documentor could not save %s", msg.get("path"))
        connection.send_error(msg["id"], "save_failed", str(err))
        return

    connection.send_result(msg["id"], {"saved": True, "state": state})

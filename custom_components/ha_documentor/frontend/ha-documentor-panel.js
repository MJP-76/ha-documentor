const SITE = "/ha_documentor_site";
const STAMP_URL = `${SITE}/.build`;
const INDEX_URL = `${SITE}/index.json`;

const STYLE = `
  :host {
    display: block;
    height: 100%;
    background: var(--primary-background-color);
    color: var(--primary-text-color);
    font-family: var(--paper-font-body1_-_font-family, Roboto, sans-serif);
  }
  * { box-sizing: border-box; }
  .wrap { display: flex; flex-direction: column; height: 100%; min-height: 100vh; }
  header {
    display: flex; align-items: center; justify-content: space-between; gap: 16px;
    padding: 12px 20px; border-bottom: 1px solid var(--divider-color);
    background: var(--card-background-color);
  }
  h1 { font-size: 1.2rem; font-weight: 500; margin: 0; }
  .meta { margin: 2px 0 0; font-size: 0.78rem; color: var(--secondary-text-color); }
  .actions { display: flex; align-items: center; gap: 8px; }
  a, button {
    font: inherit; cursor: pointer; border-radius: 6px; padding: 7px 12px;
    text-decoration: none; white-space: nowrap;
  }
  a { color: var(--primary-color); border: 1px solid var(--divider-color); }
  button {
    border: 1px solid var(--divider-color); background: var(--primary-color);
    color: var(--text-primary-color);
  }
  button:disabled { opacity: 0.6; cursor: default; }
  .banner {
    padding: 8px 20px; font-size: 0.82rem;
    background: var(--warning-color, #ff9800); color: #1a1a1a;
  }
  .banner[hidden] { display: none; }
  .overlay {
    position: fixed; inset: 0; z-index: 20; display: flex;
    align-items: center; justify-content: center; background: rgba(0, 0, 0, 0.55);
  }
  .dialog {
    width: min(760px, 94vw); max-height: 88vh; overflow: auto;
    background: var(--card-background-color); color: var(--primary-text-color);
    border-radius: 10px; padding: 20px; box-shadow: 0 12px 40px rgba(0, 0, 0, 0.4);
  }
  .dialog h2 { margin: 0 0 2px; font-size: 1.1rem; }
  .dialog-path { margin: 0 0 10px; font-size: 0.75rem; color: var(--secondary-text-color); }
  .dialog label { display: block; margin: 10px 0 4px; font-size: 0.78rem; color: var(--secondary-text-color); }
  .dialog code { font-size: 0.75rem; }
  .dialog textarea, .dialog input {
    width: 100%; box-sizing: border-box; font: inherit; font-size: 0.85rem;
    padding: 7px 8px; border-radius: 5px; border: 1px solid var(--divider-color);
    background: var(--primary-background-color); color: var(--primary-text-color);
  }
  .dialog textarea { min-height: 56px; resize: vertical; }
  .dialog textarea.code { font-family: var(--code-font-family, monospace); font-size: 0.78rem; min-height: 110px; }
  .dialog-actions { display: flex; gap: 8px; justify-content: flex-end; margin-top: 14px; }
  .dialog-actions #ed-cancel { background: none; color: var(--primary-color); }
  .dialog .err { color: var(--error-color); font-size: 0.8rem; min-height: 1em; margin: 8px 0 0; }
  iframe { flex: 1; width: 100%; border: none; background: var(--primary-background-color); }
`;

class DocumentorPanel extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this._started = false;
    this._busy = false;
    this._stampAt = null;
    this._themeName = null;
    this._session = false;
    this._step = "starting";
  }

  set hass(hass) {
    this._hass = hass;
    const theme = this._theme();
    if (theme !== this._themeName) {
      this._themeName = theme;
      if (this._iframe && this._stampAt) {
        this._iframe.src =
          `${SITE}/?v=${encodeURIComponent(this._stampAt)}&theme=${theme}`;
      }
    }
    if (!this._started && hass) {
      this._started = true;
      this._build();
      this._start();
    }
  }

  set narrow(value) {
    this._narrow = value;
  }

  set panel(value) {
    this._panel = value;
  }

  _theme() {
    const dark = this._hass && this._hass.themes && this._hass.themes.darkMode;
    if (typeof dark === "boolean") return dark ? "dark" : "light";
    return window.matchMedia("(prefers-color-scheme: dark)").matches
      ? "dark"
      : "light";
  }

  _build() {
    this.shadowRoot.innerHTML = `
      <style>${STYLE}</style>
      <div class="wrap">
        <header>
          <div>
            <h1>HA Documentor</h1>
            <p class="meta" id="meta">Starting…</p>
          </div>
          <div class="actions">
            <a id="home" href="${SITE}/">Documentation</a>
            <a id="open" href="${SITE}/" target="_blank" rel="noopener">Open in new tab</a>
            <a id="pdf" href="${SITE}/print/?print=1" target="_blank" rel="noopener">Export PDF</a>
            <button id="edit">Edit</button>
            <button id="generate">Regenerate</button>
          </div>
        </header>
        <div class="banner" id="banner" hidden></div>
        <iframe id="site" title="House documentation"></iframe>
      </div>
    `;

    this._meta = this.shadowRoot.getElementById("meta");
    this._banner = this.shadowRoot.getElementById("banner");
    this._button = this.shadowRoot.getElementById("generate");
    this._iframe = this.shadowRoot.getElementById("site");
    this._home = this.shadowRoot.getElementById("home");
    this._edit = this.shadowRoot.getElementById("edit");

    this._button.addEventListener("click", () => this._generate());
    this._edit.addEventListener("click", () => this._editPage());
    if (this._hass && this._hass.user && this._hass.user.is_admin === false) {
      this._edit.style.display = "none";
    }
    this._home.addEventListener("click", (event) => {
      event.preventDefault();
      this._goHome();
    });
    this._iframe.addEventListener("load", () => this._attachFrame());
  }

  _setStep(text) {
    this._step = text;
    if (this._meta) this._meta.textContent = text;
    console.info("[ha-documentor]", text);
  }

  _showBanner(text) {
    this._banner.textContent = text;
    this._banner.hidden = false;
    console.warn("[ha-documentor]", text);
  }

  _withTimeout(promise, ms, label) {
    return Promise.race([
      promise,
      new Promise((_, reject) =>
        setTimeout(() => reject(new Error(`timed out: ${label}`)), ms)
      ),
    ]);
  }

  async _fetchJSON(url) {
    const response = await fetch(url, { cache: "no-store" });
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    return response.json();
  }

  /**
   * Home Assistant authenticates web views by header or signed URL, and an
   * iframe can send neither. Trade a websocket ticket for an HttpOnly cookie.
   */
  async _probeSession() {
    try {
      const response = await this._withTimeout(
        fetch(`${SITE}/_status`, { cache: "no-store" }),
        8000,
        "session probe"
      );
      return response.ok;
    } catch (err) {
      return false;
    }
  }

  async _ensureSession() {
    if (this._session) return true;
    try {
      this._setStep("Requesting access…");
      const result = await this._withTimeout(
        this._hass.callWS({ type: "ha_documentor/site_ticket" }),
        8000,
        "site_ticket"
      );
      this._setStep("Opening documentation…");
      try {
        await this._withTimeout(
          fetch(result.url, { cache: "no-store", redirect: "follow" }),
          10000,
          "ticket exchange"
        );
      } catch (err) {
        // The redirect lands on 404 when the site is not built yet; the cookie
        // is still set, so the probe below is the authority.
      }
      this._setStep("Verifying access…");
      this._session = await this._probeSession();
    } catch (err) {
      console.error("[ha-documentor] session failed", err);
      this._session = false;
    }
    return this._session;
  }

  _attachFrame() {
    // Same-origin iframe: catch clicks on external links before the frame
    // navigates away from the documentation. Done here, in the hashed panel,
    // so a cached copy of the site script cannot defeat it.
    let doc;
    try {
      doc = this._iframe.contentDocument;
    } catch (err) {
      return;
    }
    if (!doc || doc.__haDocumentorLinks) return;
    doc.__haDocumentorLinks = true;
    doc.addEventListener(
      "click",
      (event) => {
        if (
          event.defaultPrevented ||
          event.button !== 0 ||
          event.metaKey ||
          event.ctrlKey ||
          event.shiftKey ||
          event.altKey
        ) {
          return;
        }
        const anchor = event.target.closest && event.target.closest("a");
        if (!anchor || !anchor.href) return;
        let url;
        try {
          url = new URL(anchor.href, doc.baseURI);
        } catch (err) {
          return;
        }
        if (url.protocol !== "http:" && url.protocol !== "https:") return;
        const internal =
          url.origin === window.location.origin &&
          url.pathname.indexOf("/ha_documentor_site/") === 0;
        if (!internal) {
          event.preventDefault();
          window.open(url.href, "_blank", "noopener");
        }
      },
      true
    );
  }

  async _goHome() {
    this._banner.hidden = true;
    if (!(await this._probeSession())) {
      this._session = false;
      if (!(await this._ensureSession())) {
        this._showBanner(
          "Could not reopen the documentation session. Check the Home Assistant log."
        );
        return;
      }
    }
    if (this._stampAt) {
      this._iframe.src =
        `${SITE}/?v=${encodeURIComponent(this._stampAt)}&theme=${this._theme()}`;
    } else {
      await this._refresh();
    }
  }

  _currentPage() {
    try {
      const prefix = "/ha_documentor_site/";
      const path = this._iframe.contentWindow.location.pathname;
      if (!path.startsWith(prefix)) return null;
      let rel = path.slice(prefix.length).replace(/\/$/, "");
      if (!rel) return null;
      const roots = [
        "devices/",
        "areas/",
        "integrations/",
        "automations/",
        "scripts/",
        "helpers/",
      ];
      if (!roots.some((root) => rel.startsWith(root))) return null;
      if (rel.endsWith("/index")) return null;
      if (!rel.endsWith(".md")) rel += ".md";
      return rel;
    } catch (err) {
      return null;
    }
  }

  async _editPage() {
    const path = this._currentPage();
    if (!path) {
      this._showBanner(
        "This page cannot be edited. Open a device, area, integration, automation, script or helper page."
      );
      return;
    }
    try {
      const page = await this._hass.callWS({ type: "ha_documentor/page", path });
      this._openEditor(page);
    } catch (err) {
      this._showBanner(err.message || String(err));
    }
  }

  _openEditor(page) {
    const kind = page.path.split("/")[0];
    const showDocs = ["devices", "integrations", "helpers", "automations", "scripts"].includes(kind);
    const showRelated = ["devices", "automations", "scripts"].includes(kind);
    const showControls = ["automations", "scripts"].includes(kind);
    const isDevice = kind === "devices";
    const fields = page.fields || {};

    const overlay = document.createElement("div");
    overlay.className = "overlay";
    overlay.innerHTML = `
      <div class="dialog" role="dialog" aria-modal="true">
        <h2>Edit knowledge</h2>
        <p class="dialog-path"></p>
        <label class="row summary">Summary<textarea id="ed-summary"></textarea></label>
        <label class="row kind">Kind<input id="ed-kind" /></label>
        <label class="row specs">Specs — one per line, <code>Key: Value</code><textarea id="ed-specs"></textarea></label>
        <label class="row manuals">Manuals — one per line, <code>Title | /media/...</code><textarea id="ed-manuals"></textarea></label>
        <label class="row docs">References — one per line, <code>Title | https://...</code><textarea id="ed-docs"></textarea></label>
        <label class="row related">Related devices — one per line, <code>device_id | note</code><textarea id="ed-related"></textarea></label>
        <label class="row controls">Controls — one entity_id per line<textarea id="ed-controls"></textarea></label>
        <label class="row components">Hardware components (JSON — name, type, summary, specs, manuals, docs)<textarea id="ed-components" class="code"></textarea></label>
        <label class="row notes">Notes<textarea id="ed-notes"></textarea></label>
        <p class="err" id="ed-error"></p>
        <div class="dialog-actions">
          <button id="ed-cancel">Cancel</button>
          <button id="ed-save">Save</button>
        </div>
      </div>`;

    const q = (name) => overlay.querySelector(`#ed-${name}`);
    const show = (name, condition) => {
      const row = overlay.querySelector(`.row.${name}`);
      if (row) row.style.display = condition ? "" : "none";
    };
    show("kind", isDevice);
    show("specs", isDevice);
    show("manuals", isDevice);
    show("docs", showDocs);
    show("related", showRelated);
    show("controls", showControls);
    show("components", isDevice);

    q("summary").value = fields.summary || "";
    q("kind").value = fields.kind || "";
    q("specs").value = Object.entries(fields.specs || {})
      .map(([key, value]) => `${key}: ${value}`)
      .join("\n");
    q("manuals").value = (fields.manuals || [])
      .map((item) => `${item.title || ""} | ${item.file || ""}`)
      .join("\n");
    q("docs").value = (fields.docs || [])
      .map((item) => `${item.title || ""} | ${item.url || ""}`)
      .join("\n");
    q("related").value = (fields.related || [])
      .map((item) => `${item.device_id || ""} | ${item.note || ""}`)
      .join("\n");
    q("controls").value = (fields.controls || []).join("\n");
    q("components").value = JSON.stringify(fields.components || [], null, 2);
    q("notes").value = page.notes || "";
    overlay.querySelector(".dialog-path").textContent = page.path;

    overlay.querySelector("#ed-cancel").addEventListener("click", () => overlay.remove());
    overlay.querySelector("#ed-save").addEventListener("click", () => {
      this._saveEditor(page, overlay);
    });

    this.shadowRoot.querySelector(".wrap").appendChild(overlay);
    q("summary").focus();
  }

  async _saveEditor(page, overlay) {
    const q = (name) => overlay.querySelector(`#ed-${name}`);
    const pairs = (name, separator) =>
      q(name)
        .value.split("\n")
        .map((line) => line.trim())
        .filter(Boolean)
        .map((line) => {
          const index = line.indexOf(separator);
          if (index < 0) return [line.trim(), ""];
          return [line.slice(0, index).trim(), line.slice(index + 1).trim()];
        });

    const kind = page.path.split("/")[0];
    const fields = { summary: q("summary").value };

    if (kind === "devices") {
      fields.kind = q("kind").value;
      fields.specs = Object.fromEntries(
        pairs("specs", ":").filter(([key]) => key)
      );
      fields.manuals = pairs("manuals", "|")
        .filter(([title, file]) => title || file)
        .map(([title, file]) => ({ title, file }));
    }
    if (["devices", "integrations", "helpers", "automations", "scripts"].includes(kind)) {
      fields.docs = pairs("docs", "|")
        .filter(([title, url]) => url)
        .map(([title, url]) => ({ title: title || url, url }));
    }
    if (["devices", "automations", "scripts"].includes(kind)) {
      fields.related = pairs("related", "|")
        .filter(([deviceId]) => deviceId)
        .map(([deviceId, note]) => ({ device_id: deviceId, note }));
    }
    if (["automations", "scripts"].includes(kind)) {
      fields.controls = q("controls")
        .value.split("\n")
        .map((line) => line.trim())
        .filter(Boolean);
    }

    if (kind === "devices") {
      try {
        fields.components = JSON.parse(q("components").value || "[]");
      } catch (err) {
        const error = overlay.querySelector("#ed-error");
        if (error) error.textContent = "Components must be valid JSON.";
        return;
      }
    }

    const previous = this._stampAt;
    const button = overlay.querySelector("#ed-save");
    button.disabled = true;
    button.textContent = "Saving…";

    try {
      await this._hass.callWS({
        type: "ha_documentor/save_page",
        path: page.path,
        fields,
        notes: q("notes").value,
      });
      overlay.remove();
      this._showBanner("Saved. Rebuilding the site…");
      const stamp = await this._waitForBuild(previous);
      await this._refresh();
      if (!stamp) {
        this._showBanner("Saved, but the site did not rebuild within 30 seconds.");
      }
    } catch (err) {
      button.disabled = false;
      button.textContent = "Save";
      const error = overlay.querySelector("#ed-error");
      if (error) error.textContent = err.message || String(err);
    }
  }

  async _stamp() {
    try {
      return await this._fetchJSON(STAMP_URL);
    } catch (err) {
      // A missing site also 404s. Only re-authenticate when the session probe
      // says the cookie is no longer valid.
      if (await this._probeSession()) return null;
      this._session = false;
      if (!(await this._ensureSession())) return null;
      try {
        return await this._fetchJSON(STAMP_URL);
      } catch (retry) {
        return null;
      }
    }
  }

  async _start() {
    try {
      if (!(await this._ensureSession())) {
        this._setStep("Access denied");
        this._showBanner(
          "Could not open the documentation session. The ticket or cookie step failed."
        );
        return;
      }
      this._setStep("Reading build information…");
      await this._refresh();
    } catch (err) {
      this._setStep("Failed");
      this._showBanner(err.message || String(err));
    }
  }

  async _refresh() {
    const stamp = await this._stamp();
    if (stamp && stamp.ok === false) {
      this._iframe.removeAttribute("src");
      this._setStep("Build failed");
      this._showBanner(
        `Build failed: ${(stamp.detail || "see the add-on log").slice(0, 400)}`
      );
    } else if (stamp && stamp.built_at) {
      this._stampAt = stamp.built_at;
      this._iframe.src =
        `${SITE}/?v=${encodeURIComponent(stamp.built_at)}&theme=${this._theme()}`;
      this._banner.hidden = true;
      await this._setMeta();
    } else {
      this._iframe.removeAttribute("src");
      this._setStep("Site not built yet");
      this._showBanner(
        "No built site yet. The Markdown exists, but the MkDocs build has not run. Start the builder with ha-hooks, or wait for the watcher."
      );
    }
  }

  async _setMeta() {
    try {
      const index = await this._fetchJSON(`${INDEX_URL}?v=${Date.now()}`);
      const counts = index.counts || {};
      const devices = index.devices || [];
      const missingSummary = devices.filter((item) => !item.summary).length;
      const missingManual = devices.filter(
        (item) => !(item.manuals && item.manuals.length)
      ).length;
      const when = index.generated_at
        ? new Date(index.generated_at).toLocaleString()
        : "never";
      const version =
        index.versioning && index.version ? `v${index.version} · ` : "";
      this._meta.textContent =
        `${version}${counts.devices ?? 0} devices · ${counts.entities ?? 0} entities · ` +
        `${missingSummary} without a summary · ${missingManual} without a manual · ` +
        `generated ${when}`;
    } catch (err) {
      this._meta.textContent = this._stampAt
        ? `Site built ${new Date(this._stampAt).toLocaleString()}`
        : "Site built";
    }
  }

  _waitForBuild(previous) {
    return new Promise((resolve) => {
      let tries = 0;
      const tick = async () => {
        tries += 1;
        const stamp = await this._stamp();
        if (stamp && stamp.built_at && stamp.built_at !== previous) {
          resolve(stamp);
          return;
        }
        if (tries >= 20) {
          resolve(null);
          return;
        }
        setTimeout(tick, 1500);
      };
      setTimeout(tick, 1000);
    });
  }

  async _generate() {
    if (this._busy) return;
    this._busy = true;
    this._button.disabled = true;
    this._button.textContent = "Generating…";
    this._banner.hidden = true;

    const previous = this._stampAt;
    try {
      await this._hass.callWS({ type: "ha_documentor/generate" });
      const stamp = await this._waitForBuild(previous);
      await this._refresh();
      if (!stamp) {
        this._showBanner(
          "Markdown regenerated, but the site did not rebuild within 30 seconds. The builder may be stopped."
        );
      }
    } catch (err) {
      this._showBanner(err.message || String(err));
    } finally {
      this._busy = false;
      this._button.disabled = false;
      this._button.textContent = "Regenerate";
    }
  }
}

if (!customElements.get("ha-documentor-panel")) {
  customElements.define("ha-documentor-panel", DocumentorPanel);
}

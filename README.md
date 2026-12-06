# HA Documentor

Documentation for a Home Assistant installation, generated from the live
registries, extended with hand-written knowledge, and served privately inside
Home Assistant with a MkDocs Material site.

It answers the questions an automation author or an AI agent actually asks:

- What is this device, and which integration owns it?
- Which entities does it have, and what are their classes and units?
- What is its specification?
- Where is its manual?
- What does this automation do, and when did it last run?

It is deliberately **not** a dashboard. It stores no live state and no graphs,
and it never writes secrets.

## Features

- One page per device, area, integration, automation and script, generated from
  the registries; helpers grouped by type.
- The same devices reachable by **area**, by **integration**, and by **device
  type** (the entity kinds a device exposes), with links between all views.
- Authored YAML front matter per page, never overwritten by regeneration:
  summary, specification, manuals, reference links, related devices, controls.
- Evidence of stale automations: last triggered and Active/Aging/Stale/Never run.
- `index.json` with the same knowledge as data, for scripts and agents.
- MkDocs Material site with search, served behind the Home Assistant login.
- Sidebar panel with **Regenerate** and **Export PDF**.
- Optional semantic versioning with downloadable archives (off by default).
- Prunes pages whose device, area or automation no longer exists, but never a
  page with authored content, and never a file it did not generate.

## Requirements

- Home Assistant **2026.11 or newer** (developed and tested on 2026.12).
- For the site only: a container that can run MkDocs Material and a startup hook.
  The reference setup is the OpenCode add-on; without a builder, the Markdown is
  still generated and `index.json` still works.

## Install

### HACS (custom repository)

1. HACS → Integrations → three-dot menu → Custom repositories.
2. Add this repository URL, category **Integration**.
3. Install **HA Documentor**, then restart Home Assistant.

### Manual

Copy `custom_components/ha_documentor` into `/config/custom_components/` and
restart Home Assistant.

### Set up

1. Settings → Devices & Services → Add Integration → **HA Documentor**.
2. Choose the output folder (default `house`) and whether to include IP/MAC
   addresses (default off).
3. Run the action `ha_documentor.generate` once.

Options can be changed later via **Configure**: output folder, network
identifiers, and **Keep version history** (default off).

## Building the site

Home Assistant Core cannot run MkDocs, so the site is built outside it. Use the
add-on on production; the scripts in `tools/` are for development inside the
OpenCode add-on.

### Add-on (recommended)

1. Settings → Add-ons → Add-on Store → three-dot menu → **Repositories**.
2. Add `https://github.com/MJP-76/ha-documentor`.
3. Install **HA Documentor Builder** and start it.

The add-on watches `/config/house` and builds `/config/house_site` with MkDocs
Material. It needs no API access, only read/write on the configuration folder.
The integration serves the built folder through its authenticated view, so there
is no Ingress and no extra port.

### Development scripts (OpenCode add-on)

```bash
python3 -m venv /data/venvs/mkdocs
/data/venvs/mkdocs/bin/pip install mkdocs-material

mkdir -p /data/ha_documentor
cp tools/build.py tools/watch.py /data/ha_documentor/
cp tools/70-ha-documentor-build.sh /config/opencode/startup.d/
ha-hooks run 70-ha-documentor-build.sh
```

Both routes use `ha_documentor_build.json`, written by the integration, so
renaming the output folder does not break them.

## Content model

Device and area pages start with front matter:

```yaml
---
device_id: "4d7a..."
kind: physical
summary: ESPHome PWR controller driving a Fischer AquaEfficient heat battery.
specs:
  Heat battery capacity: 200 L
manuals:
  - title: Installation and operating manual
    file: /media/manuals/fischer-aquaefficient.pdf
docs:
  - title: Product page
    url: https://example.com
related:
  - device_id: "abc"
    note: Heat battery this controller drives
---
```

Integration pages:

```yaml
---
domain: mqtt
summary: Zigbee and MQTT devices.
docs:
  - title: Broker notes
    url: https://example.com
---
```

Hardware with no Home Assistant device is recorded on its controller's page:

```yaml
components:
  - name: Fischer AquaEfficient 200 L
    type: heat battery
    summary: Stores hot water; the Sonoff relay switches its power.
    specs:
      Capacity: 200 L
    manuals:
      - title: Installation and operating manual
        file: /media/manuals/fischer-aquaefficient.pdf
```

Each component also gets a page under `components/`, linked from the controller
and listed in a Components index.

Automation pages:

```yaml
---
automation_id: automation.landing_light
summary: Turns the landing light on at sunset, off at 23:00.
controls:
  - light.landing
docs: []
related: []
---
```

Integration pages list the integration's domain, its documentation and issue
tracker (read from the integration manifest), its device count, and its devices.
The summary and extra reference links are yours.

Rules:

- Only the block between `<!-- ha_documentor:begin generated -->` and
  `<!-- ha_documentor:end generated -->` is replaced. Everything else, including
  the whole YAML block and `Notes`, belongs to you.
- Manuals are PDFs under `/media/`, linked as `/media/local/...` so Home
  Assistant login still applies. A missing file is reported, not hidden.
- Automation triggers, conditions and actions are not parsed or stored. What an
  automation does is authored in `summary` and `controls`.
- A page whose markers or YAML are broken is reported and left untouched.

## Editing knowledge in the panel

Device, area, integration, automation, script and helper pages carry an **Edit**
button. It opens a form for summary, spec, manuals, references, related devices,
controls and notes, and saves into that page's front matter. The generated
tables and notes outside the form are untouched; the page cannot be detached
from its registry entry. Admin only.

## Browsing

| View | Shows |
|---|---|
| Areas | Each room's integrations, devices, automations, scripts and helpers |
| Integrations | Installed integrations with version, docs, issue tracker and devices |
| Device types | Devices grouped by the entities they expose (light, sensor, …) |
| Devices | Every device with its integration and area |
| Automations / Scripts | Per-item pages with last triggered and staleness |
| Helpers | Input helpers grouped by type |

## Services and entities

| Item | Purpose |
|---|---|
| `ha_documentor.generate` | Rebuild all pages; returns counts, conflicts and warnings |
| `ha_documentor.diagnose` | Report paths, build stamp and session counts |
| `sensor.ha_documentor_last_generated` | Timestamp of the last run |
| `sensor.ha_documentor_devices_documented` | Device pages |
| `sensor.ha_documentor_devices_without_description` | Documentation debt |

## Security

- The site is served through an authenticated view, never a public static path.
- An iframe cannot send an `Authorization` header, so the panel exchanges a
  single-use WebSocket ticket for an HttpOnly cookie scoped to the site path.
- Missing sessions return 404, not 401: Home Assistant's ban middleware treats
  401 as a failed login and would ban a reverse proxy's address.
- The panel script is served under a content-hashed filename because CDNs cache
  `.js` and would otherwise keep serving an old build.
- No secrets, tokens or `.storage` content is ever read or written.

## Versioning

Off by default. Enable it under Configure → **Keep version history**.

When on, structure changes bump the minor version (`1.1.0`), authored changes
bump the patch (`1.0.1`), each bump archives the docs folder under
`/config/house_versions/`, and a **Versions** page lists the archives with
download links. Nothing is restored automatically.

## Export to PDF

**Export PDF** opens a combined page and triggers the browser print dialog.
Choose "Save as PDF". This deliberately avoids WeasyPrint and native libraries;
the browser renders the PDF.

## Troubleshooting

- **Panel says the site is not built** — run the builder once:
  `/data/venvs/mkdocs/bin/python /data/ha_documentor/build.py`, then check
  `/config/house_site/.build`.
- **Panel shows an old version of itself** — it is content-hashed; a hard refresh
  forces the new script.
- **A device has no manual** — add one under `/media/manuals/` and reference it in
  the front matter. The warning names the missing file.
- **A stale page was kept** — it has authored content; the generate response says
  so. Delete it yourself if it is no longer wanted.

## Limitations

- Areas with no devices produce no area page.
- Automations are catalogued; their YAML is not.
- The watcher is a detached process, not a supervised service.
- Material for MkDocs reaches end of life on 2027-05-05; pin versions before then.

## Licence

MIT. See [LICENSE](LICENSE).

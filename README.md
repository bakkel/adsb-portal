# ADS-B Portal

A self-hosted web portal for your own ADS-B receiver on a Raspberry Pi. Shows live aircraft positions on an interactive map based on local ADS-B data.

## Features

- **Aircraft source** — reads `aircraft.json` from dump1090-fa or readsb when available (more aircraft, including MLAT positions, plus extra fields), and falls back to `fr24feed`'s `flights.json`
- **Live map** (`index.html`) — Leaflet.js with Esri World Dark Gray Canvas tiles, aircraft icons with rotation, colored by altitude
- **Station badge** — the header automatically shows your feeder's alias (e.g. `T-EHRD632`), read from `fr24feed`'s local `config.json` via `/api/station`. Only the alias is exposed — the sharing key never leaves the server.
- **Altitude filter** — legend bands are clickable toggles; show/hide aircraft per altitude band on the map and table; "↺ All" resets; collapsed by default on mobile
- **10-minute trails** — position history as polylines per aircraft
- **Aircraft table** — columns: Callsign · ICAO · Airline · Altitude (meters); click to open the popup on the map
- **Popup** — callsign (link → flightradar24.com), ICAO, airline, altitude (m), selected altitude, vertical rate, speed (km/h), heading, category, squawk (clickable), signal strength, and an MLAT / TIS-B tag
- **Aircraft details** — registration, type, operator and a military tag, looked up once per aircraft when you open its popup, from the [adsb.fi](https://adsb.fi/) open data API (optional, see `AIRCRAFT_INFO`)
- **Feeders** — the footer lists the networks you feed (Flightradar24, FlightAware, adsb.fi, airplanes.live, ADS-B Exchange) with a live status dot, read locally on the Pi
- **Feeders page** (`feeders.html`, linked from the footer and the statistics page) — per network its status and key numbers (aircraft tracked, messages and positions per second, range, MLAT), plus the FR24 feeder log in plain language
- **Squawk codes page** (`squawk.html`) — explains emergency, VFR, IFR and military codes; popup links directly to the matching code
- **Airport markers** — nearby airports with a toggle button (defaults to Dutch/Belgian airports — edit the `AIRPORTS` list in `index.html` for your own region)
- **Emergency squawk highlighting** — 7700 / 7600 / 7500 highlighted in red on the map and table
- **SQLite recorder** — every sighting stored with max altitude, max speed, callsign and airline
- **Statistics page** (`stats.html`) — flights per hour, 30-day trend, top callsigns/airlines, recent flights (Chart.js)
- **PWA** — installable as a home screen app on iPhone; full screen, dark status bar
- **Mobile-friendly** — responsive layout, compact legend

## Architecture

```
Raspberry Pi
├── fr24feed (official FR24 feeder)      :8754  ← ADS-B receiver data
├── server.py (this portal)              :8081  ← serves the portal
│   ├── GET /api/flights        → aircraft from dump1090-fa/readsb aircraft.json, or :8754/flights.json
│   ├── GET /api/aircraft/<hex> → registration/type/operator from adsb.fi (cached)
│   ├── GET /api/feeders        → status of each feeder, read locally (?details=1 adds numbers)
│   ├── GET /api/fr24log        → fr24feed's log, parsed and explained
│   ├── GET /api/logs           → proxy to :8754/logs.bin
│   ├── GET /api/stats          → SQLite aggregates
│   └── GET /api/station        → feeder alias (e.g. "T-EHRD632") from :8754/config.json
└── fr24portal.db         (SQLite, created automatically)
```

The portal is served as static HTML from `static/` by a lightweight Python HTTP server. No frameworks, no build step.

## Requirements

- Raspberry Pi with the official FR24 feeder (`fr24feed`) on port 8754
- Optional: dump1090-fa (PiAware) or readsb, for MLAT positions and extra fields
- Python 3.7+

## Installation

```bash
git clone <repo-url> adsb-portal
cd adsb-portal
```

### Systemd service

```bash
sudo cp adsb-portal.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable adsb-portal
sudo systemctl start adsb-portal
```

Edit the `User` and `WorkingDirectory` in `adsb-portal.service` to match your own system user and install path first.

### Deployment

`deploy.sh` syncs this project to the Pi via `rsync` over SSH and restarts the service:

```bash
./deploy.sh
```

Adjust `REMOTE`, `REMOTE_DIR` and `SERVICE` at the top of the script to match your own setup.

### Docker (alternative)

Instead of the systemd service, you can run the portal in a container:

```bash
docker compose up -d --build
```

To use dump1090-fa's `aircraft.json` and show feeder status in the container, mount the relevant run directories read-only, e.g. `/run/dump1090-fa:/run/dump1090-fa:ro`, `/run/piaware:/run/piaware:ro`, `/run/adsbfi-feed:/run/adsbfi-feed:ro` (see the comments in `docker-compose.yml`). Alternatively, set `AIRCRAFT_JSON` to the HTTP URL of `aircraft.json` (dump1090-fa: `http://localhost:8080/data/aircraft.json`).

This uses `network_mode: host`, so the container can reach `fr24feed` at `http://localhost:8754` on the same machine without extra network configuration — the same reason `fr24feed` itself isn't containerized: it needs direct USB SDR access. The SQLite database is persisted to `./data/fr24portal.db` via a bind mount.

## Configuration

At the top of `server.py` (or as environment variables, e.g. in `docker-compose.yml`):

| Variable | Default | Description |
|---|---|---|
| `PORT` | `8081` | Port the portal listens on |
| `FR24_BASE` | `http://localhost:8754` | Local FR24 feeder address |
| `AIRCRAFT_JSON` | `auto` | Aircraft source: a file path or `http(s)` URL of `aircraft.json`. `auto` tries `/run/dump1090-fa/aircraft.json`, `/run/readsb/aircraft.json` and similar; `fr24` uses `fr24feed`'s `flights.json` only. Falls back to `flights.json` if the file can't be read |
| `AIRCRAFT_INFO` | `adsbfi` | Aircraft details in the popup from the [adsb.fi open data API](https://github.com/adsbfi/opendata) (personal, non-commercial use; max. 1 request per second; results cached). `off` disables all external lookups |
| `FEEDERS` | `auto` | Feeders listed in the footer. `auto` detects installed ones; or a comma-separated list of `fr24`, `flightaware`, `adsbfi`, `airplaneslive`, `adsbexchange`; empty hides the list. Status comes from `fr24feed`'s `monitor.json`, PiAware's `/run/piaware/status.json`, and for the others an open connection to the aggregator's feed server (Linux `/proc/net/tcp`) |
| `DB_PATH` | `<project dir>/fr24portal.db` | SQLite database location (`/data/fr24portal.db` in the Docker image) |
| `UMAMI_SCRIPT_URL` | *(empty)* | Optional: URL of your [Umami](https://umami.is) tracking script, e.g. `https://umami.example.com/script.js` |
| `UMAMI_WEBSITE_ID` | *(empty)* | Optional: your Umami website ID. The tracking script is only added to pages when both Umami variables are set |
| `DEFAULT_THEME` | `dark` | Theme for first-time visitors: `dark`, `light` or `custom`. Visitors can switch themes with the button in the header; their choice is remembered in the browser |
| `THEME_CSS_URL` | *(empty)* | Optional: stylesheet for a third, custom theme. It is only offered in the switcher when this is set. Style it under `html[data-theme="custom"]`, mainly by overriding the CSS variables (`--bg`, `--bg2`, `--bg3`, `--border`, `--text`, `--muted`, `--accent`, `--green`, …) as 6-digit hex colours |
| `THEME_JS_URL` | *(empty)* | Optional: extra script for the custom theme, loaded at the end of every page (e.g. to add a logo to the header) |
| `THEME_NAME` | `Custom` | Label of the custom theme in the switcher |
| `THEME_BASE` | `light` | `light` or `dark`: which map tiles and overlay styling the custom theme builds on |

Map center and zoom are set at the top of `static/index.html`:

```javascript
const MAP_CENTER = [51.8133, 4.6903]; // ← your station location [lat, lon]
const MAP_ZOOM   = 8;                 // ← initial zoom level
```

## Data format

`/api/flights` returns one normalised format, whatever the source:

```json
{"source": "dump1090", "now": 1765450000.0, "aircraft": [
  {"hex": "4840d6", "callsign": "KLM1234", "lat": 51.9, "lon": 4.4, "track": 270.0,
   "alt": 12000, "speed": 280.0, "vrate": -640, "squawk": "1000", "ground": false,
   "mlat": false, "tisb": false, "category": "A3", "nav_alt": 7000, "rssi": -18.5,
   "emergency": ""}]}
```

Units are the ADS-B ones: altitude in feet, speed in knots, vertical rate in ft/min; the page converts them to metres and km/h. `lat`/`lon` are `null` without a recent position.

The FR24 feeder (fallback source) exposes aircraft as a JSON object, keyed by ICAO hex. Each value is an array:

```
[icao, lat, lon, track, alt_ft, speed_kts, squawk, ?, ?, ?, unix_ts, ?, ?, ?, on_ground, vrate_fpm, callsign]
 [0]   [1]  [2]  [3]    [4]     [5]        [6]                        [10]              [14]       [15]      [16]
```

## Project structure

```
adsb-portal/
├── server.py               Python HTTP server + SQLite recorder
├── adsb-portal.service      systemd unit file
├── deploy.sh               rsync-over-SSH deploy to the Pi
├── Dockerfile              Container image for the portal (alternative to systemd)
├── docker-compose.yml      Runs the portal via Docker with network_mode: host
├── static/
│   ├── index.html          Live map (home page: map + table + popup + altitude filter + feeders)
│   ├── stats.html          Statistics dashboard (Chart.js)
│   ├── squawk.html         Squawk code explanations
│   ├── feeders.html        Feeder status and FR24 feeder log
│   ├── manifest.json       PWA manifest (home screen app)
│   ├── icon-180.png        Apple touch icon
│   ├── icon-192.png        PWA icon
│   └── icon-512.png        PWA icon (large)
└── fr24portal.db           SQLite database (created automatically, not in repo)
```

## Usage

Open `http://<pi-ip>:8081` in a browser for the live map. Click an aircraft on the map or in the table to open a detail popup. The statistics page is available at `/stats.html`.

### Installing as an iPhone app (PWA)

1. Open the portal in **Safari** on your iPhone
2. Tap the **share icon** (↑) → **"Add to Home Screen"**
3. Confirm — the portal now appears as a full-screen app on your home screen

## License

MIT — see [LICENSE](LICENSE).

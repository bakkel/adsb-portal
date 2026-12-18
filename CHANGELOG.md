# Changelog

## 2026-12-18
- Fix: on the feeders page, the Flightradar24 feeder log disappeared for good after a single failed refresh (for example a short network hiccup or a tab in the background). It now keeps the last log with a short "Could not refresh" note, and comes back by itself on the next successful refresh. The box is only hidden while the log has never loaded.
- Fix: some impossible maximum altitudes (51,000–59,900 ft) and speeds (700–999 kt) still reached the statistics. The recorder now ignores a barometric altitude that differs more than 3,000 ft from the aircraft's GNSS altitude (`alt_geom`), and the limits are lowered to 52,000 ft and 750 kt.
- `/api/flights` now also returns `alt_geom` (GNSS altitude in ft; `null` with `fr24feed` as source).
- `deploy.sh` now uses the `adsb` SSH alias; the previous `flight` alias no longer exists.
- Fix: `deploy.sh` excluded only `*.db`, so `rsync --delete` removed database backups (`*.db.bak-*`) and would also remove SQLite's `-wal`/`-shm` files on the target. It now also excludes `*.db-*` and `*.db.*`.

## 2026-12-11
- The map now reads aircraft from dump1090-fa's or readsb's `aircraft.json` when it is available (`AIRCRAFT_JSON`, default `auto`), instead of only `fr24feed`'s `flights.json`. This adds aircraft positioned by MLAT (results from FlightAware, adsb.fi and airplanes.live are fed back into dump1090-fa) and extra fields. Without dump1090-fa or readsb the portal keeps using `flights.json`.
- `/api/flights` now returns a normalised JSON format (`{"source", "now", "aircraft": [...]}`) for both sources, instead of proxying `flights.json` as is. The recorder uses the same data.
- The popup shows selected altitude, vertical rate, aircraft category, signal strength and an MLAT or TIS-B tag; the table marks MLAT positions, and the header counts them.
- New: aircraft details (registration, type, operator, military tag) in the popup, looked up once per aircraft from the adsb.fi open data API via `GET /api/aircraft/<hex>`. Lookups are cached and limited to one per second, per adsb.fi's terms (personal, non-commercial use, with attribution). Disable with `AIRCRAFT_INFO=off`.
- New: the footer lists the networks the station feeds, with a status dot (`GET /api/feeders`, `FEEDERS`, default `auto`). Status is read locally: `fr24feed`'s `monitor.json`, PiAware's status file, and an open connection to the feed servers of adsb.fi, airplanes.live and ADS-B Exchange. The FR24 log line is hidden on small screens to make room.
- `docker-compose.yml` documents the optional read-only mounts for these sources.
- New **Feeders** page (`feeders.html`), linked from the footer ("Feeding to ›") and from the statistics page. It shows each network's status with key numbers — FR24: aircraft tracked, last update, connection, MLAT; FlightAware: receiver, connection, MLAT, CPU temperature; adsb.fi / airplanes.live / ADS-B Exchange: messages and positions per second and range — and the FR24 feeder log in plain language (`GET /api/fr24log`), with options to hide routine lines or show the original ones.
- The raw FR24 log line in the map footer was removed; the footer now only lists the feeders.
- The FR24 MLAT card explains the `mlat-disabled` state (MLAT not enabled for the receiver by Flightradar24) in plain language.
- The feeder names in the map footer now link to each network's public website; the feeders page keeps the links to the station's own data. `/api/feeders` returns both (`home` and `url`).
- Fix: the statistics showed impossible maximum altitudes (up to 126,700 ft) since the switch to dump1090-fa's `aircraft.json`, caused by single corrupt Mode-S replies. The recorder now ignores altitudes above 60,000 ft and speeds above 1,000 kt, and only counts a value toward an aircraft's maximum when it is confirmed by the next reading (the lower of two consecutive readings is used).
- The browser tab title on the map page no longer includes the station alias; the header still shows it.

## 2026-11-21
- Added a theme switcher to the header of every page, with built-in **Dark** (the existing look, still the default) and **Light** themes. The choice is remembered per browser, and the map tiles switch along (Esri Dark/Light Gray Canvas).
- Self-hosters can offer a third, custom theme with `THEME_CSS_URL` (plus optional `THEME_JS_URL`, `THEME_NAME`, `THEME_BASE`), and pick the default theme for new visitors with `DEFAULT_THEME`. Without these variables, the HTML is served exactly as the files on disk.
- Statistics charts take their colours from the page's CSS variables and are redrawn when the theme changes.

## 2026-11-01
- Added optional Umami analytics: when `UMAMI_SCRIPT_URL` and `UMAMI_WEBSITE_ID` are both set, `server.py` adds the tracking script to all HTML pages. Without them, no tracking script is served.
- `deploy.sh` now uses the `flight` SSH alias; the previous `flight2` alias no longer exists.

## 2026-09-04
- Added an MIT `LICENSE`, now that the repository is public.
- Added a footer link to the GitHub repo on all pages, and made the repository public.
- Rewrote git history to permanently remove `CLAUDE.md` and `adsb-receiver-piaware5.md` from all past commits (they had only been untracked going forward, not purged from history) — required before making the repo public, since those files contained a real FR24 sharing key, FlightAware feeder/site ID, GPS location and SSH details. History was force-pushed; commit hashes changed as a result.
- Added an alternative Docker deployment: `Dockerfile` + `docker-compose.yml` (host networking, so the container reaches `fr24feed` on `localhost:8754` without extra config) plus a `.dockerignore` that excludes the private infra notes. `server.py` now reads `PORT`, `FR24_BASE` and `DB_PATH` from environment variables (falling back to the existing defaults), so the same script runs unchanged on bare metal or in a container. This does not replace the existing systemd/rsync deployment — it's offered as an option for self-hosters who prefer Docker.
- Translated the entire project (UI, README, changelog) to English and removed personal branding, in preparation for making the repository public on GitHub.
- Renamed the portal from "FR24 Portal" to "ADS-B Portal" throughout the UI. The home page header now shows the feeder's own alias (e.g. `T-EHRD632`), fetched live from a new `GET /api/station` endpoint that reads `fr24feed`'s local `config.json` — only the alias is exposed server-side, the sharing key is never proxied to the client.
- Merged the landing page into the map page — `portal.html` is now `index.html` and serves as the home page; the separate landing page was removed.
- `CLAUDE.md` and `adsb-receiver-piaware5.md` (personal infrastructure notes: IP, SSH port, FR24 sharing key, FlightAware feeder/site ID, GPS location) are no longer tracked in git and excluded from `deploy.sh`.
- Project split off from the combined "FR24 Portal + Space Tracker" setup (previously the `Flightradar24` repo). This project now contains only the ADS-B aircraft portal (map, statistics, squawk codes) — the space section moved to the separate `space-tracker` project.
- Deployment switched from cron-based `git pull` on the Pi to a local `deploy.sh` script (`rsync` over SSH via the `flight2` alias) that restarts the service.
- Cross-links to the space-tracker pages removed from `stats.html` and `squawk.html`.

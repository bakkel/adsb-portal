#!/usr/bin/env python3
"""ADS-B Portal — proxy server + SQLite history recorder + stats."""
import http.server
import socketserver
import urllib.request
import sqlite3
import threading
import time
import json
import os
import html
import re
import socket
from datetime import datetime

PORT       = int(os.environ.get("PORT", 8081))
FR24_BASE  = os.environ.get("FR24_BASE", "http://localhost:8754")

# Aircraft source. dump1090-fa / readsb write an aircraft.json that includes
# MLAT positions and many more fields than fr24feed's flights.json.
#   AIRCRAFT_JSON  file path or http(s) URL of aircraft.json; "auto" (default)
#                  tries the usual paths below, "fr24" forces fr24feed's flights.json
AIRCRAFT_JSON = os.environ.get("AIRCRAFT_JSON", "auto").strip()
AIRCRAFT_JSON_PATHS = ("/run/dump1090-fa/aircraft.json", "/run/readsb/aircraft.json",
                       "/run/dump1090/aircraft.json", "/run/dump1090-mutability/aircraft.json")

# Optional aircraft details (registration, type, operator) from a public API.
#   AIRCRAFT_INFO  "adsbfi" (default): adsb.fi open data, personal non-commercial use only
#                  "off": no external lookups
AIRCRAFT_INFO = os.environ.get("AIRCRAFT_INFO", "adsbfi").strip().lower()

# Feeders listed in the footer, with live status where it can be read locally.
#   FEEDERS  "auto" (default): detect installed feeders; or a comma-separated
#            list of: fr24, flightaware, adsbfi, airplaneslive, adsbexchange; "" hides the list
FEEDERS = os.environ.get("FEEDERS", "auto").strip().lower()
STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
DB_PATH    = os.environ.get("DB_PATH") or os.path.join(os.path.dirname(os.path.abspath(__file__)), "fr24portal.db")

# Optional Umami analytics — only injected when both are set
UMAMI_SCRIPT_URL = os.environ.get("UMAMI_SCRIPT_URL", "")
UMAMI_WEBSITE_ID = os.environ.get("UMAMI_WEBSITE_ID", "")
UMAMI_TAG = (
    f'<script defer src="{html.escape(UMAMI_SCRIPT_URL)}" data-website-id="{html.escape(UMAMI_WEBSITE_ID)}"></script>\n'
    if UMAMI_SCRIPT_URL and UMAMI_WEBSITE_ID else ""
)

# Optional theming. Every page has a theme switcher with the built-in "dark" and
# "light" themes; these variables add a third, custom theme and pick the default.
#   DEFAULT_THEME  theme for first-time visitors: dark (default), light or custom
#   THEME_CSS_URL  stylesheet for the custom theme (styles html[data-theme="custom"])
#   THEME_JS_URL   optional script for the custom theme, loaded at the end of <body>
#   THEME_NAME     label of the custom theme in the switcher (default "Custom")
#   THEME_BASE     dark or light (default): map tiles and overlays for the custom theme
THEME_CSS_URL = os.environ.get("THEME_CSS_URL", "")
THEME_JS_URL  = os.environ.get("THEME_JS_URL", "")
THEME_NAME    = os.environ.get("THEME_NAME", "Custom")
THEME_BASE    = "dark" if os.environ.get("THEME_BASE", "light").lower() == "dark" else "light"
DEFAULT_THEME = os.environ.get("DEFAULT_THEME", "dark").lower()
if DEFAULT_THEME not in ("dark", "light", "custom") or (DEFAULT_THEME == "custom" and not THEME_CSS_URL):
    DEFAULT_THEME = "dark"
_portal_config = {"defaultTheme": DEFAULT_THEME}
if THEME_CSS_URL:
    _portal_config["custom"] = {"name": THEME_NAME, "base": THEME_BASE}
# Config goes first in <head> (theme.js reads it); "</" is escaped so the JSON can't close the <script>
HEAD_START_INJECT = (
    '<script>window.PORTAL_CONFIG=' + json.dumps(_portal_config).replace("</", "<\\/") + ';</script>\n'
    if _portal_config != {"defaultTheme": "dark"} else ""
)
HEAD_INJECT = f'<link rel="stylesheet" href="{html.escape(THEME_CSS_URL)}">\n' if THEME_CSS_URL else ""
BODY_INJECT = (
    (f'<script defer src="{html.escape(THEME_JS_URL)}"></script>\n' if THEME_JS_URL else "")
    + UMAMI_TAG
)

# fr24feed flights.json field indices
F_ICAO, F_LAT, F_LON, F_TRACK, F_ALT, F_SPEED, F_SQK, F_GROUND, F_VRATE, F_CS = 0, 1, 2, 3, 4, 5, 6, 14, 15, 16

AIRLINES = {
    "EZY":"easyJet","RYR":"Ryanair","KLM":"KLM Royal Dutch Airlines",
    "TRA":"Transavia","HV":"Transavia","VLG":"Vueling","IBE":"Iberia",
    "DLH":"Lufthansa","AFR":"Air France","BAW":"British Airways",
    "SWR":"Swiss International","AUA":"Austrian Airlines",
    "BEL":"Brussels Airlines","WZZ":"Wizz Air","EXS":"Jet2",
    "TOM":"TUI Airways","TFL":"TUI fly Netherlands","DAL":"Delta Air Lines",
    "UAL":"United Airlines","AAL":"American Airlines","THY":"Turkish Airlines",
    "PGT":"Pegasus Airlines","SXS":"SunExpress","NAX":"Norwegian",
    "FIN":"Finnair","SAS":"SAS Scandinavian","TAP":"TAP Air Portugal",
    "LOT":"LOT Polish Airlines","UAE":"Emirates","QTR":"Qatar Airways",
    "ETD":"Etihad Airways","SIA":"Singapore Airlines","ETH":"Ethiopian Airlines",
    "MPH":"Martinair","CLX":"Cargolux","DHX":"DHL Aviation",
    "UPS":"UPS Airlines","FDX":"FedEx Express","GEC":"Lufthansa Cargo",
    "EWG":"Eurowings","SCW":"Scandinavian","AFG":"Ariana Afghan",
    "CPA":"Cathay Pacific","ANA":"All Nippon Airways","JAL":"Japan Airlines",
    "CSN":"China Southern","CCA":"Air China","CES":"China Eastern",
    "SVR":"Silver Air","BCS":"European Air Charter",
}


# ── DATABASE ──────────────────────────────────────────────────────────────────

def init_db():
    with sqlite3.connect(DB_PATH) as db:
        db.execute("""
            CREATE TABLE IF NOT EXISTS sightings (
                id         INTEGER PRIMARY KEY AUTOINCREMENT,
                icao       TEXT    NOT NULL,
                callsign   TEXT,
                airline    TEXT,
                date       TEXT    NOT NULL,
                first_seen INTEGER NOT NULL,
                last_seen  INTEGER NOT NULL,
                max_alt    INTEGER DEFAULT 0,
                max_speed  INTEGER DEFAULT 0,
                squawk     TEXT
            )""")
        db.execute("CREATE INDEX IF NOT EXISTS idx_date ON sightings(date)")
        db.execute("CREATE INDEX IF NOT EXISTS idx_icao ON sightings(icao)")
        db.commit()


# ── RECORDER ─────────────────────────────────────────────────────────────────

_active      = {}   # icao → entry dict
_active_lock = threading.Lock()


def _airline_from_callsign(cs):
    if not cs or len(cs) < 3:
        return None
    return AIRLINES.get(cs[:3].upper()) or AIRLINES.get(cs[:2].upper())


def recorder_loop():
    while True:
        try:
            _record_tick()
        except Exception as e:
            print(f"[recorder] {e}")
        time.sleep(10)


# A single corrupt Mode-S reply can carry an impossible altitude or speed
# (e.g. 126,700 ft). Three checks keep such values out of the maxima:
# - limits above any civil aircraft (business jets fly up to ~51,000 ft;
#   jet-stream ground speeds stay below ~720 kt);
# - a barometric altitude that differs more than MAX_BARO_GEOM_DIFF from the
#   GNSS altitude of the same aircraft is ignored. Corrupt altitudes come from
#   Mode-S surveillance replies without a real checksum, while the GNSS
#   altitude comes from checksummed ADS-B messages (normally within ~1,000 ft);
# - only values seen in two consecutive ticks count: per pair the lower of
#   both is used, so a one-off spike is ignored while a real climb is only
#   underestimated by one tick (10 s).
MAX_PLAUSIBLE_ALT   = 52_000   # ft
MAX_PLAUSIBLE_SPEED = 750      # kt
MAX_BARO_GEOM_DIFF  = 3_000    # ft


def _plausible(value, limit):
    return value if value and 0 < value <= limit else 0


def _record_tick():
    now = int(time.time() * 1000)
    try:
        flights = get_aircraft()["aircraft"]
    except Exception:
        return

    seen = {ac["hex"] for ac in flights}

    with _active_lock:
        for ac in flights:
            icao  = ac["hex"]
            alt   = _plausible(ac["alt"],   MAX_PLAUSIBLE_ALT)
            speed = _plausible(ac["speed"], MAX_PLAUSIBLE_SPEED)
            geom  = ac.get("alt_geom")
            if alt and geom and abs(alt - geom) > MAX_BARO_GEOM_DIFF:
                alt = 0
            cs    = ac["callsign"] or ""
            sqk   = ac["squawk"]   or ""
            if icao not in _active:
                _active[icao] = {
                    "callsign":  cs,
                    "airline":   _airline_from_callsign(cs),
                    "first_seen": now,
                    "last_seen":  now,
                    "max_alt":   0,
                    "max_speed": 0,
                    "last_alt":   alt,
                    "last_speed": speed,
                    "squawk":    sqk,
                }
            else:
                e = _active[icao]
                e["last_seen"]  = now
                if alt:     # a tick without altitude does not break the pair
                    if e["last_alt"]:
                        e["max_alt"] = max(e["max_alt"], min(alt, e["last_alt"]))
                    e["last_alt"] = alt
                if speed:
                    if e["last_speed"]:
                        e["max_speed"] = max(e["max_speed"], min(speed, e["last_speed"]))
                    e["last_speed"] = speed
                if cs and not e["callsign"]:
                    e["callsign"] = cs
                    e["airline"]  = _airline_from_callsign(cs)
                if sqk and sqk not in ("0000", "1000"):
                    e["squawk"] = sqk

        # Flush aircraft gone > 60 s
        gone_cutoff = now - 60_000
        to_flush = [
            icao for icao, e in _active.items()
            if e["last_seen"] < gone_cutoff and icao not in seen
        ]
        for icao in to_flush:
            _flush(icao, _active.pop(icao))


def _flush(icao, e):
    date = datetime.fromtimestamp(e["first_seen"] / 1000).strftime("%Y-%m-%d")
    try:
        with sqlite3.connect(DB_PATH) as db:
            db.execute(
                "INSERT INTO sightings "
                "(icao,callsign,airline,date,first_seen,last_seen,max_alt,max_speed,squawk) "
                "VALUES (?,?,?,?,?,?,?,?,?)",
                (icao, e["callsign"] or None, e["airline"] or None, date,
                 e["first_seen"], e["last_seen"],
                 e["max_alt"], e["max_speed"], e["squawk"] or None))
            db.commit()
    except Exception as ex:
        print(f"[db] flush {icao}: {ex}")


# ── AIRCRAFT SOURCE ──────────────────────────────────────────────────────────
#
# Both sources are normalised to one format for /api/flights and the recorder:
#   {"source": "dump1090" | "fr24", "now": <unix s>, "aircraft": [
#     {"hex", "callsign", "lat", "lon", "track", "alt" (ft), "alt_geom" (ft,
#      GNSS altitude, dump1090/readsb only), "speed" (kt),
#      "vrate" (ft/min), "squawk", "ground", "mlat", "tisb", "category",
#      "nav_alt" (ft), "rssi" (dBFS), "emergency"}, ...]}

def _num(v):
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def _aircraft_json_source():
    if AIRCRAFT_JSON.lower() == "fr24" or not AIRCRAFT_JSON:
        return None
    if AIRCRAFT_JSON.lower() != "auto":
        return AIRCRAFT_JSON
    return next((p for p in AIRCRAFT_JSON_PATHS if os.path.isfile(p)), None)


def _read_json(src, timeout=5):
    if src.startswith(("http://", "https://")):
        with urllib.request.urlopen(src, timeout=timeout) as r:
            return json.load(r)
    with open(src, encoding="utf-8") as f:
        return json.load(f)


def _from_dump1090(d):
    out = []
    for a in d.get("aircraft", []):
        hexid = (a.get("hex") or "").lower()
        if not hexid or _num(a.get("seen")) is not None and a["seen"] > 60:
            continue
        has_pos = (_num(a.get("lat")) is not None and _num(a.get("lon")) is not None
                   and (_num(a.get("seen_pos")) is None or a["seen_pos"] <= 60))
        alt = a.get("alt_baro")
        ground = alt == "ground"
        if not _num(alt):
            alt = _num(a.get("alt_geom"))
        emergency = a.get("emergency")
        out.append({
            "hex":       hexid,
            "callsign":  (a.get("flight") or "").strip(),
            "lat":       a["lat"] if has_pos else None,
            "lon":       a["lon"] if has_pos else None,
            "track":     _num(a.get("track")) if _num(a.get("track")) is not None else _num(a.get("true_heading")),
            "alt":       None if ground else alt,
            "alt_geom":  None if ground else _num(a.get("alt_geom")),
            "speed":     _num(a.get("gs")),
            "vrate":     _num(a.get("baro_rate")) if _num(a.get("baro_rate")) is not None else _num(a.get("geom_rate")),
            "squawk":    a.get("squawk") or "",
            "ground":    ground,
            "mlat":      "lat" in (a.get("mlat") or []),
            "tisb":      "lat" in (a.get("tisb") or []),
            "category":  a.get("category") or "",
            "nav_alt":   _num(a.get("nav_altitude_mcp")) or _num(a.get("nav_altitude_fms")),
            "rssi":      _num(a.get("rssi")),
            "emergency": emergency if emergency and emergency != "none" else "",
        })
    return out


def _from_fr24(flights):
    out = []
    for icao, ac in flights.items():
        if not isinstance(ac, list) or len(ac) <= F_CS:
            continue
        has_pos = bool(ac[F_LAT] or ac[F_LON])
        out.append({
            "hex":       icao.lower(),
            "callsign":  ac[F_CS] or "",
            "lat":       ac[F_LAT] if has_pos else None,
            "lon":       ac[F_LON] if has_pos else None,
            "track":     ac[F_TRACK],
            "alt":       ac[F_ALT] or None,
            "alt_geom":  None,
            "speed":     ac[F_SPEED] or None,
            "vrate":     ac[F_VRATE],
            "squawk":    ac[F_SQK] or "",
            "ground":    bool(ac[F_GROUND]),
            "mlat":      False,
            "tisb":      False,
            "category":  "",
            "nav_alt":   None,
            "rssi":      None,
            "emergency": "",
        })
    return out


def get_aircraft():
    src = _aircraft_json_source()
    if src:
        try:
            return {"source": "dump1090", "now": time.time(), "aircraft": _from_dump1090(_read_json(src))}
        except Exception as e:
            print(f"[aircraft] {src}: {e} — falling back to fr24feed")
    with urllib.request.urlopen(FR24_BASE + "/flights.json", timeout=5) as r:
        return {"source": "fr24", "now": time.time(), "aircraft": _from_fr24(json.load(r))}


# ── AIRCRAFT INFO (adsb.fi open data) ────────────────────────────────────────
#
# Registration, type and operator are not in your own ADS-B data. adsb.fi's
# open data API returns them for aircraft it currently tracks. Terms: personal,
# non-commercial use, cite adsb.fi with a link, max. 1 request per second.
# Results (including "not found") are cached, so each aircraft is asked once.

ADSBFI_HEX_URL  = "https://opendata.adsb.fi/api/v2/hex/{}"
INFO_TTL        = 6 * 3600
INFO_TTL_EMPTY  = 15 * 60
_info_cache     = {}          # hex → (expires, info or None)
_info_lock      = threading.Lock()
_info_last_call = 0.0
HEX_RE          = re.compile(r"^[0-9a-f]{6}$")
DB_FLAGS        = {1: "military", 2: "interesting", 4: "pia", 8: "ladd"}


def get_aircraft_info(hexid):
    global _info_last_call
    hexid = hexid.lower()
    if AIRCRAFT_INFO != "adsbfi" or not HEX_RE.match(hexid):
        return None
    now = time.time()
    with _info_lock:
        hit = _info_cache.get(hexid)
        if hit and hit[0] > now:
            return hit[1]
        # Respect the 1 request/second limit: callers wait their turn
        wait = _info_last_call + 1.05 - now
        if wait > 0:
            time.sleep(wait)
        _info_last_call = time.time()
        try:
            req = urllib.request.Request(ADSBFI_HEX_URL.format(hexid),
                                         headers={"User-Agent": "adsb-portal"})
            with urllib.request.urlopen(req, timeout=5) as r:
                ac = (json.load(r).get("ac") or [None])[0]
        except Exception as e:
            print(f"[info] {hexid}: {e}")
            return None          # not cached: try again on the next click
        info = None
        if ac and (ac.get("r") or ac.get("t")):
            flags = ac.get("dbFlags") or 0
            info = {
                "registration": ac.get("r") or None,
                "type":         ac.get("t") or None,
                "description":  ac.get("desc") or None,
                "operator":     ac.get("ownOp") or None,
                "year":         ac.get("year") or None,
                "flags":        [name for bit, name in DB_FLAGS.items() if flags & bit],
            }
        _info_cache[hexid] = (time.time() + (INFO_TTL if info else INFO_TTL_EMPTY), info)
        if len(_info_cache) > 5000:
            for k in [k for k, v in _info_cache.items() if v[0] <= time.time()]:
                del _info_cache[k]
        return info


# ── FEEDERS ──────────────────────────────────────────────────────────────────
#
# Status is read locally, never from the feeder sites:
#   fr24         fr24feed's monitor.json (feed_status)
#   flightaware  PiAware's /run/piaware/status.json
#   others       an established TCP connection to the aggregator's feed host,
#                read from /proc/net/tcp (works on Linux, also with host networking)

# "home" is the network's public site (footer links), "url" the page with
# this receiver's own data (feeder page).
FEEDER_DEFS = {
    "fr24":          {"name": "Flightradar24",  "home": "https://www.flightradar24.com/",
                      "url": "https://www.flightradar24.com/account/data-sharing"},
    "flightaware":   {"name": "FlightAware",    "home": "https://www.flightaware.com/",
                      "url": "https://www.flightaware.com/adsb/stats/"},
    "adsbfi":        {"name": "adsb.fi",        "home": "https://adsb.fi/",
                      "url": "https://adsb.fi/",
                      "host": "feed.adsb.fi",        "run": "/run/adsbfi-feed"},
    "airplaneslive": {"name": "airplanes.live", "home": "https://airplanes.live/",
                      "url": "https://airplanes.live/myfeed/",
                      "host": "feed.airplanes.live", "run": "/run/airplanes-feed"},
    "adsbexchange":  {"name": "ADS-B Exchange", "home": "https://www.adsbexchange.com/",
                      "url": "https://www.adsbexchange.com/myip/",
                      "host": "feed1.adsbexchange.com", "run": "/run/adsbexchange-feed"},
}
_dns_cache = {}   # host → (expires, set of IPs)


def _host_ips(host):
    hit = _dns_cache.get(host)
    if hit and hit[0] > time.time():
        return hit[1]
    try:
        ips = {ai[4][0] for ai in socket.getaddrinfo(host, None, proto=socket.IPPROTO_TCP)}
    except Exception:
        ips = set()
    _dns_cache[host] = (time.time() + 600, ips)
    return ips


def _established_remote_ips():
    """Remote IPs of all ESTABLISHED TCP connections, from /proc/net/tcp(6)."""
    ips = set()
    for path, v6 in (("/proc/net/tcp", False), ("/proc/net/tcp6", True)):
        try:
            with open(path) as f:
                next(f)
                for line in f:
                    parts = line.split()
                    if parts[3] != "01":
                        continue
                    addr = parts[2].split(":")[0]
                    raw = bytes.fromhex(addr)
                    if v6:
                        raw = b"".join(raw[i:i+4][::-1] for i in range(0, 16, 4))
                        ip = socket.inet_ntop(socket.AF_INET6, raw)
                        if ip.startswith("::ffff:"):
                            ip = ip[7:]
                    else:
                        ip = socket.inet_ntop(socket.AF_INET, raw[::-1])
                    ips.add(ip)
        except Exception:
            pass
    return ips


def _fr24_monitor():
    try:
        with urllib.request.urlopen(FR24_BASE + "/monitor.json", timeout=3) as r:
            return json.load(r)
    except Exception:
        return None


def _int(v):
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


MLAT_PROBLEMS = {
    "rx-incompatible": "input has no MLAT timestamps (use Beast instead of AVR)",
    "mlat-disabled":   "not enabled for this receiver by Flightradar24",
}


def _fr24_details(m):
    """A few safe, readable fields from monitor.json (it also holds local IPs and more)."""
    mlat_ok = str(m.get("mlat-ok", "")).upper() == "YES"
    return [
        {"label": "Aircraft tracked", "value": _int(m.get("feed_num_ac_tracked")),
         "sub": f'{_int(m.get("feed_num_ac_adsb_tracked")) or 0} ADS-B · {_int(m.get("feed_num_ac_non_adsb_tracked")) or 0} other'},
        {"label": "Last update sent", "value": _int(m.get("feed_last_ac_sent_num")), "sub": "aircraft",
         "time": _int(m.get("feed_last_ac_sent_time"))},
        {"label": "Connected since", "time": _int(m.get("feed_last_connected_time")),
         "sub": f'{m.get("feed_current_mode") or "?"} to {m.get("feed_current_server") or "?"}'},
        {"label": "MLAT", "value": "OK" if mlat_ok else "No",
         "sub": "" if mlat_ok else MLAT_PROBLEMS.get(m.get("mlat_problem"), (m.get("mlat_problem") or "").replace("-", " ")),
         "warn": not mlat_ok},
    ]


def _readsb_details(run_dir):
    """Messages, positions and range from a readsb-based feed client's stats.json."""
    try:
        with open(os.path.join(run_dir, "stats.json")) as f:
            st = json.load(f)
    except Exception:
        return []
    m1, m15 = st.get("last1min", {}), st.get("last15min", {})
    secs = max(1, (m15.get("end", 0) - m15.get("start", 0)) or 900)
    out = [
        {"label": "Aircraft", "value": st.get("aircraft_with_pos"),
         "sub": f'with position · {st.get("aircraft_without_pos", 0)} without'},
        {"label": "Messages", "value": round(m1.get("messages_valid", 0) / 60, 1), "sub": "per second (last minute)"},
        {"label": "Positions", "value": round(m15.get("position_count_total", 0) / secs, 1), "sub": "per second (last 15 min)"},
    ]
    if m15.get("max_distance"):
        out.append({"label": "Max range", "value": round(m15["max_distance"] / 1000), "sub": "km (last 15 min)"})
    return out


def _piaware_status():
    """(state, detail, site_url, details) from PiAware's status file."""
    try:
        with open("/run/piaware/status.json") as f:
            st = json.load(f)
    except FileNotFoundError:
        return None, None, None, []
    except Exception:
        return "error", "status unreadable", None, []
    if time.time() - (st.get("time", 0) / 1000) > 300:
        return "error", "status file is stale", st.get("site_url"), []
    colour = {"green": "ok", "amber": "warn"}
    adept = st.get("adept", {})
    mlat  = st.get("mlat", {})
    state = colour.get(adept.get("status"), "error")
    detail = adept.get("message", "")
    if mlat.get("message"):
        detail += " · " + mlat["message"]
    details = []
    for key, label in (("radio", "Receiver"), ("adept", "Connection"), ("mlat", "MLAT")):
        part = st.get(key) or {}
        if part:
            details.append({"label": label, "value": part.get("message", ""),
                            "warn": colour.get(part.get("status")) != "ok", "text": True})
    if st.get("cpu_temp_celcius") is not None:
        details.append({"label": "CPU temperature", "value": round(st["cpu_temp_celcius"]),
                        "sub": f'°C · load {st.get("cpu_load_percent", "?")}%'})
    return state, detail, st.get("site_url"), details


def get_feeders(details=False):
    if not FEEDERS:
        return []
    wanted = list(FEEDER_DEFS) if FEEDERS == "auto" else [k.strip() for k in FEEDERS.split(",")]
    conns = None
    out = []
    for key in wanted:
        d = FEEDER_DEFS.get(key)
        if not d:
            continue
        status, detail, url, extra = None, None, d["url"], []
        if key == "fr24":
            m = _fr24_monitor()
            if m:
                detail = m.get("feed_status")
                status = "ok" if detail == "connected" else "error"
                extra = _fr24_details(m)
        elif key == "flightaware":
            status, detail, site_url, extra = _piaware_status()
            url = site_url or url
        else:
            extra = _readsb_details(d["run"])
            if FEEDERS == "auto" and not os.path.isdir(d["run"]):
                continue
            if conns is None:
                conns = _established_remote_ips()
            ips = _host_ips(d["host"])
            if ips and conns:
                status = "ok" if ips & conns else "error"
                detail = "connected" if status == "ok" else "not connected"
        if FEEDERS == "auto" and status is None:
            continue
        item = {"id": key, "name": d["name"], "home": d["home"], "url": url,
                "status": status or "unknown", "detail": detail or ""}
        if details:
            item["details"] = extra
        out.append(item)
    return out


# ── FR24 FEEDER LOG ──────────────────────────────────────────────────────────
#
# fr24feed's logs.bin, made readable: timestamp, level and a plain-language
# explanation for the common lines. The raw text stays available.

LOG_RE   = re.compile(r"^(\w{3}\s+\d+\s+[\d:]+)\s+\S+\s+fr24feed\[\d+\]:\s+(?:\[(\w+)\])?(?:\[(\w)\])?(.*)$")
LOG_EXPLAIN = (
    (re.compile(r"^sent (\d+),(\d+) AC$"),
     lambda m: f"Sent {m[1]} of {m[2]} aircraft to Flightradar24", "send"),
    (re.compile(r"^filtering out (\d+) overlapping AC"),
     lambda m: f"Skipped {m[1]} aircraft that other receivers already cover (saves bandwidth)", "filter"),
    (re.compile(r"^syncing stream (async|result): (\d+)"),
     lambda m: "Synchronising the data stream" if m[1] == "async" else
               ("Data stream synchronised" if m[2] == "1" else "Data stream sync failed"), "sync"),
)
LOG_LEVELS = {"i": "info", "n": "notice", "w": "warning", "e": "error", "d": "debug"}


def get_fr24_log(limit=100):
    with urllib.request.urlopen(FR24_BASE + "/logs.bin", timeout=5) as r:
        lines = r.read().decode("utf-8", "replace").splitlines()
    out = []
    for line in lines:
        m = LOG_RE.match(line.strip())
        if not m:
            continue
        stamp, part, level, text = m.groups()
        text = text.strip()
        kind, message = "other", text
        for rx, explain, k in LOG_EXPLAIN:
            mm = rx.match(text)
            if mm:
                kind, message = k, explain(mm)
                break
        out.append({"time": stamp, "part": part or "", "level": LOG_LEVELS.get(level, level or ""),
                    "kind": kind, "message": message, "raw": text})
    return out[-limit:][::-1]


# ── STATS ─────────────────────────────────────────────────────────────────────

def get_stats():
    today = datetime.now().strftime("%Y-%m-%d")
    with sqlite3.connect(DB_PATH) as db:
        db.row_factory = sqlite3.Row

        today_total = db.execute(
            "SELECT COUNT(*) n FROM sightings WHERE date=?", (today,)
        ).fetchone()["n"]

        top_callsigns = db.execute(
            "SELECT callsign, COUNT(*) n FROM sightings "
            "WHERE date=? AND callsign IS NOT NULL AND callsign != '' "
            "GROUP BY callsign ORDER BY n DESC LIMIT 10", (today,)
        ).fetchall()

        top_airlines = db.execute(
            "SELECT airline, COUNT(*) n FROM sightings "
            "WHERE date=? AND airline IS NOT NULL "
            "GROUP BY airline ORDER BY n DESC LIMIT 10", (today,)
        ).fetchall()

        rows_today = db.execute(
            "SELECT first_seen FROM sightings WHERE date=?", (today,)
        ).fetchall()
        by_hour = [0] * 24
        for row in rows_today:
            h = datetime.fromtimestamp(row["first_seen"] / 1000).hour
            by_hour[h] += 1

        max_alt_row = db.execute(
            "SELECT icao, callsign, max_alt FROM sightings "
            "WHERE date=? ORDER BY max_alt DESC LIMIT 1", (today,)
        ).fetchone()

        alltime_total = db.execute(
            "SELECT COUNT(*) n FROM sightings"
        ).fetchone()["n"]

        first_date = db.execute(
            "SELECT MIN(date) d FROM sightings"
        ).fetchone()["d"]

        recent = db.execute(
            "SELECT icao,callsign,airline,first_seen,last_seen,max_alt,max_speed,squawk "
            "FROM sightings ORDER BY last_seen DESC LIMIT 50"
        ).fetchall()

        daily = db.execute(
            "SELECT date, COUNT(*) n FROM sightings "
            "WHERE date >= date('now','-30 days') "
            "GROUP BY date ORDER BY date"
        ).fetchall()

    with _active_lock:
        active_count = len(_active)

    return {
        "today": {
            "date":          today,
            "total":         today_total,
            "active":        active_count,
            "top_callsigns": [[r["callsign"], r["n"]] for r in top_callsigns],
            "top_airlines":  [[r["airline"],  r["n"]] for r in top_airlines],
            "by_hour":       by_hour,
            "max_alt":       dict(max_alt_row) if max_alt_row else None,
        },
        "alltime": {
            "total":      alltime_total,
            "first_date": first_date,
        },
        "daily":  [[r["date"], r["n"]] for r in daily],
        "recent": [dict(r) for r in recent],
    }


# ── STATION INFO ────────────────────────────────────────────────────────────

def get_station():
    """Feeder alias (e.g. 'T-EHRD632') from fr24feed's local config.json.

    config.json also contains the fr24key (sharing key) in plain text, so we
    deliberately extract only the alias here instead of proxying it whole.
    """
    try:
        with urllib.request.urlopen(FR24_BASE + "/config.json", timeout=3) as r:
            cfg = json.load(r)
        monitor = cfg.get("monitor", {})
        return {
            "station": monitor.get("feed_alias") or None,
            "status":  monitor.get("feed_status") or None,
        }
    except Exception:
        return {"station": None, "status": None}


# ── HTTP HANDLER ──────────────────────────────────────────────────────────────

class ADSBHandler(http.server.SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=STATIC_DIR, **kwargs)

    def do_GET(self):
        if self.path.startswith("/api/flights"):
            try:
                self._json(get_aircraft())
            except Exception as e:
                self._error(502, str(e))
        elif self.path.startswith("/api/aircraft/"):
            hexid = self.path.split("?")[0].rsplit("/", 1)[-1]
            if AIRCRAFT_INFO != "adsbfi":
                self._error(404, "aircraft info disabled")
            elif not HEX_RE.match(hexid.lower()):
                self._error(400, "invalid hex")
            else:
                self._json({"info": get_aircraft_info(hexid),
                            "source": {"name": "adsb.fi", "url": "https://adsb.fi/"}})
        elif self.path.startswith("/api/feeders"):
            self._json(get_feeders(details="details" in self.path))
        elif self.path.startswith("/api/fr24log"):
            try:
                self._json(get_fr24_log())
            except Exception as e:
                self._error(502, str(e))
        elif self.path.startswith("/api/logs"):
            self._proxy(FR24_BASE + "/logs.bin")
        elif self.path.startswith("/api/stats"):
            self._json(get_stats())
        elif self.path.startswith("/api/station"):
            self._json(get_station())
        elif (HEAD_START_INJECT or HEAD_INJECT or BODY_INJECT) and self._html_path():
            self._html_with_injections(self._html_path())
        else:
            super().do_GET()

    def _html_path(self):
        path = self.translate_path(self.path)
        if os.path.isdir(path):
            path = os.path.join(path, "index.html")
        return path if path.endswith(".html") and os.path.isfile(path) else None

    def _html_with_injections(self, path):
        with open(path, encoding="utf-8") as f:
            page = f.read()
        page = page.replace("<head>", "<head>\n" + HEAD_START_INJECT, 1)
        page = page.replace("</head>", HEAD_INJECT + "</head>", 1)
        body = page.replace("</body>", BODY_INJECT + "</body>", 1).encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        self.wfile.write(body)

    def _proxy(self, url):
        try:
            with urllib.request.urlopen(url, timeout=5) as resp:
                data = resp.read()
                ct = resp.headers.get("Content-Type", "application/json")
                self.send_response(200)
                self.send_header("Content-Type", ct)
                self.send_header("Access-Control-Allow-Origin", "*")
                self.send_header("Cache-Control", "no-cache")
                self.end_headers()
                self.wfile.write(data)
        except Exception as e:
            self._error(502, str(e))

    def _error(self, code, msg):
        body = msg.encode()
        self.send_response(code)
        self.send_header("Content-Type", "text/plain")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _json(self, data):
        body = json.dumps(data, default=str).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format, *args):
        pass


# ── MAIN ─────────────────────────────────────────────────────────────────────

class ThreadingHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True


if __name__ == "__main__":
    os.makedirs(STATIC_DIR, exist_ok=True)
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    init_db()
    threading.Thread(target=recorder_loop, daemon=True).start()
    print(f"ADS-B Portal → http://0.0.0.0:{PORT}")
    with ThreadingHTTPServer(("0.0.0.0", PORT), ADSBHandler) as httpd:
        httpd.serve_forever()

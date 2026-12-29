"""Live ship sightings from VesselAPI (coastal AIS), within the free quota.

Per the provider's pricing page, only successful requests that return data are
counted. "Not found" answers, which is what a ship in mid-ocean gives, are free.
We still count every success ourselves so the quota is never a surprise.
"""
from __future__ import annotations

import csv
import json
import os
import re
import sqlite3
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

from . import config
from .ports import locate, parse_destination

BASE = "https://api.vesselapi.com/v1"
UTC = timezone.utc
SCHEMA = """
CREATE TABLE IF NOT EXISTS ship(name TEXT PRIMARY KEY, mmsi INTEGER, imo INTEGER, state TEXT, detail TEXT,
  next_check TEXT);
CREATE TABLE IF NOT EXISTS sighting(mmsi INTEGER, seen_at TEXT, lat REAL, lon REAL, sog REAL, cog REAL,
  nav_status INTEGER, destination TEXT, dest_code TEXT, eta TEXT, PRIMARY KEY(mmsi, seen_at));
CREATE TABLE IF NOT EXISTS usage(month TEXT PRIMARY KEY, calls INTEGER);
CREATE TABLE IF NOT EXISTS accuracy(mmsi INTEGER, seen_at TEXT, gap_h REAL, error_nm REAL,
  PRIMARY KEY(mmsi, seen_at));
"""


class ApiProblem(Exception):
    """A problem that affects every request, such as a bad key or no quota."""


def connect(path=None):
    config.DATA.mkdir(exist_ok=True)
    db = sqlite3.connect(path or config.DB, timeout=15)
    db.row_factory = sqlite3.Row
    db.executescript(SCHEMA)
    return db


def parse_time(value) -> datetime | None:
    if not value:
        return None
    value = re.sub(r"\.\d+", "", str(value)).replace("Z", "+00:00")
    try:
        when = datetime.fromisoformat(value)
    except ValueError:
        return None
    return when if when.tzinfo else when.replace(tzinfo=UTC)


def same_name(a, b) -> bool:
    a, b = (re.sub(r"[^A-Z0-9]", "", str(x or "").upper()) for x in (a, b))
    return bool(a) and a == b


class VesselApi:
    def __init__(self, key: str, db, limit: int, now=None):
        self.key, self.db, self.limit = key, db, limit
        self.month = (now or datetime.now(UTC)).strftime("%Y-%m")

    def used(self) -> int:
        row = self.db.execute("SELECT calls FROM usage WHERE month=?", (self.month,)).fetchone()
        return row["calls"] if row else 0

    def get(self, path: str, params: dict):
        """Parsed JSON, or None for 'not found'."""
        if self.used() >= self.limit:
            raise ApiProblem(f"monthly limit of {self.limit} lookups reached")
        request = urllib.request.Request(
            f"{BASE}{path}?{urllib.parse.urlencode(params)}",
            headers={"Authorization": f"Bearer {self.key}", "Accept": "application/json",
                     "User-Agent": "AIS_proxy/1.0"})
        try:
            with urllib.request.urlopen(request, timeout=30) as reply:
                data = json.load(reply)
        except urllib.error.HTTPError as err:
            if err.code == 404:
                return None
            reasons = {401: "the key was not accepted", 402: "the plan's quota is used up",
                       403: "the key has no access to this", 429: "too many requests, or the quota is used up"}
            raise ApiProblem(f"HTTP {err.code}: {reasons.get(err.code, 'the service had a problem')}") from None
        except (urllib.error.URLError, TimeoutError, OSError) as err:
            raise ApiProblem(f"could not reach the service ({err})") from None
        except ValueError:
            raise ApiProblem("the service sent a reply that is not JSON") from None
        self.db.execute("INSERT INTO usage VALUES(?,1) ON CONFLICT(month) DO UPDATE SET calls=calls+1",
                        (self.month,))
        self.db.commit()
        return data

    def search(self, name: str) -> list[dict]:
        data = self.get("/search/vessels", {"filter.name": name, "pagination.limit": 50}) or {}
        return data.get("vessels") or []

    def position(self, mmsi: int) -> dict | None:
        return self.get(f"/vessel/{mmsi}/position", {"filter.idType": "mmsi"})


def read_overrides() -> dict[str, int]:
    """data/vessel_ids.csv: vessel,mmsi. Your word beats the name search."""
    if not config.OVERRIDES.exists():
        return {}
    with open(config.OVERRIDES, newline="", encoding="utf-8-sig") as fh:
        return {r["vessel"].strip().upper(): int(r["mmsi"]) for r in csv.DictReader(fh)
                if (r.get("vessel") or "").strip() and (r.get("mmsi") or "").strip().isdigit()}


def identify(api: VesselApi, name: str) -> dict:
    """Match a ship name to one MMSI. Two possible ships means no match."""
    hits = [v for v in api.search(name) if v.get("mmsi") and same_name(v.get("name") or v.get("name_ais"), name)]
    cargo = [v for v in hits if re.search(r"container|cargo", str(v.get("vessel_type") or ""), re.I)]
    boxes = [v for v in cargo if re.search(r"container", f"{v.get('vessel_type')} {v.get('vessel_subtype')}", re.I)]
    pool = boxes or cargo or hits
    unique = {v["mmsi"]: v for v in pool}
    if len(unique) == 1:
        v = next(iter(unique.values()))
        return {"mmsi": v["mmsi"], "imo": v.get("imo"), "state": "ok", "detail": ""}
    if not unique:
        return {"mmsi": None, "imo": None, "state": "not_found", "detail": "no ship with exactly this name"}
    listing = "; ".join(f"{m} ({v.get('vessel_type') or '?'}, {v.get('country') or '?'})" for m, v in unique.items())
    return {"mmsi": None, "imo": None, "state": "ambiguous", "detail": listing[:500]}


def save_sighting(db, mmsi: int, data: dict, now: datetime) -> dict | None:
    pos, eta = data.get("vesselPosition") or {}, data.get("vesselEta") or {}
    when = parse_time(pos.get("timestamp"))
    lat, lon = pos.get("latitude"), pos.get("longitude")
    if when is None or lat is None or lon is None or pos.get("suspected_glitch"):
        return None
    if not (-90 <= lat <= 90 and -180 <= lon <= 180) or when > now + timedelta(hours=1):
        return None
    port = str(eta.get("destination_port") or "").upper().replace(" ", "")
    code = port if locate(port) else parse_destination(eta.get("destination_port")) or \
        parse_destination(eta.get("destination"))
    arrival = parse_time(eta.get("eta"))
    if arrival and not (when < arrival < when + timedelta(days=60)):
        arrival = None   # stale: crews often forget to update it
    new = {"mmsi": mmsi, "time": when, "lat": lat, "lon": lon, "sog": pos.get("sog"),
           "nav_status": pos.get("nav_status")}
    measure(db, new)
    db.execute("INSERT OR REPLACE INTO sighting VALUES(?,?,?,?,?,?,?,?,?,?)",
               (mmsi, when.isoformat(), lat, lon, pos.get("sog"), pos.get("cog"), pos.get("nav_status"),
                eta.get("destination"), code, arrival.isoformat() if arrival else None))
    db.commit()
    return new


def latest(db, mmsi: int) -> dict | None:
    row = db.execute("SELECT * FROM sighting WHERE mmsi=? ORDER BY seen_at DESC LIMIT 1", (mmsi,)).fetchone()
    return as_sighting(row) if row else None


def as_sighting(row) -> dict:
    return {"mmsi": row["mmsi"], "time": parse_time(row["seen_at"]), "lat": row["lat"], "lon": row["lon"],
            "sog": row["sog"], "nav_status": row["nav_status"], "destination": row["destination"],
            "dest_xy": locate(row["dest_code"]), "eta": parse_time(row["eta"])}


def measure(db, new: dict) -> None:
    """Score the estimate: what would we have said for this moment, from the
    previous sighting alone? This is what turns guesses into known accuracy."""
    from . import estimate, routes

    old = latest(db, new["mmsi"])
    if not old or not old["dest_xy"] or not old["eta"]:
        return
    gap = estimate.hours(new["time"] - old["time"])
    if gap < 6 or new["time"] > old["eta"]:
        return
    guess = estimate.project_ship(old, old["dest_xy"], old["eta"], config.SHIP_ETA_ERR_H, new["time"])
    if guess["stopped"]:
        return
    miss = routes.distance_nm((guess["lat"], guess["lon"]), (new["lat"], new["lon"]))
    db.execute("INSERT OR REPLACE INTO accuracy VALUES(?,?,?,?)",
               (new["mmsi"], new["time"].isoformat(), gap, miss))


def poll(names: list[str], db, api: VesselApi, now: datetime | None = None, say=print) -> int:
    """Check the ships that are due. Returns how many sightings were saved."""
    now = now or datetime.now(UTC)
    fixed = read_overrides()
    for name, mmsi in fixed.items():
        db.execute("INSERT INTO ship(name,mmsi,state) VALUES(?,?,'ok') ON CONFLICT(name) DO UPDATE SET "
                   "next_check=CASE WHEN ship.mmsi IS excluded.mmsi THEN ship.next_check END, "
                   "mmsi=excluded.mmsi, state='ok', detail=''", (name, mmsi))
    db.commit()
    # Spread what is left of the quota over the rest of the month.
    first_of_next = (now.replace(day=1) + timedelta(days=32)).replace(day=1)
    days_left = max((first_of_next.date() - now.date()).days, 1)
    today_cap = max(3, -(-(api.limit - api.used()) // days_left))
    start, saved = api.used(), 0
    for name in names:
        if api.used() - start >= today_cap:
            say(f"Today's share of the monthly quota is used ({today_cap}).")
            break
        row = db.execute("SELECT * FROM ship WHERE name=?", (name,)).fetchone()
        if row and row["next_check"] and parse_time(row["next_check"]) > now:
            continue
        if not row:
            found = identify(api, name)
            wait = None if found["state"] == "ok" else (now + timedelta(days=30)).isoformat()
            db.execute("INSERT INTO ship VALUES(?,?,?,?,?,?)",
                       (name, found["mmsi"], found["imo"], found["state"], found["detail"], wait))
            db.commit()
            if found["state"] != "ok":
                say(f"{name}: {found['state'].replace('_', ' ')} - {found['detail']}")
                continue
            mmsi = found["mmsi"]
        else:
            mmsi = row["mmsi"]
        if not mmsi:
            continue
        data = api.position(mmsi)
        seen = save_sighting(db, mmsi, data, now) if data else None
        if seen:
            saved += 1
            say(f"{name}: seen {seen['lat']:.2f}, {seen['lon']:.2f} at {seen['time']:%d %b %H:%M} UTC")
        else:
            say(f"{name}: out of coastal range")
        # A miss is free, so look again soon. A hit costs one lookup.
        db.execute("UPDATE ship SET next_check=? WHERE name=?",
                   ((now + (timedelta(hours=46) if data else timedelta(hours=11))).isoformat(), name))
        db.commit()
    say(f"Lookups used this month: {api.used()} of {api.limit}")
    return saved


def client(db) -> VesselApi | None:
    config.load_env()
    key = os.environ.get("VESSELAPI_KEY", "").strip()
    return VesselApi(key, db, config.env_int("VESSELAPI_MONTHLY_LIMIT", 140)) if key else None

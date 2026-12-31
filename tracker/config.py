"""Paths, settings and the tunable assumptions behind every estimate."""
from __future__ import annotations

import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
WEB = Path(__file__).resolve().parent / "web"
SHIPMENTS = DATA / "shipments.csv"
VESSEL_INFO = DATA / "vessels.csv"
UPDATES = DATA / "updates.csv"
WATCHLIST = DATA / "watchlist.csv"
OVERRIDES = DATA / "vessel_ids.csv"
DEPARTURES = DATA / "departures.csv"
HISTORY = DATA / "history.csv"
MODEL = DATA / "model.json"
DB = DATA / "tracker.db"
PORT_FIXES = Path(__file__).resolve().parent / "port_fixes.csv"

# --- Assumptions. Change them here once `accuracy` gives real figures. ---
DEFAULT_KNOTS = 15.0          # used when there is no usable ETA and no trained model
MIN_KNOTS, MAX_KNOTS = 5.0, 23.0   # limits on a ship's implied speed
DEPARTURE_ERR_H = 24.0        # planned ETD, no actual departure recorded
DEPARTED_ERR_H = 12.0         # actual departure date known, hour unknown
LINE_ETA_ERR_H = 24.0         # ETA taken from the shipping line
ETA_ERR_H = 72.0              # cautious guess; the file cannot measure it
SHIP_ETA_ERR_H = 12.0         # ETA typed in by the ship's crew
RANGE_FACTOR = 1.5            # widens date-only ranges until 5 ships have been checked
PACE_ERR = 0.10               # uneven progress, as a share of distance
PACE_ERR_TRANSSHIP = 0.25     # same, when cargo probably changes ship
SHIP_SPEED_ERR = 2.0          # knots, when projecting a sighted ship
FRESH_H = 3.0                 # a sighting this new is shown as "seen"
MAX_TRIP_DAYS = 150           # longer than this is a typing error in the dates
OFF_ROUTE_NM = 400.0          # further than this from the lane: wrong ship


def load_env() -> None:
    path = ROOT / ".env"
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            os.environ.setdefault(key.strip(), value.strip().strip("\"'"))


def env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name) or default)
    except ValueError:
        return default

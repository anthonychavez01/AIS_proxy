"""How wrong the date-only estimates are, measured against real sightings.

Each sighting is compared once with what the dates alone would have said for
that ship at that moment. The result is stored, so the history survives new
workbooks. This also sets how wide the ranges on the map are.
"""
from __future__ import annotations

import statistics
from datetime import timedelta

from . import config, estimate, live, routes
from .ports import locate

SCHEMA = """CREATE TABLE IF NOT EXISTS trip_check(mmsi INTEGER, seen_at TEXT, vessel TEXT, kind TEXT, miss_nm REAL,
  spread_nm REAL, same_trip INTEGER, PRIMARY KEY(mmsi, seen_at))"""
KM = 1.852


def record(db, shipments) -> int:
    """Check the sightings that have not been checked yet."""
    db.execute(SCHEMA)
    names = {r["mmsi"]: r["name"] for r in db.execute("SELECT mmsi, name FROM ship WHERE mmsi IS NOT NULL")}
    trips = {}
    for s in shipments:
        if s["vessel"] and s["eta"] and (s["atd"] or s["etd"]) and (s["eta"] - (s["atd"] or s["etd"])).days <= config.MAX_TRIP_DAYS:
            trips.setdefault(s["vessel"], []).append(s)
    added = 0
    for row in db.execute("SELECT g.* FROM sighting g LEFT JOIN trip_check c ON c.mmsi=g.mmsi AND c.seen_at=g.seen_at "
                          "WHERE c.mmsi IS NULL").fetchall():
        seen, name = live.as_sighting(row), names.get(row["mmsi"])
        mine = [s for s in trips.get(name, []) if (s["atd"] or s["etd"]) <= seen["time"] <= s["eta"]]
        if not mine:
            continue
        s = max(mine, key=lambda s: (s["atd"] or s["etd"], len(s["containers"])))
        s = {**s, "pol_xy": locate(s["pol"]), "pod_xy": locate(s["pod"])}
        guess = estimate.shipment(s, None, False, seen["time"])
        if guess["lat"] is None:
            continue
        notes = estimate.shipment(s, seen, False, seen["time"])["notes"]
        miss = routes.distance_nm((guess["lat"], guess["lon"]), (seen["lat"], seen["lon"]))
        db.execute("INSERT OR IGNORE INTO trip_check VALUES(?,?,?,?,?,?,?)",
                   (row["mmsi"], row["seen_at"], name, "line" if s["confirmed"] else "file", miss, guess["spread_nm"],
                    int(not {"ship_elsewhere", "ship_other_trip"} & set(notes))))
        added += 1
    db.commit()
    return added


def widen(db) -> float:
    """Factor that makes the range hold four times in five, for ships that
    were still on the trip in the file."""
    db.execute(SCHEMA)
    ratios = sorted(r["miss_nm"] / max(r["spread_nm"], 1) for r in
                    db.execute("SELECT * FROM trip_check WHERE kind='file' AND same_trip=1"))
    if len(ratios) < 5:
        return config.RANGE_FACTOR
    return min(max(ratios[min(int(len(ratios) * 0.8), len(ratios) - 1)], 1.0), 4.0)


def report(db) -> dict:
    db.execute(SCHEMA)
    rows = [dict(r) for r in db.execute("SELECT * FROM trip_check ORDER BY seen_at DESC")]
    newest = {}
    for r in rows:
        newest.setdefault((r["vessel"], r["kind"]), r)

    def summary(kind):
        mine = [r for r in newest.values() if r["kind"] == kind]
        same = [r["miss_nm"] for r in mine if r["same_trip"]]
        return {"ships": len(mine), "same_trip": len(same),
                "typical_km": round(statistics.median(same) * KM) if same else None}

    moved = [dict(r) for r in db.execute("SELECT gap_h, error_nm FROM accuracy")]
    return {"file": summary("file"), "line": summary("line"), "widen": round(widen(db), 2),
            "projected": {"checks": len(moved), "typical_km": round(statistics.median(m["error_nm"] for m in moved) * KM) if moved else None,
                          "typical_gap_h": round(statistics.median(m["gap_h"] for m in moved)) if moved else None},
            "rows": [{"vessel": r["vessel"], "seen_at": r["seen_at"], "kind": r["kind"], "miss_km": round(r["miss_nm"] * KM),
                      "same_trip": bool(r["same_trip"])} for r in rows[:60]]}

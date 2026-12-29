"""Join shipments, your corrections and ship sightings into what the map shows."""
from __future__ import annotations

import csv
from collections import Counter
from datetime import datetime, time, timedelta, timezone

from . import config, estimate, live
from .extract import clean_ship, find_containers
from .ports import locate

UTC = timezone.utc


def read_csv(path):
    if not path.exists():
        return []
    with open(path, newline="", encoding="utf-8-sig") as fh:
        return list(csv.DictReader(fh))


def moment(value) -> datetime | None:
    """Dates have no hour in the file; noon UTC halves the worst error."""
    value = (value or "").strip()
    for pattern in ("%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y"):   # Excel may rewrite dates on save
        try:
            return datetime.combine(datetime.strptime(value, pattern).date(), time(12), UTC)
        except ValueError:
            continue
    return None


def mark_default_etas(rows: list[dict]) -> None:
    """A month-end that holds over 8% of all ETAs is a default, not a plan."""
    load = Counter(r["eta"] for r in rows if r["eta"])
    for r in rows:
        eta = r["eta"]
        r["eta_default"] = bool(eta and (eta + timedelta(days=1)).day == 1 and load[eta] > max(20, 0.08 * len(rows)))


def load_shipments() -> tuple[list[dict], list[str]]:
    rows = []
    for r in read_csv(config.SHIPMENTS):
        rows.append({**r, "containers": r["containers"].split(), "etd": moment(r["etd"]), "eta": moment(r["eta"]),
                     "atd": moment(r["atd"]), "confirmed": False})
    mark_default_etas(rows)
    return apply_updates(rows)


def apply_updates(rows: list[dict]) -> tuple[list[dict], list[str]]:
    """data/updates.csv: what the shipping line says now, one line per container.

    container,vessel,from_port,departed,next_port,eta
    Blank cells keep the file's value. A container that is updated is split out
    of its group and shown on its own current leg.
    """
    problems, fresh = [], []
    where = {box: row for row in rows for box in row["containers"]}
    for n, u in enumerate(read_csv(config.UPDATES), 2):
        boxes = find_containers(u.get("container"))
        row = where.get(boxes[0]) if boxes else None
        if row is None:
            problems.append(f"updates.csv line {n}: container not found among current shipments")
            continue
        new = dict(row, containers=[boxes[0]], id=f"{row['id']}-{boxes[0]}", confirmed=True)
        bad = False
        for field, target in (("departed", "atd"), ("eta", "eta")):
            if (u.get(field) or "").strip():
                when = moment(u[field])
                bad = bad or when is None
                new[target] = when
        for field, code, label in (("from_port", "pol", "pol_name"), ("next_port", "pod", "pod_name")):
            value = (u.get(field) or "").strip().upper()
            if value:
                bad = bad or locate(value) is None
                new[code], new[label] = value, value
        if (u.get("vessel") or "").strip():
            new["vessel"], new["voyage"] = clean_ship(u["vessel"]), ""
        if bad or new["eta"] <= (new["atd"] or new["etd"]):
            problems.append(f"updates.csv line {n}: a date or port code could not be used")
            continue
        row["containers"].remove(boxes[0])
        where[boxes[0]] = new
        fresh.append(new)
    return [r for r in rows if r["containers"]] + fresh, problems


def shuttles() -> set[str]:
    return {r["vessel"] for r in read_csv(config.VESSEL_INFO) if r["likely_shuttle"] == "1"}


def watchlist(shipments, now: datetime) -> list[str]:
    """Ships worth a lookup, best first: your list, else the ships carrying the
    most containers now, leaving out shuttles unless you confirmed the ship."""
    chosen = [clean_ship(r.get("vessel")) for r in read_csv(config.WATCHLIST)]
    if any(chosen):
        return [name for name in dict.fromkeys(chosen) if name]
    skip, load = shuttles(), Counter()
    for s in shipments:
        start = s["atd"] or s["etd"]
        if s["vessel"] and (s["confirmed"] or s["vessel"] not in skip) and start <= now <= s["eta"] + timedelta(days=1):
            load[s["vessel"]] += len(s["containers"]) * (10 if s["confirmed"] else 1)
    return [name for name, _ in load.most_common(config.env_int("PILOT_SHIPS", 15))]


def line(points, limit=160):
    step = max(1, len(points) // limit)
    kept = points[::step] + ([points[-1]] if (len(points) - 1) % step else [])
    return [[round(a, 3), round(b, 3)] for a, b in kept]


def build(now: datetime | None = None, db=None) -> dict:
    now = now or datetime.now(UTC)
    own = db is None
    db = db or live.connect()
    try:
        shipments, problems = load_shipments()
        skip = shuttles()
        ids = {r["name"]: r for r in db.execute("SELECT * FROM ship")}
        out, lines = [], {}

        def shared(route):
            """Send each lane once; shipments refer to it by number."""
            if id(route) not in lines:
                lines[id(route)] = (len(lines), line(route.points))
            return lines[id(route)][0]

        for s in shipments:
            if not s["eta"] or not (s["atd"] or s["etd"]) or s["eta"] < now - timedelta(days=8):
                continue
            s["pol_xy"], s["pod_xy"] = locate(s["pol"]), locate(s["pod"])
            ship = ids.get(s["vessel"])
            seen = live.latest(db, ship["mmsi"]) if ship and ship["mmsi"] else None
            e = estimate.shipment(s, seen, s["vessel"] in skip and not s["confirmed"], now)
            item = {k: s[k] for k in ("id", "containers", "vessel", "voyage", "carrier", "pol", "pol_name", "pod",
                                      "pod_name", "confirmed")}
            item.update(status=e["status"], basis=e["basis"], notes=e["notes"], start=(s["atd"] or s["etd"]).isoformat(),
                        start_actual=bool(s["atd"]), eta=s["eta"].isoformat())
            if e["lat"] is not None:
                item.update(lat=round(e["lat"], 4), lon=round(e["lon"], 4), spread_nm=round(e["spread_nm"]),
                            knots=round(e["knots"], 1) if e["knots"] is not None else None, path=e["path"],
                            length_nm=e["length_nm"], line=shared(e["route"]))
                if e.get("own_eta"):
                    item["own_eta"] = e["own_eta"].isoformat()
                active, done = e.get("ship_route") or e["route"], e.get("ship_done_nm", e["done_nm"])
                if e["status"] == "at_sea" and done is not None:
                    item["band"] = line(active.between(done - e["spread_nm"], done + e["spread_nm"]), 60)
                if e.get("other"):
                    o = e["other"]
                    item["other"] = {"path": o["path"], "at": [round(x, 4) for x in o["at"]],
                                     "line": shared(o["route"])}
                if e.get("seen_at"):
                    item.update(seen_at=list(e["seen_at"]), age_h=round(e["age_h"], 1), mmsi=seen["mmsi"])
            out.append(item)
        watched = watchlist(shipments, now)
        month = db.execute("SELECT calls FROM usage WHERE month=?", (now.strftime("%Y-%m"),)).fetchone()
        return {"now": now.isoformat(), "shipments": out, "lines": [p for _, p in lines.values()], "problems": problems, "watched": watched,
                "unmatched": [{"vessel": n, "detail": ids[n]["detail"]} for n in watched
                              if n in ids and ids[n]["state"] != "ok"],
                "lookups": month["calls"] if month else 0}
    finally:
        if own:
            db.close()

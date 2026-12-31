"""Join shipments, your corrections and ship sightings into what the map shows."""
from __future__ import annotations

import csv
from collections import Counter
from datetime import datetime, time, timedelta, timezone

from . import accuracy, config, departures, estimate, lines as shipping, live, predict
from .extract import clean_ship, find_containers
from .ports import locate, port_name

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
    rows, problems = apply_updates(departures.apply(rows, moment))
    add_history(rows)
    return rows, problems


def add_history(rows: list[dict]) -> None:
    """Where the ETA cannot be used, say how long such trips have taken."""
    model = predict.load()
    for s in rows:
        start = s["atd"] or s["etd"]
        s["ends"] = s["eta"]
        if model is None or not start or not s["eta"] or s["confirmed"]:
            continue
        a, b = locate(s["pol"]), locate(s["pod"])
        choices = estimate.routes.options(a, b) if a and b else {}
        if choices and estimate.eta_problem(s, choices):
            s["model"] = model.days(s["pol"], s["pod"], s["carrier"], bool(s["vessel"]))
            if s["model"]:
                s["ends"] = start + timedelta(days=s["model"]["high"])


def apply_updates(rows: list[dict]) -> tuple[list[dict], list[str]]:
    """Move containers the shipping line has told us about onto their current leg.

    Blank cells keep the file's value. Containers with the same news stay
    together; updates for containers no longer in the file are left alone.
    """
    problems, wanted, fresh = [], {}, {}
    where = {box: row for row in rows for box in row["containers"]}
    for n, u in enumerate(read_csv(config.UPDATES), 2):
        boxes = find_containers(u.get("container"))
        if boxes:
            wanted[boxes[0]] = (n, u)
        else:
            problems.append(f"updates.csv line {n}: not a valid container number")
    for box, (n, u) in wanted.items():
        row = where.get(box)
        if row is None:
            continue
        new, bad = dict(row, confirmed=True, waiting=False, updated=u.get("updated") or "", final=row["pod_name"], eta_default=False), False
        for field, target in (("departed", "atd"), ("eta", "eta")):
            if (u.get(field) or "").strip():
                when = moment(u[field])
                bad = bad or when is None
                new[target] = when
        for field, code, label in (("from_port", "pol", "pol_name"), ("next_port", "pod", "pod_name")):
            value = (u.get(field) or "").strip().upper()
            if value and value != row[code]:
                bad = bad or locate(value) is None
                new[code], new[label] = value, port_name(value) or value
        if (u.get("vessel") or "").strip():
            ship = clean_ship(u["vessel"])
            if ship != row["vessel"]:
                new["vessel"], new["voyage"] = ship, ""
        if bad or not new["eta"] or new["eta"] <= (new["atd"] or new["etd"]):
            problems.append(f"updates.csv line {n}: a date or port code could not be used")
            continue
        row["containers"].remove(box)
        key = (row["id"], new["vessel"], new["pol"], new["pod"], new["atd"], new["eta"])
        if key in fresh:
            fresh[key]["containers"].append(box)
        else:
            fresh[key] = {**new, "containers": [box], "id": f"{row['id']}-{box}"}
    return [r for r in rows if r["containers"]] + list(fresh.values()), problems


def shuttles() -> set[str]:
    return {r["vessel"] for r in read_csv(config.VESSEL_INFO) if r["likely_shuttle"] == "1"}


def finished_ships(shipments, db, now: datetime) -> set[str]:
    """Ships whose last sighting shows they no longer carry any of our cargo.
    Looking them up again would waste the quota."""
    ids = {r["name"]: r["mmsi"] for r in db.execute("SELECT name, mmsi FROM ship WHERE mmsi IS NOT NULL")}
    useful, seen_any = set(), set()
    for s in shipments:
        if s["vessel"] not in ids or not s["eta"] or not (s["atd"] or s["etd"]):
            continue
        seen = live.latest(db, ids[s["vessel"]])
        if seen is None:
            continue
        seen_any.add(s["vessel"])
        s = {**s, "pol_xy": locate(s["pol"]), "pod_xy": locate(s["pod"])}
        e = estimate.shipment(s, seen, False, now)
        if e["status"] == "planned" or (e["status"] == "at_sea" and not {"ship_elsewhere", "ship_other_trip"} & set(e["notes"])):
            useful.add(s["vessel"])
    return seen_any - useful


def top_lines(shipments, now: datetime) -> list[str]:
    """The shipping lines carrying most of our containers on named ships now."""
    load = Counter()
    for s in shipments:
        start = s["atd"] or s["etd"]
        key = shipping.line_of(s["carrier"])
        if key and s["vessel"] and s["eta"] and start and start <= now <= s["ends"] + timedelta(days=1) and not s.get("waiting"):
            load[key] += len(s["containers"])
    return [key for key, _ in load.most_common(config.env_int("SHIPPING_LINES", 10))]


def doubt(item) -> str | None:
    """Why the container may not be on the ship in the file."""
    if item["confirmed"] or item["status"] != "at_sea":
        return None
    if {"ship_elsewhere", "ship_other_trip"} & set(item["notes"]):
        return "seen"
    return "likely" if "shuttle" in item["notes"] else None


def urgency(item) -> float:
    """How much a look at the line's tracking page would improve the map."""
    if item["confirmed"] or item["status"] != "at_sea":
        return 0.0
    weight = {"seen": 1.0, "likely": 0.8}.get(item["doubt"], 0.0)
    if not item["vessel"]:
        weight = 0.8
    if {"eta_placeholder", "eta_impossible"} & set(item["notes"]):
        weight += 0.4
    return round((weight + 0.1) * len(item["containers"]), 2)


def fleet(items, sightings, shown_lines, now: datetime, shared) -> list[dict]:
    """One entry per ship. A sighting always wins, even when the ship is on
    another trip: this is where the ship is, not where our containers are."""
    trips = {}
    for item in items:
        if item["vessel"] and item["status"] == "at_sea":
            trips.setdefault(item["vessel"], []).append(item)
    ships = []
    for name, mine in trips.items():
        if not any(i["line_id"] in shown_lines for i in mine):
            continue
        # Without a sighting the ship is most likely on its latest sailing.
        main = max(mine, key=lambda i: (i["start"], len(i["containers"])))
        load = Counter()
        for i in mine:
            if i["line_id"] in shown_lines:      # the rest was booked through agents
                load[i["line_id"]] += len(i["containers"])
        ship = {"name": name, "line": load.most_common(1)[0][0], "trips": [i["id"] for i in mine], "main": main["id"],
                "boxes": sum(len(i["containers"]) for i in mine), "left": all(i["doubt"] for i in mine)}
        seen = sightings.get(name)
        if seen and now - seen["time"] < timedelta(days=10):
            p = estimate.project_ship(seen, seen["dest_xy"], seen["eta"], config.SHIP_ETA_ERR_H, now)
            route = p["route"]
            ship.update(lat=round(p["lat"], 4), lon=round(p["lon"], 4), age_h=round(p["age_h"], 1), mmsi=seen["mmsi"],
                        seen_at=[seen["lat"], seen["lon"]], destination=port_name(seen["dest_code"]) or seen["destination"], spread_nm=round(p["spread_nm"]),
                        basis="seen" if p["age_h"] <= config.FRESH_H else "projected",
                        moving=not p["stopped"] and not (route and p["done_nm"] >= route.length - 1),
                        course=round(route.course(p["done_nm"]) if route else seen.get("cog") or 0),
                        eta=seen["eta"].isoformat() if seen["eta"] else None,
                        on_trip=[i["id"] for i in mine if i["basis"] != "schedule"])
            if route is None and seen["dest_xy"] and not p["stopped"]:
                route = next(iter(estimate.routes.options((seen["lat"], seen["lon"]), seen["dest_xy"]).values()), None)
            if route is not None:
                ship["ahead"] = shared(route)
        else:
            ship.update(lat=main["lat"], lon=main["lon"], basis="schedule", moving=main["moving"], course=main["course"],
                        spread_nm=main["spread_nm"])
        ships.append(ship)
    return ships


def watchlist(shipments, now: datetime, finished=frozenset()) -> list[str]:
    """Ships worth a lookup, best first: your list, else the ships carrying the
    most containers now, leaving out shuttles unless you confirmed the ship."""
    chosen = [clean_ship(r.get("vessel")) for r in read_csv(config.WATCHLIST)]
    if any(chosen):
        return [name for name in dict.fromkeys(chosen) if name]
    skip, load, wanted = shuttles(), Counter(), set(top_lines(shipments, now))
    for s in shipments:
        start = s["atd"] or s["etd"]
        if shipping.line_of(s["carrier"]) not in wanted or s["vessel"] in finished or s.get("waiting") or (s["eta"] - start).days > config.MAX_TRIP_DAYS:
            continue
        if s["vessel"] and (s["confirmed"] or s["vessel"] not in skip) and start <= now <= s["ends"] + timedelta(days=1):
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
        out, lines, sightings = [], {}, {}
        wider = accuracy.widen(db)

        def shared(route):
            """Send each lane once; shipments refer to it by number."""
            if id(route) not in lines:
                lines[id(route)] = (len(lines), line(route.points))
            return lines[id(route)][0]

        for s in shipments:
            if not s["eta"] or not (s["atd"] or s["etd"]) or s["ends"] < now - timedelta(days=8):
                continue
            s["pol_xy"], s["pod_xy"] = locate(s["pol"]), locate(s["pod"])
            ship = ids.get(s["vessel"])
            seen = live.latest(db, ship["mmsi"]) if ship and ship["mmsi"] else None
            if seen:
                sightings[s["vessel"]] = seen
            e = estimate.shipment(s, seen, s["vessel"] in skip and not s["confirmed"], now, wider)
            item = {k: s[k] for k in ("id", "containers", "vessel", "voyage", "carrier", "pol", "pol_name", "pod",
                                      "pod_name", "confirmed")}
            item.update(line_id=shipping.line_of(s["carrier"]), status=e["status"], basis=e["basis"], notes=e["notes"], start=(s["atd"] or s["etd"]).isoformat(),
                        start_actual=bool(s["atd"]), eta=s["eta"].isoformat(), updated=s.get("updated"), final=s.get("final"))
            item.update(mbl=(s.get("mbl") or "").split(), checked=s.get("checked"), left_checked=bool(s.get("left_checked")),
                        check=departures.due(s, now), planned=s["etd"].isoformat() if s["etd"] else None)
            if e.get("learned"):
                item["learned"] = {k: round(v) for k, v in e["learned"].items()}
            item["track"] = shipping.tracking(item["line_id"], item["containers"])
            item["doubt"] = doubt(item)
            item["urgency"] = urgency(item)
            if e["lat"] is not None:
                item.update(lat=round(e["lat"], 4), lon=round(e["lon"], 4), spread_nm=round(e["spread_nm"]),
                            knots=round(e["knots"], 1) if e["knots"] is not None else None, path=e["path"],
                            length_nm=e["length_nm"], line=shared(e["route"]))
                if e.get("own_eta"):
                    item["own_eta"] = e["own_eta"].isoformat()
                along = e["done_nm"]
                if along is None:
                    along = e["route"].nearest((e["lat"], e["lon"]))[1]
                item.update(done=round(along / max(e["route"].length, 1), 4), course=round(e["route"].course(along)),
                            moving=along < e["route"].length - 1)
                active, done = e.get("ship_route") or e["route"], e.get("ship_done_nm", e["done_nm"])
                if e["status"] == "at_sea" and done is not None:
                    low, high = e.get("reach") or (done - e["spread_nm"], done + e["spread_nm"])
                    item["band"] = line(active.between(low, high), 60)
                    if e.get("reach"):
                        item["reach"] = [round(low), round(high)]
                if e.get("other"):
                    o = e["other"]
                    item["other"] = {"path": o["path"], "at": [round(x, 4) for x in o["at"]],
                                     "line": shared(o["route"])}
                if e.get("seen_at"):
                    item.update(seen_at=list(e["seen_at"]), age_h=round(e["age_h"], 1), mmsi=seen["mmsi"])
            out.append(item)
        shown = top_lines(shipments, now)
        ships = fleet(out, sightings, set(shown), now, shared)
        watched = watchlist(shipments, now, finished_ships(shipments, db, now))
        return {"now": now.isoformat(), "shipments": out, "ships": ships, "carriers": [shipping.INFO[k] for k in shown],
                "lines": [p for _, p in lines.values()], "problems": problems, "watched": watched,
                "unmatched": [{"vessel": n, "detail": ids[n]["detail"]} for n in watched
                              if n in ids and ids[n]["state"] != "ok"],
                "lookups": live.lookups_used(db, now)[0], "accuracy": accuracy.report(db),
                "model": getattr(predict.load(), "info", None)}
    finally:
        if own:
            db.close()

"""Work out where each shipment probably is.

Three kinds of answer, never mixed up on the map:
  * from a real sighting of the ship (AIS), moved forward along the lane
  * from the schedule alone (ETD, ETA and the lane)
  * from how long your past trips took, when the ETA is unusable
"""
from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone

from . import config as c
from . import routes

UTC = timezone.utc


def hours(delta: timedelta) -> float:
    return delta.total_seconds() / 3600


def pick_route(options: dict, total_h: float):
    """Choose Suez or Cape by which gives the more ordinary speed.

    Returns (name, route, other_name, other_route). The other route is given
    only when the dates fit both, so the map can admit the doubt.
    """
    names = [n for n in options if options[n].length / total_h <= c.MAX_KNOTS] or list(options)[:1]
    if len(names) == 1:
        return names[0], options[names[0]], None, None
    speed = {n: options[n].length / total_h for n in names}
    ranked = sorted(names, key=lambda n: abs(math.log(max(speed[n], 0.1) / 14.0)))
    best, other = ranked[0], ranked[1]
    unsure = 7.0 <= speed[other] <= 20.0
    return best, options[best], other if unsure else None, options[other] if unsure else None


def exactly_one_month(start, eta) -> bool:
    return start.day == eta.day and (eta.year * 12 + eta.month) - (start.year * 12 + start.month) == 1


def eta_problem(s: dict, choices: dict) -> str | None:
    """Why the ETA in the file cannot be used, or None."""
    start, eta = s["atd"] or s["etd"], s["eta"]
    if s.get("confirmed"):
        return None
    if s.get("eta_default") or exactly_one_month(start, eta):
        return "eta_placeholder"
    shortest = min(r.length for r in choices.values())
    return "eta_impossible" if shortest / max(hours(eta - start), 1.0) > c.MAX_KNOTS else None


def along_history(route, start, now, trip: dict, start_err_h):
    """Distance run if this trip takes as long as past ones, with the 80% range."""
    gone = max(hours(now - start), 0.0) / 24
    knots = route.length / (trip["mid"] * 24)
    fastest = gone * 24 * c.MAX_KNOTS        # matters when the ship may be on the longer way round
    share = lambda days: min(gone / days * route.length, route.length, fastest)
    slip = knots * start_err_h
    return share(trip["mid"]), max(share(trip["high"]) - slip, 0.0), min(share(trip["low"]) + slip, route.length), knots


def along_speed(route, start, now, start_err_h, pace_err):
    """Distance run at an ordinary speed, for a trip whose ETA is unusable."""
    done = min(max(hours(now - start), 0.0) * c.DEFAULT_KNOTS, route.length)
    return done, c.DEFAULT_KNOTS * start_err_h + pace_err * done, c.DEFAULT_KNOTS


def along_schedule(route, start, end, now, start_err_h, end_err_h, pace_err):
    """Distance run, and its uncertainty, for a trip known only by its dates."""
    total = max(hours(end - start), 1.0)
    f = min(max(hours(now - start) / total, 0.0), 1.0)
    knots = route.length / total
    spread = knots * ((1 - f) * start_err_h + f * end_err_h) + pace_err * route.length * 4 * f * (1 - f)
    return f * route.length, spread, knots


def project_ship(sighting: dict, dest, dest_eta, eta_err_h: float, now) -> dict:
    """Move a sighted ship forward along the lane to its next port."""
    here = (sighting["lat"], sighting["lon"])
    age = max(hours(now - sighting["time"]), 0.0)
    out = {"lat": here[0], "lon": here[1], "age_h": age, "spread_nm": 1.0, "knots": sighting.get("sog"),
           "route": None, "done_nm": 0.0, "stopped": False}
    if sighting.get("nav_status") in (1, 5) or (sighting.get("sog") is not None and sighting["sog"] < 1.0):
        # Berthed or at anchor. We cannot know when it left, so leave it there.
        out["stopped"] = True
        out["spread_nm"] = max(1.0, c.DEFAULT_KNOTS * (age - 12))
        return out
    if age <= c.FRESH_H or dest is None:
        out["spread_nm"] = max(1.0, age * (sighting.get("sog") or c.DEFAULT_KNOTS))
        return out
    choices = routes.options(here, dest)
    if not choices:
        out["spread_nm"] = age * c.DEFAULT_KNOTS
        return out
    left_h = hours(dest_eta - sighting["time"]) if dest_eta else 0
    if left_h > 1:
        _, route, _, _ = pick_route(choices, left_h)
        needed = route.length / left_h
    else:
        route = next(iter(choices.values()))
        needed = None
    if needed is not None and c.MIN_KNOTS <= needed <= c.MAX_KNOTS:
        knots = needed
        # Pinned at both ends: error grows from the sighting, then shrinks
        # towards the ETA.
        spread = min(c.SHIP_SPEED_ERR * age, c.SHIP_SPEED_ERR * max(left_h - age, 0) + knots * eta_err_h)
    else:
        sog = sighting.get("sog") or 0
        knots = sog if sog >= c.MIN_KNOTS else c.DEFAULT_KNOTS
        spread = c.SHIP_SPEED_ERR * 1.5 * age
    done = min(knots * age, route.length)
    lat, lon = route.at(done)
    out.update(lat=lat, lon=lon, knots=knots, spread_nm=max(spread, 1.0), route=route, done_nm=done)
    return out


def shipment(s: dict, sighting: dict | None, shuttle: bool, now: datetime, widen: float = 1.0) -> dict:
    """Estimate one shipment group. `s` holds datetimes and port coordinates."""
    start, eta = s["atd"] or s["etd"], s["eta"]
    out = {"status": "at_sea", "basis": "schedule", "notes": [], "lat": None, "lon": None}
    if now < start:
        out["status"] = "planned"
    elif now >= eta + timedelta(days=1):
        out["status"] = "due"
    if s.get("waiting"):
        out["status"] = "waiting"      # checked: still in India
        return out
    if (eta - start).days > c.MAX_TRIP_DAYS:
        out["status"] = "unmapped"
        out["notes"].append("bad_dates")
        return out
    if not s["pol_xy"] or not s["pod_xy"]:
        out["status"] = "unmapped"
        out["notes"].append("unmapped")
        return out
    choices = routes.options(s["pol_xy"], s["pod_xy"])
    if not choices:
        out["status"] = "unmapped"
        out["notes"].append("unmapped")
        return out
    pace = c.PACE_ERR_TRANSSHIP if shuttle or not s["vessel"] else c.PACE_ERR
    start_err = c.DEPARTED_ERR_H if s["atd"] else c.DEPARTURE_ERR_H
    eta_err = c.LINE_ETA_ERR_H if s.get("confirmed") else c.ETA_ERR_H
    trip_h = max(hours(eta - start), 1.0)
    problem, trip, reach = eta_problem(s, choices), s.get("model"), None
    if problem and trip:
        out["notes"].append(problem)
        eta_ok = False
        name, route, other_name, other = pick_route(choices, trip["mid"] * 24)
        run = lambda r: (along_history(r, start, now, trip, start_err)[0], 0.0, r.length / (trip["mid"] * 24))
        _, low, high, _ = along_history(route, start, now, trip, start_err)
        reach = (low, high)
        out.update(own_eta=start + timedelta(days=trip["mid"]), learned=trip)
        if now >= start:
            out["status"] = "at_sea" if now < start + timedelta(days=trip["high"]) else "due"
    elif problem:
        # The ETA says nothing, so it cannot choose between Suez and the Cape
        # either: show the shorter way and admit the other.
        out["notes"].append(problem)
        eta_ok = False
        name, route = next(iter(choices.items()))
        other_name = "cape" if "cape" in choices else None
        other = choices.get("cape")
        run = lambda r: along_speed(r, start, now, start_err, max(pace, 0.2))
        out["own_eta"] = start + timedelta(hours=route.length / c.DEFAULT_KNOTS)
    else:
        eta_ok = True
        name, route, other_name, other = pick_route(choices, trip_h)
        run = lambda r: along_schedule(r, start, eta, now, start_err, eta_err, pace)
    done, spread, knots = run(route)
    spread = min(spread * (1.0 if s.get("confirmed") else widen), route.length / 2)
    if reach:
        spread = max(done - reach[0], reach[1] - done)
        out["reach"] = reach
    lat, lon = route.at(done)
    out.update(lat=lat, lon=lon, path=name, length_nm=round(route.length), done_nm=done, spread_nm=spread,
               knots=knots, route=route)
    if eta_ok and knots < 6:
        out["notes"].append("slow")
    if other is not None:
        other_done, _, _ = run(other)
        out["other"] = {"path": other_name, "at": other.at(other_done), "route": other}
        out["notes"].append("route_unsure")
    if out["status"] != "at_sea":
        return out
    if shuttle:
        out["notes"].append("shuttle")
    if not s["vessel"]:
        out["notes"].append("no_ship")

    if not sighting:
        return out
    if not (start - timedelta(days=1) <= sighting["time"] <= now + timedelta(hours=1)):
        out["notes"].append("sighting_old")
        return out
    if shuttle:
        # The box has probably changed ship; its first ship's position would mislead.
        return out
    here = (sighting["lat"], sighting["lon"])
    lanes = [route] + ([other] if other is not None else [])
    near = min(lanes, key=lambda r: r.distance_from(here))
    if near.distance_from(here) > c.OFF_ROUTE_NM:
        out["notes"].append("ship_elsewhere")
        return out
    if sighting.get("dest_xy") and sighting["time"] - start > timedelta(days=7):
        # A week out, the ship's next port must lie further along the lane.
        # If not, it has finished this trip and is on another one.
        if near.nearest(sighting["dest_xy"])[1] < near.nearest(here)[1] + 50:
            out["notes"].append("ship_other_trip")
            return out
    dest, dest_eta, err = s["pod_xy"], eta if eta_ok else None, eta_err
    if sighting.get("dest_xy") and sighting.get("eta") and sighting["eta"] > sighting["time"]:
        dest, dest_eta, err = sighting["dest_xy"], sighting["eta"], c.SHIP_ETA_ERR_H
    ship = project_ship(sighting, dest, dest_eta, err, now)
    out.pop("reach", None)      # a sighting beats the averages
    out.update(lat=ship["lat"], lon=ship["lon"], spread_nm=ship["spread_nm"], knots=ship["knots"],
               basis="seen" if ship["age_h"] <= c.FRESH_H else "projected", age_h=ship["age_h"],
               seen_at=here, route=near, done_nm=None)
    if ship["route"] is not None:
        out.update(ship_route=ship["route"], ship_done_nm=ship["done_nm"])
    if ship["stopped"]:
        out["notes"].append("stopped")
    if near is not route:
        out["path"], out["length_nm"] = other_name, round(near.length)
    if other is not None and max(r.distance_from(here) for r in lanes) > c.OFF_ROUTE_NM / 2:
        # The sighting itself shows which way the ship went.
        out["notes"].remove("route_unsure")
        out.pop("other")
    return out

"""What a shipping line's tracking page says now, typed in through the app.

Kept in data/updates.csv so it can also be edited in Excel.
"""
from __future__ import annotations

import csv
import os
import threading
from datetime import date, datetime, timedelta

from . import config, routes
from .extract import clean_ship, find_containers
from .ports import find_port, locate

FIELDS = ["container", "vessel", "from_port", "departed", "next_port", "eta", "updated"]
_lock = threading.Lock()


class Rejected(ValueError):
    """A message the person can act on."""


def read() -> list[dict]:
    if not config.UPDATES.exists():
        return []
    with open(config.UPDATES, newline="", encoding="utf-8-sig") as fh:
        return [{k: (r.get(k) or "").strip() for k in FIELDS} for r in csv.DictReader(fh)]


def _write(rows: list[dict]) -> None:
    config.DATA.mkdir(exist_ok=True)
    temp = config.UPDATES.with_suffix(".tmp")
    with open(temp, "w", newline="", encoding="utf-8") as fh:
        out = csv.DictWriter(fh, FIELDS)
        out.writeheader()
        out.writerows(rows)
    try:
        os.replace(temp, config.UPDATES)
    except PermissionError:
        temp.unlink(missing_ok=True)
        raise Rejected("updates.csv is open in another program, probably Excel. Close it and save again.") from None


def _day(value, label: str) -> date | None:
    value = str(value or "").strip()
    if not value:
        return None
    try:
        return datetime.strptime(value, "%Y-%m-%d").date()
    except ValueError:
        raise Rejected(f"{label} is not a date.") from None


def _port(value, label: str) -> str:
    value = str(value or "").strip()
    if not value:
        return ""
    code = find_port(value)
    if not code:
        raise Rejected(f"{label}: no seaport called \u201c{value}\u201d. Pick one from the suggestions, or type its code, such as LKCMB.")
    return code


def _boxes(values) -> list[str]:
    boxes = [b for v in (values if isinstance(values, list) else []) for b in find_containers(v)]
    if not boxes:
        raise Rejected("Choose at least one container.")
    return list(dict.fromkeys(boxes))


def save(form: dict, shipments: list[dict], today: date | None = None) -> list[str]:
    """Check the form and store it for each chosen container."""
    today = today or date.today()
    boxes = _boxes(form.get("containers"))
    ship = clean_ship(form.get("vessel"))
    if not ship:
        raise Rejected("Type the name of the ship the container is on now.")
    start_code, next_code = _port(form.get("from_port"), "Left port"), _port(form.get("next_port"), "Next port")
    left, eta = _day(form.get("departed"), "Left on"), _day(form.get("eta"), "ETA")
    if not next_code:
        raise Rejected("Type the next port.")
    if not eta:
        raise Rejected("Type the ETA at the next port.")
    if bool(start_code) != bool(left):
        raise Rejected("Fill in both the port it left and the date, or leave both empty.")
    rows = {b: s for s in shipments for b in s["containers"]}
    for box in boxes:
        s = rows.get(box)
        if s is None:
            raise Rejected(f"{box} is not among the current shipments.")
        begin = left or (s["atd"] or s["etd"]).date()
        if eta <= begin:
            raise Rejected("The ETA must be after the ship left.")
        if (eta - begin).days > config.MAX_TRIP_DAYS or eta > today + timedelta(days=config.MAX_TRIP_DAYS):
            raise Rejected("That ETA is too far away. Check the year.")
        a, b = locate(start_code or s["pol"]), locate(next_code)
        if a and b:
            lanes = routes.options(a, b)
            # Dates have no hour, so allow one day of slack.
            if lanes and min(r.length for r in lanes.values()) / (((eta - begin).days + 1) * 24) > config.MAX_KNOTS:
                raise Rejected("No ship could cover that distance by the ETA. Check the dates and ports.")
    new = {"vessel": ship, "from_port": start_code, "departed": left.isoformat() if left else "",
           "next_port": next_code, "eta": eta.isoformat(), "updated": today.isoformat()}
    with _lock:
        chosen = set(boxes)
        keep = [r for r in read() if not chosen & set(find_containers(r["container"]))]
        _write(keep + [{"container": b, **new} for b in boxes])
    return boxes


def remove(form: dict) -> list[str]:
    boxes = _boxes(form.get("containers"))
    with _lock:
        _write([r for r in read() if not set(boxes) & set(find_containers(r["container"]))])
    return boxes

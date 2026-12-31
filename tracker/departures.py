"""Has the container left India? What the Logistics Data Bank (ldb.co.in) shows.

Kept in data/departures.csv, one line per container.
"""
from __future__ import annotations

import csv
import os
import threading
from datetime import date, datetime, timedelta

from . import config
from .extract import find_containers
from .updates import Rejected, _boxes, _day

FIELDS = ["container", "left_on", "checked"]      # left_on is empty when it had not left
RECHECK = timedelta(days=2)
_lock = threading.Lock()


def read() -> dict[str, dict]:
    if not config.DEPARTURES.exists():
        return {}
    out = {}
    with open(config.DEPARTURES, newline="", encoding="utf-8-sig") as fh:
        for r in csv.DictReader(fh):
            boxes = find_containers(r.get("container"))
            if boxes:
                out[boxes[0]] = {k: (r.get(k) or "").strip() for k in FIELDS} | {"container": boxes[0]}
    return out


def _write(rows) -> None:
    config.DATA.mkdir(exist_ok=True)
    temp = config.DEPARTURES.with_suffix(".tmp")
    with open(temp, "w", newline="", encoding="utf-8") as fh:
        out = csv.DictWriter(fh, FIELDS)
        out.writeheader()
        out.writerows(rows)
    try:
        os.replace(temp, config.DEPARTURES)
    except PermissionError:
        temp.unlink(missing_ok=True)
        raise Rejected("departures.csv is open in another program, probably Excel. Close it and save again.") from None


def save(form: dict, shipments: list[dict], today: date | None = None) -> list[str]:
    """Store a list of answers: a date it left, or `waiting`, for each shipment."""
    today = today or date.today()
    known = {b: s for s in shipments for b in s["containers"]}
    fresh = {}
    for answer in form.get("rows") if isinstance(form.get("rows"), list) else []:
        if not isinstance(answer, dict):
            raise Rejected("The form could not be read.")
        boxes, left = _boxes(answer.get("containers")), _day(answer.get("left_on"), "Left on")
        if left and answer.get("waiting"):
            raise Rejected(f"{boxes[0]}: choose a date or \u201cNot left\u201d, not both.")
        if not left and not answer.get("waiting"):
            continue
        for box in boxes:
            s = known.get(box)
            if s is None:
                raise Rejected(f"{box} is not among the current shipments.")
            if left:
                if left > today:
                    raise Rejected(f"{box}: the date it left is in the future.")
                planned = (s["etd"] or s["atd"]).date()
                if abs((left - planned).days) > 60:
                    raise Rejected(f"{box}: that is more than 60 days from the planned date, {planned:%d %b %Y}. Check the date.")
            fresh[box] = {"container": box, "left_on": left.isoformat() if left else "", "checked": today.isoformat()}
    if not fresh:
        raise Rejected("Fill in at least one shipment.")
    with _lock:
        _write(list({**read(), **fresh}.values()))
    return list(fresh)


def remove(form: dict) -> list[str]:
    boxes = _boxes(form.get("containers"))
    with _lock:
        _write([r for b, r in read().items() if b not in boxes])
    return boxes


def apply(rows: list[dict], moment) -> list[dict]:
    """Give shipments their real departure. Containers of one shipment with
    different answers are shown apart."""
    checks, out = read(), []
    for row in rows:
        groups = {}
        for box in row["containers"]:
            c = checks.get(box)
            groups.setdefault((c["left_on"], c["checked"]) if c else None, []).append(box)
        for answer, boxes in groups.items():
            new = {**row, "containers": boxes}
            if len(groups) > 1:
                new["id"] = f"{row['id']}-{boxes[0]}" if answer else row["id"]
            if answer:
                left = moment(answer[0])
                new["checked"] = answer[1]
                if left:
                    new.update(atd=left, left_checked=True)
                elif not row["atd"]:
                    new["waiting"] = True
            out.append(new)
    return out


def due(s: dict, now: datetime) -> bool:
    """Is this shipment worth looking up now?"""
    if s["confirmed"] or s["atd"] or not s["etd"] or not now - timedelta(days=45) <= s["etd"] <= now:
        return False
    if s.get("waiting"):
        try:
            return now.date() - date.fromisoformat(s["checked"]) >= RECHECK
        except ValueError:
            return True
    return True

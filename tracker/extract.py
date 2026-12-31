"""Read the job workbook and keep only what tracking needs.

Customer names, addresses and money never leave the workbook: the output holds
containers, master BL, ship, voyage, carrier, ports and dates only.

Only exports from India are kept, unless EXPORTS_ONLY=0 is set in .env.
"""
from __future__ import annotations

import csv
import os
import re
from collections import defaultdict
from datetime import date, datetime, timedelta

from . import config

COLUMNS = ["SEGMENT NAME", "CONTAINER NO", "VESSEL NAME", "FLIGHT NO", "CARRIER NAME", "POL",
           "POL PORT NAME", "POD", "POD PORT NAME", "ETD", "ETA", "ATD", "ATA", "FDC REGION NAME"]
OPTIONAL = ["MAWB/OBL NO"]
FIELDS = ["id", "containers", "vessel", "voyage", "carrier", "pol", "pol_name", "pod", "pod_name",
          "etd", "eta", "atd", "ata", "mbl"]
LETTERS = {}
_n = 10
for _c in "ABCDEFGHIJKLMNOPQRSTUVWXYZ":
    if _n % 11 == 0:
        _n += 1
    LETTERS[_c] = _n
    _n += 1
NOT_A_SHIP = re.compile(r"DUMMY|^(TBA|TBN|NA|AIR|NIL|TEST|X+|OCEAN VESSEL|BENGAL TIGER LINE)$")


def valid_container(number: str) -> bool:
    """ISO 6346 check digit."""
    total = sum((LETTERS[c] if c.isalpha() else int(c)) * 2 ** i for i, c in enumerate(number[:10]))
    return total % 11 % 10 == int(number[10])


def find_containers(text) -> list[str]:
    joined = re.sub(r"[ \-]", "", str(text or "").upper())
    found = re.findall(r"[A-Z]{3}[UJZ]\d{7}(?!\d)", joined)
    return list(dict.fromkeys(c for c in found if valid_container(c)))


def clean_ship(name) -> str:
    name = re.sub(r"\s+", " ", str(name or "")).strip().upper()
    name = re.sub(r"^(M\.?V\.?|M/V)\s+", "", name)
    if len(re.sub(r"[^A-Z]", "", name)) < 3 or NOT_A_SHIP.search(name):
        return ""
    return name


def as_date(value) -> date | None:
    if isinstance(value, datetime):
        value = value.date()
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value.strip()).date()
        except ValueError:
            return None
    # The file holds a few typing errors such as 2002 and 2036.
    return value if isinstance(value, date) and 2024 <= value.year <= 2028 else None


def text(value) -> str:
    return re.sub(r"\s+", " ", str(value if value is not None else "")).strip()


def is_export(pol: str, pod: str) -> bool:
    return pol[:2] == "IN" and pod[:2] not in ("IN", "")


def clean_bl(value) -> str:
    """A master BL number, or "" for notes and placeholders."""
    number = re.sub(r"[^A-Z0-9]", "", str(value or "").upper())
    return number if 8 <= len(number) <= 20 and re.search(r"\d{4}", number) else ""


def default_eta(start: date, eta: date) -> bool:
    """Exactly a month on, or a month-end: dates people type to fill the box."""
    month_later = start.day == eta.day and (eta.year * 12 + eta.month) - (start.year * 12 + start.month) == 1
    return month_later or (eta + timedelta(1)).day == 1


def read_rows(path):
    from openpyxl import load_workbook

    book = load_workbook(path, read_only=True, data_only=True)
    rows = book.worksheets[0].iter_rows(values_only=True)
    header = [text(h).upper() for h in next(rows)]
    missing = [c for c in COLUMNS if c not in header]
    if missing:
        raise SystemExit(f"These columns are missing from the workbook: {', '.join(missing)}")
    index = {c: header.index(c) for c in COLUMNS + OPTIONAL if c in header}
    for row in rows:
        yield {c: row[i] if i < len(row) else None for c, i in index.items()}


def shuttle_ships(rows, today: date) -> dict[str, dict]:
    """Spot ships that only do the first leg to a hub port.

    Signs: five or more separate sailings in 120 days, or one voyage carrying
    cargo for two or more world regions.
    """
    sailings, regions = defaultdict(set), defaultdict(lambda: defaultdict(set))
    for r in rows:
        if not r["ship"] or not r["etd"] or not (today - timedelta(120) <= r["etd"] <= today + timedelta(14)):
            continue
        sailings[r["ship"]].add(r["etd"])
        if r["voyage"] and r["region"]:
            regions[r["ship"]][r["voyage"]].add(r["region"])
    result = {}
    for ship, dates in sailings.items():
        count, last = 0, None
        for day in sorted(dates):
            if last is None or (day - last).days >= 4:
                count, last = count + 1, day
        spread = max((len(v) for v in regions[ship].values()), default=0)
        result[ship] = {"sailings": count, "regions": spread, "shuttle": count >= 5 or spread >= 2}
    return result


def log_changes(best: dict, today: date) -> None:
    """Keep what the workbook used to say. It overwrites its own dates, and the
    old ones are what shows how far a first ETA can be trusted."""
    if not config.SHIPMENTS.exists():
        return
    with open(config.SHIPMENTS, newline="", encoding="utf-8") as fh:
        before = {box: r for r in csv.DictReader(fh) for box in r["containers"].split()}
    changed = []
    for box, item in best.items():
        old, new = before.get(box), item["row"]
        if old and (old["pol"], old["pod"]) == (new["pol"], new["pod"]):
            for field, value in (("vessel", new["ship"]), ("etd", new["etd"]), ("eta", new["eta"]), ("atd", new["atd"])):
                if (old[field] or "") != str(value or ""):
                    changed.append([today, box, field, old[field], value or ""])
    if changed:
        fresh = not config.HISTORY.exists()
        with open(config.HISTORY, "a", newline="", encoding="utf-8") as fh:
            out = csv.writer(fh)
            if fresh:
                out.writerow(["seen", "container", "field", "was", "now"])
            out.writerows(changed)


def extract(path, today: date | None = None) -> dict:
    today = today or date.today()
    sea, total = [], 0
    for r in read_rows(path):
        total += 1
        if "SEA" not in text(r["SEGMENT NAME"]).upper():
            continue
        sea.append({
            "containers": find_containers(r["CONTAINER NO"]), "ship": clean_ship(r["VESSEL NAME"]),
            "voyage": text(r["FLIGHT NO"]).upper().strip("-"), "carrier": text(r["CARRIER NAME"]),
            "pol": text(r["POL"]).upper(), "pol_name": text(r["POL PORT NAME"]),
            "pod": text(r["POD"]).upper(), "pod_name": text(r["POD PORT NAME"]),
            "etd": as_date(r["ETD"]), "eta": as_date(r["ETA"]), "atd": as_date(r["ATD"]),
            "ata": as_date(r["ATA"]), "region": text(r["FDC REGION NAME"]),
            "mbl": clean_bl(r.get("MAWB/OBL NO"))})
    ships = shuttle_ships(sea, today)

    exports_only = os.environ.get("EXPORTS_ONLY", "1").strip() != "0"
    counts = defaultdict(int)
    best: dict[str, dict] = {}
    for r in sea:
        if exports_only and not is_export(r["pol"], r["pod"]):
            counts["not an export from India"] += 1
            continue
        start = r["atd"] or r["etd"]
        if not (start and r["eta"]):
            counts["no dates"] += 1
            continue
        if r["ata"] or start > today + timedelta(14):
            continue
        # A default ETA that has passed does not mean the ship has arrived.
        if r["eta"] < today - timedelta(7) and not (default_eta(start, r["eta"]) and start > today - timedelta(60)):
            continue
        counts["in window"] += 1
        if r["eta"] <= start:
            counts["ETA not after ETD"] += 1
            continue
        if not r["containers"]:
            counts["no valid container"] += 1
            continue
        # The same box often appears twice (freight job and clearance job).
        # Keep the row that says most, then the latest sailing.
        rank = (bool(r["ship"]), bool(r["atd"]), start)
        for box in r["containers"]:
            if box not in best or rank > best[box]["rank"]:
                best[box] = {"rank": rank, "row": r}
    groups, bills = defaultdict(list), defaultdict(dict)
    for box, item in best.items():
        r = item["row"]
        key = (r["ship"], r["voyage"], r["carrier"], r["pol"], r["pol_name"], r["pod"], r["pod_name"],
               r["etd"], r["eta"], r["atd"], r["ata"])
        groups[key].append(box)
        if r["mbl"]:
            bills[key][r["mbl"]] = True

    config.DATA.mkdir(exist_ok=True)
    log_changes(best, today)
    with open(config.SHIPMENTS, "w", newline="", encoding="utf-8") as fh:
        out = csv.writer(fh)
        out.writerow(FIELDS)
        for n, (key, boxes) in enumerate(sorted(groups.items(), key=lambda g: str(g[0])), 1):
            ship, voyage, carrier, pol, pol_name, pod, pod_name, etd, eta, atd, ata = key
            out.writerow([n, " ".join(sorted(boxes)), ship, voyage, carrier, pol, pol_name, pod, pod_name,
                          etd or "", eta or "", atd or "", ata or "", " ".join(bills[key])])
    current = {k[0] for k in groups if k[0]}
    with open(config.VESSEL_INFO, "w", newline="", encoding="utf-8") as fh:
        out = csv.writer(fh)
        out.writerow(["vessel", "sailings_120d", "regions_per_voyage", "likely_shuttle"])
        for ship in sorted(current):
            info = ships.get(ship, {"sailings": 1, "regions": 0, "shuttle": False})
            out.writerow([ship, info["sailings"], info["regions"], int(info["shuttle"])])
    return {"rows": total, "sea rows": len(sea), **counts, "containers": len(best),
            "shipment groups": len(groups), "ships": len(current),
            "likely shuttle ships": sum(ships.get(s, {}).get("shuttle", False) for s in current)}

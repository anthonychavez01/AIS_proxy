"""Read the job workbook and keep only what tracking needs.

Customer names, addresses and money never leave the workbook: the output holds
containers, ship, voyage, carrier, ports and dates only.
"""
from __future__ import annotations

import csv
import re
from collections import defaultdict
from datetime import date, datetime, timedelta

from . import config

COLUMNS = ["SEGMENT NAME", "CONTAINER NO", "VESSEL NAME", "FLIGHT NO", "CARRIER NAME", "POL",
           "POL PORT NAME", "POD", "POD PORT NAME", "ETD", "ETA", "ATD", "ATA", "FDC REGION NAME"]
FIELDS = ["id", "containers", "vessel", "voyage", "carrier", "pol", "pol_name", "pod", "pod_name",
          "etd", "eta", "atd", "ata"]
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


def read_rows(path):
    from openpyxl import load_workbook

    book = load_workbook(path, read_only=True, data_only=True)
    rows = book.worksheets[0].iter_rows(values_only=True)
    header = [text(h).upper() for h in next(rows)]
    missing = [c for c in COLUMNS if c not in header]
    if missing:
        raise SystemExit(f"These columns are missing from the workbook: {', '.join(missing)}")
    index = {c: header.index(c) for c in COLUMNS}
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
            "ata": as_date(r["ATA"]), "region": text(r["FDC REGION NAME"])})
    ships = shuttle_ships(sea, today)

    counts = defaultdict(int)
    best: dict[str, dict] = {}
    for r in sea:
        start = r["atd"] or r["etd"]
        if not (start and r["eta"]):
            counts["no dates"] += 1
            continue
        if r["ata"] or r["eta"] < today - timedelta(7) or start > today + timedelta(14):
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
    groups = defaultdict(list)
    for box, item in best.items():
        r = item["row"]
        groups[(r["ship"], r["voyage"], r["carrier"], r["pol"], r["pol_name"], r["pod"], r["pod_name"],
                r["etd"], r["eta"], r["atd"], r["ata"])].append(box)

    config.DATA.mkdir(exist_ok=True)
    with open(config.SHIPMENTS, "w", newline="", encoding="utf-8") as fh:
        out = csv.writer(fh)
        out.writerow(FIELDS)
        for n, (key, boxes) in enumerate(sorted(groups.items(), key=lambda g: str(g[0])), 1):
            ship, voyage, carrier, pol, pol_name, pod, pod_name, etd, eta, atd, ata = key
            out.writerow([n, " ".join(sorted(boxes)), ship, voyage, carrier, pol, pol_name, pod, pod_name,
                          etd or "", eta or "", atd or "", ata or ""])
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

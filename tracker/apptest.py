"""Test the milestones in your own mobile app.

  look    show the text on the phone's current screen
  read    open a sample of containers with Maestro and save what the app shows
  check   look for milestones that are impossible, missing, or differ from the job file

Reads only. It never signs in, and never changes anything in the app.
"""
from __future__ import annotations

import csv
import json
import os
import re
import shutil
import subprocess
import time
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta

from . import config, routes
from .extract import clean_ship, find_containers
from .ports import _norm, find_port, locate

FLOWS = config.ROOT / "apptest"
SCREENS = config.DATA / "app_screens"
MILESTONES = config.DATA / "app_milestones.csv"
REPORT = config.DATA / "app_anomalies.xlsx"
FIELDS = ["container", "event", "when", "planned", "place", "ship"]
LINES = {"msc", "one"}

# How MSC and ONE word each step. The first match wins.
WORDING = [
    ("returned", r"EMPTY.*(RETURN|RECEIVED)|RETURNED"),
    ("empty_out", r"EMPTY"),
    ("unloaded", r"UNLOAD|DISCHARG"),
    ("loaded", r"LOAD"),
    ("departed", r"DEPART|SAILED"),
    ("arrived", r"ARRIV|BERTH"),
    ("gate_out", r"GATE.?OUT|IMPORT TO CONSIGNEE|DELIVER"),
    ("gate_in", r"GATE.?IN|EXPORT RECEIVED|RECEIVED AT CY"),
]
WORDING = [(kind, re.compile(rule)) for kind, rule in WORDING]


def kind_of(event) -> str:
    words = str(event or "").upper()
    if re.search(r"\b(RAIL|TRUCK|INLAND|ROAD|BARGE)\b", words):
        return "other"      # these leave and arrive too, but not by sea
    # "Loaded at Port of Discharge" is a loading: judge by what comes before the place.
    head = re.split(r"\b(?:AT|FROM|TO) (?:THE )?(?:PORT|TRANS)", words)[0]
    return next((k for text in (head, words) for k, rule in WORDING if rule.search(text)), "other")


# ---------------------------------------------------------------- the phone
def _maestro(*args, timeout=180) -> str:
    tool = shutil.which("maestro")
    if not tool:
        raise SystemExit("Maestro is not installed, or not on PATH. See apptest in the README.")
    env = {**os.environ, "MAESTRO_CLI_NO_ANALYTICS": "1", "MAESTRO_CLI_ANALYSIS_NOTIFICATION_DISABLED": "true"}
    done = subprocess.run([tool, *args], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout, env=env)
    if done.returncode:
        raise RuntimeError((done.stderr or done.stdout).strip()[-600:])
    return done.stdout


def texts(printed: str) -> list[str]:
    """Every piece of text on the screen, top to bottom, from `maestro hierarchy`."""
    begin = printed.find("{")
    if begin < 0:
        raise ValueError("Maestro returned no screen.")
    tree = json.JSONDecoder().raw_decode(printed[begin:])[0]
    found = []

    def walk(node):
        a = node.get("attributes") or {}
        spot = [int(n) for n in re.findall(r"-?\d+", a.get("bounds") or "")] or [0, 0]
        for value in dict.fromkeys((a.get("text"), a.get("accessibilityText"))):
            if value and value.strip():
                found.append((spot[1], spot[0], len(found), value.strip()))
        for child in node.get("children") or []:
            walk(child)
    walk(tree)
    return [t[3] for t in sorted(found)]


def look() -> list[str]:
    return texts(_maestro("hierarchy"))


def sample(count: int, shipments: list[dict], today: date) -> list[str]:
    """One container from each of `count` sailed MSC and ONE shipments: half the
    largest, half spread over the rest, so small jobs are tested too."""
    from .lines import line_of
    pool = [s for s in shipments if line_of(s["carrier"]) in LINES and (s["atd"] or s["etd"]) and (s["atd"] or s["etd"]).date() <= today]
    pool.sort(key=lambda s: (-len(s["containers"]), s["containers"][0]))
    big, rest = pool[:count // 2], pool[count // 2:]
    want = count - len(big)
    step = max(len(rest) / want, 1) if want else 1
    chosen = big + [rest[int(i * step)] for i in range(want) if int(i * step) < len(rest)]
    return [s["containers"][0] for s in chosen]


def read(boxes: list[str], app_id: str, say=print) -> int:
    if not re.fullmatch(r"[A-Za-z][\w.]+", app_id or ""):
        raise SystemExit("Add your app's package name to .env, for example  APP_ID=com.company.app")
    SCREENS.mkdir(parents=True, exist_ok=True)
    saved = failed = 0
    for n, box in enumerate(boxes, 1):
        if find_containers(box) != [box]:
            say(f"{box}: not a valid container number, skipped")
            continue
        try:
            _maestro("test", "-e", f"APP_ID={app_id}", "-e", f"CONTAINER={box}", str(FLOWS / "open_container.yaml"))
            pages = [look()]
            for _ in range(4):       # until scrolling shows nothing new
                _maestro("test", "-e", f"APP_ID={app_id}", str(FLOWS / "scroll.yaml"))
                page = look()
                if page == pages[-1]:
                    break
                pages.append(page)
        except (RuntimeError, ValueError, subprocess.TimeoutExpired) as err:
            failed += 1
            say(f"{n}/{len(boxes)} {box}: could not be read. {str(err)[:300]}")
            if failed >= 3 and not saved:
                raise SystemExit("Stopped: the first three all failed. The steps in apptest/open_container.yaml need fitting to the app.") from None
            continue
        out = {"container": box, "read": datetime.now().isoformat(timespec="seconds"), "pages": pages}
        (SCREENS / f"{box}.json").write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
        saved += 1
        say(f"{n}/{len(boxes)} {box}: saved")
        time.sleep(2)      # the app's server is shared with your team
    return saved


# ---------------------------------------------------------------- the checks
def _when(value) -> datetime | None:
    value = str(value or "").strip()
    for pattern in ("%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M", "%Y-%m-%d", "%d/%m/%Y %H:%M", "%d/%m/%Y", "%d-%m-%Y %H:%M", "%d-%m-%Y", "%d %b %Y"):
        try:
            return datetime.strptime(value[:19] if "%H" not in pattern else value[:16], pattern)
        except ValueError:
            continue
    return None


def _place(text, job) -> str | None:
    """A port code, from the words the app uses."""
    whole = str(text or "").strip()
    first = whole.split(",")[0].strip()
    for name in (whole, first):
        code = find_port(name)
        if code:
            return code
    if job and len(_norm(first)) >= 4:
        for code, name in ((job["pol"], job["pol_name"]), (job["pod"], job["pod_name"])):
            if _norm(first) in _norm(name) or _norm(name) in _norm(first) and len(_norm(name)) >= 4:
                return code
    return None


def _in_order(events):
    """By time. Dates often have no hour, so steps on one day are put in the
    order that makes sense for a box that is, or is not, on a ship."""
    days, aboard, sailed, out = defaultdict(list), False, False, []
    for e in events:
        days[e["at"]].append(e)
    for at in sorted(days):
        left = days[at]
        while left:
            if aboard:
                rank = ["arrived", "unloaded", "departed"] if sailed else ["departed", "arrived", "unloaded"]
            else:
                rank = ["returned", "empty_out", "gate_in", "loaded"] if not out else ["gate_in", "loaded", "gate_out", "returned"]
            e = min(left, key=lambda e: rank.index(e["kind"]) if e["kind"] in rank else 9)
            left.remove(e)
            out.append(e)
            if e["kind"] == "loaded":
                aboard, sailed = True, False
            elif e["kind"] == "departed":
                sailed = True
            elif e["kind"] in ("unloaded", "gate_out", "returned"):
                aboard = False
    return out


def problems(box: str, rows: list[dict], job: dict | None, now: datetime) -> list[tuple]:
    """(how serious, what is wrong, what the app says, what was expected)."""
    found = []
    add = lambda level, what, says="", expected="": found.append((level, what, says, expected))
    if find_containers(box) != [box]:
        add("Wrong", "Container number fails its check digit", box)
    if job is None:
        add("Check", "Container is not among the current export shipments")
    events, seen = [], Counter()
    for r in rows:
        if not (r.get("event") or "").strip():
            continue
        at, label = _when(r.get("when")), f"{r['event'].strip()}, {r.get('when') or 'no date'}"
        planned = (r.get("planned") or "").strip().lower() in ("1", "y", "yes", "true", "planned", "estimated")
        if at is None:
            add("Missing" if not (r.get("when") or "").strip() else "Wrong", "Milestone without a readable date", label)
            continue
        e = {"kind": kind_of(r["event"]), "at": at, "label": label, "planned": planned, "place": (r.get("place") or "").strip(),
             "ship": clean_ship(r.get("ship"))}
        e["code"] = _place(e["place"], job)
        seen[(e["kind"], at, e["place"].upper(), e["ship"], planned)] += 1
        if seen[(e["kind"], at, e["place"].upper(), e["ship"], planned)] == 1:
            events.append(e)
        else:
            add("Wrong", "Same milestone shown twice", label)
    done = _in_order([e for e in events if not e["planned"]])
    ahead = sorted((e for e in events if e["planned"]), key=lambda e: e["at"])
    start = (job["atd"] or job["etd"]).replace(tzinfo=None) if job and (job["atd"] or job["etd"]) else None

    if not done:
        if start and now - start > timedelta(days=3):
            add("Missing", "No milestones, though it should have sailed", "", f"Planned to leave {start:%d %b %Y}")
        elif not events:
            add("Missing", "No milestones")
    aboard, on, trip = False, "", None
    for e in done:
        if e["at"] > now + timedelta(days=1):
            add("Wrong", "Marked as done, but dated in the future", e["label"])
        if e["kind"] in ("loaded", "departed") and not e["ship"]:
            add("Missing", "No ship name", e["label"])
        if e["kind"] == "loaded":
            if aboard:
                add("Wrong", "Loaded again without being unloaded first", e["label"])
            aboard, on, trip = True, e["ship"], e
        elif e["kind"] in ("departed", "arrived", "unloaded"):
            if not aboard:
                add("Missing", f"{e['kind'].capitalize()}, but no loading before it", e["label"])
            elif on and e["ship"] and e["ship"] != on:
                add("Wrong", "Ship changes without unloading and loading", e["label"], on)
            if e["kind"] == "departed":
                aboard, on, trip = True, e["ship"] or on, e
            elif trip and e["code"] and trip["code"] and e["code"] != trip["code"]:
                a, b = locate(trip["code"]), locate(e["code"])
                lanes = routes.options(a, b) if a and b else {}
                # Dates may have no hour, so allow one day of slack.
                hours = (e["at"] - trip["at"]).total_seconds() / 3600 + 24
                if lanes and min(r.length for r in lanes.values()) / max(hours, 1) > config.MAX_KNOTS:
                    add("Wrong", "Too fast for any ship", f"{trip['label']}, then {e['label']}")
            if e["kind"] == "unloaded":
                aboard, on, trip = False, "", None
        elif e["kind"] in ("gate_out", "returned") and aboard:
            add("Missing", "Left the port, but was never unloaded", e["label"])
            aboard = False

    ended = any(e["kind"] in ("gate_out", "returned") for e in done if job is None or e["code"] in (None, job["pod"])) or \
        bool(job and any(e["kind"] == "unloaded" and e["code"] == job["pod"] for e in done))
    if done and not ended:
        late = [e for e in ahead if e["kind"] in ("arrived", "unloaded") and now - e["at"] > timedelta(days=2)]
        if late:
            add("Missing", "Planned arrival has passed with no news", late[-1]["label"])
        elif now - done[-1]["at"] > timedelta(days=30) and not any(e["at"] >= now for e in ahead):
            add("Missing", "No news for over 30 days, and no arrival planned", done[-1]["label"])
    if job and done:
        first = next((e for e in done if e["kind"] in ("loaded", "departed")), None)
        if first:
            if first["code"] and first["code"] != job["pol"]:
                add("Check", "Loading port differs from the job file", first["place"], job["pol_name"])
            if first["ship"] and job["vessel"] and first["ship"] != job["vessel"]:
                add("Check", "First ship differs from the job file", first["ship"], job["vessel"])
            if start and abs(first["at"] - start) > timedelta(days=4):
                add("Check", "Left on a different date from the job file", first["label"], f"{start:%d %b %Y}")
        if job["pod"] not in {e["code"] for e in events} and ended:
            add("Check", "Finished somewhere other than the port in the job file", done[-1]["place"], job["pod_name"])
    return found


def check(shipments: list[dict], now: datetime | None = None) -> dict:
    if not MILESTONES.exists():
        raise SystemExit(f"No milestones yet. They belong in {MILESTONES}, with the columns {', '.join(FIELDS)}.")
    now = now or datetime.now()
    rows = defaultdict(list)
    with open(MILESTONES, newline="", encoding="utf-8-sig") as fh:
        for r in csv.DictReader(fh):
            box = re.sub(r"[^A-Z0-9]", "", (r.get("container") or "").upper())
            if box:
                rows[box].append(r)
    jobs = {b: s for s in shipments for b in s["containers"]}
    report = [(box, jobs.get(box), p) for box in rows for p in problems(box, rows[box], jobs.get(box), now)]
    rank = {"Wrong": 0, "Missing": 1, "Check": 2}
    report.sort(key=lambda r: (rank[r[2][0]], r[2][1], r[0]))
    _save(report, rows, jobs)
    return {"checked": len(rows), "clean": len(rows) - len({r[0] for r in report}), "levels": Counter(r[2][0] for r in report),
            "kinds": Counter(r[2][1] for r in report)}


def _save(report, rows, jobs) -> None:
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font
    from .lines import INFO, line_of

    book = Workbook()
    sheet = book.active
    sheet.title = "Anomalies"
    sheet.append(["Container", "Line", "From", "To", "Level", "What is wrong", "App says", "Expected", "Shipping line's own site says", "Tester's note"])
    for box, job, (level, what, says, expected) in report:
        line = INFO.get(line_of(job["carrier"]) or "", {}).get("name", "") if job else ""
        sheet.append([box, line, job["pol_name"] if job else "", job["pod_name"] if job else "", level, what, says, expected, "", ""])
    clean = book.create_sheet("No problem found")
    clean.append(["Container", "Milestones"])
    flagged = {r[0] for r in report}
    for box in rows:
        if box not in flagged:
            clean.append([box, len(rows[box])])
    about = book.create_sheet("How to read this")
    for text in (["Level", "Meaning"], ["Wrong", "Cannot be true, such as a date in the future or a box loaded twice."],
                 ["Missing", "A step, date or ship name is not there."],
                 ["Check", "Differs from the job file. The job file is often wrong, so ask the shipping line's site which is right."],
                 ["", ""], ["", "No problem found does not prove the milestones are right. Compare some of those with the shipping line's site too."]):
        about.append(text)
    for page, widths in ((sheet, (15, 9, 22, 22, 10, 44, 46, 26, 32, 30)), (clean, (15, 12)), (about, (12, 100))):
        for i, width in enumerate(widths):
            page.column_dimensions["ABCDEFGHIJ"[i]].width = width
        for cell in page[1]:
            cell.font = Font(bold=True)
        page.freeze_panes = "A2"
    for row in sheet.iter_rows(min_row=2):
        for cell in row:
            cell.alignment = Alignment(wrap_text=True, vertical="top")
    sheet.auto_filter.ref = sheet.dimensions
    config.DATA.mkdir(exist_ok=True)
    try:
        book.save(REPORT)
    except PermissionError:
        raise SystemExit(f"{REPORT.name} is open in Excel. Close it and run this again.") from None

"""Commands: extract, train, serve, poll, accuracy."""
from __future__ import annotations

import argparse
import statistics

from . import config


def newest_workbook():
    books = [p for p in config.DATA.glob("*.xls[xm]") if not p.name.startswith("~$")]
    if not books:
        raise SystemExit(f"Put your job workbook in {config.DATA}, or give its path.")
    return max(books, key=lambda p: p.stat().st_mtime)


def main():
    parser = argparse.ArgumentParser(prog="python -m tracker", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("extract", help="read the job workbook")
    p.add_argument("workbook", nargs="?", help="default: the newest .xlsx in the data folder")
    p = sub.add_parser("train", help="learn trip times from past exports")
    p.add_argument("workbook", nargs="?", help="default: the newest .xlsx in the data folder")
    p = sub.add_parser("serve", help="open the map")
    p.add_argument("--port", type=int, default=8050)
    p.add_argument("--open", action="store_true", help="open the browser too")
    sub.add_parser("poll", help="look up the watched ships once")
    sub.add_parser("accuracy", help="how far off past estimates were")
    args = parser.parse_args()
    config.load_env()

    if args.command == "extract":
        from .extract import extract
        for key, value in extract(args.workbook or newest_workbook()).items():
            print(f"{key:>26}: {value:,}")
        print(f"Saved {config.SHIPMENTS}")
    elif args.command == "train":
        from .predict import train
        found = train(args.workbook or newest_workbook())
        t = found["test"]
        if t:
            print(f"Typical error on {t['trips']:,} later trips: {t['days']} days, {t['km']:.0f} km "
                  f"(15 knots: {t['old_days']} days, {t['old_km']:.0f} km)")
            if t["held"] is not None:
                print(f"The 80% range held {t['held']:.0%} of the time.")
        print(f"Saved {config.MODEL}")
    elif args.command == "serve":
        if not config.SHIPMENTS.exists():
            raise SystemExit('No shipments yet. Run:  python -m tracker extract "your-file.xlsx"')
        from .server import serve
        serve(args.port, args.open)
    elif args.command == "poll":
        from . import accuracy, live, state
        db = live.connect()
        api = live.client(db)
        if api is None:
            raise SystemExit("Add VESSELAPI_KEY to .env first (see README).")
        shipments, problems = state.load_shipments()
        for problem in problems:
            print(problem)
        now = live.datetime.now(live.UTC)
        try:
            live.poll(state.watchlist(shipments, now, state.finished_ships(shipments, db, now)), db, api)
            accuracy.record(db, shipments)
        except live.ApiProblem as err:
            raise SystemExit(f"Stopped: {err}")
    else:
        from . import live
        rows = live.connect().execute("SELECT gap_h, error_nm FROM accuracy").fetchall()
        if not rows:
            raise SystemExit("Nothing to measure yet. It needs ships seen twice, at least 6 hours apart.")
        for label, low, high in (("6-24 hours", 6, 24), ("1-3 days", 24, 72), ("over 3 days", 72, 1e9)):
            miss = [r["error_nm"] for r in rows if low <= r["gap_h"] < high]
            if miss:
                print(f"{label:>12}: {len(miss):4} checks, typical miss {statistics.median(miss):.0f} nm, "
                      f"worst {max(miss):.0f} nm")


if __name__ == "__main__":
    main()

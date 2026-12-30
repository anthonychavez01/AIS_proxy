"""Commands: extract, serve, poll, accuracy."""
from __future__ import annotations

import argparse
import statistics

from . import config


def main():
    parser = argparse.ArgumentParser(prog="python -m tracker", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("extract", help="read the job workbook")
    p.add_argument("workbook")
    p = sub.add_parser("serve", help="open the map")
    p.add_argument("--port", type=int, default=8050)
    p.add_argument("--open", action="store_true", help="open the browser too")
    sub.add_parser("poll", help="look up the watched ships once")
    sub.add_parser("accuracy", help="how far off past estimates were")
    args = parser.parse_args()
    config.load_env()

    if args.command == "extract":
        from .extract import extract
        for key, value in extract(args.workbook).items():
            print(f"{key:>22}: {value:,}")
        print(f"Saved {config.SHIPMENTS}")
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

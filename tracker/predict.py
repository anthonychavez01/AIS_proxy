"""How long a trip from India takes, learned from your own past exports.

Training needs lightgbm. Using the trained model does not: it is stored as
plain numbers in data/model.json and read by the few lines at the bottom.
"""
from __future__ import annotations

import json
import math
import random
import statistics
from bisect import bisect_right
from collections import defaultdict
from datetime import date, timedelta
from functools import lru_cache

from . import config, lines, routes
from .ports import locate

FEATURES = ["shortest", "longest", "ways", "lat1", "lon1", "lat2", "lon2", "no_ship", "history", "trips", "line_history",
            "line", "pol", "pod", "country"]
TRUST = 3            # a route needs about this many trips before its own history counts most
HALF_LIFE = 500      # days after which a past trip counts half
REAL_WEIGHT = 3      # a trip with real dates counts this many times one with planned dates
TEST_MONTHS = 6
median = statistics.median


def month_end(day) -> bool:
    return (day + timedelta(days=1)).day == 1


def one_month(start, end) -> bool:
    return start.day == end.day and (end.year * 12 + end.month) - (start.year * 12 + start.month) == 1


def line_key(carrier) -> str:
    return lines.line_of(carrier) or (carrier or "").strip().upper()[:14]


@lru_cache(maxsize=None)
def lane(pol: str, pod: str):
    """(shortest, longest, number of ways, port coordinates), or None."""
    a, b = locate(pol), locate(pod)
    found = routes.options(a, b) if a and b and a != b else {}
    if not found:
        return None
    lengths = [r.length for r in found.values()]
    return (min(lengths), max(lengths), len(lengths), *a, *b)


# ---------------------------------------------------------------- history
def _interp(x, xs, ys):
    if x <= xs[0]:
        return ys[0]
    if x >= xs[-1]:
        return ys[-1]
    i = bisect_right(xs, x)
    return ys[i - 1] + (ys[i] - ys[i - 1]) * (x - xs[i - 1]) / (xs[i] - xs[i - 1])


def _groups(pairs) -> dict:
    found = defaultdict(list)
    for key, value in pairs:
        found[key].append(value)
    return {key: [median(values), len(values)] for key, values in found.items()}


def _pull(base, entry):
    """Move from the wider average towards this group's own, by how much it has."""
    return base + entry[0] * entry[1] / (entry[1] + TRUST) if entry else base


def keys(pol, pod, line) -> tuple[str, str, str]:
    return pol[:2] + pod[:2], f"{pol}>{pod}", f"{pol}>{pod}>{line}"


class History:
    """Days per mile: by distance, then country pair, then route, then line."""

    def __init__(self, xs, ys, pair, route, by_line):
        self.xs, self.ys, self.pair, self.route, self.by_line = xs, ys, pair, route, by_line

    @classmethod
    def learn(cls, trips):
        ranked = sorted(trips, key=lambda t: t["lane"][0])
        size = max(1, len(ranked) // 10)
        xs, ys = [], []
        for i in range(0, len(ranked), size):
            part = ranked[i:i + size]
            x = median(t["lane"][0] for t in part)
            if len(part) >= size / 2 and (not xs or x > xs[-1]):
                xs.append(x)
                ys.append(median(t["r"] for t in part))
        new = cls(xs, ys, {}, {}, {})
        near = [_interp(t["lane"][0], xs, ys) for t in trips]
        new.pair = _groups((t["keys"][0], t["r"] - b) for t, b in zip(trips, near))
        near = [_pull(b, new.pair.get(t["keys"][0])) for t, b in zip(trips, near)]
        new.route = _groups((t["keys"][1], t["r"] - b) for t, b in zip(trips, near))
        new.by_line = _groups((t["keys"][2], t["r"] - b) for t, b in zip(trips, near))
        return new

    def of(self, shortest, k):
        base = _pull(_interp(shortest, self.xs, self.ys), self.pair.get(k[0]))
        own = self.route.get(k[1])
        return _pull(base, own), own[1] if own else 0, _pull(base, self.by_line.get(k[2]))


def _row(history, codes, spot, k, line, no_ship):
    level, trips, by_line = history.of(spot[0], k)
    pol, pod = k[1].split(">")
    return [*spot, int(no_ship), level, trips, by_line, codes["line"].get(line, -1), codes["pol"].get(pol, -1),
            codes["pod"].get(pod, -1), codes["country"].get(pod[:2], -1)]


# ---------------------------------------------------------------- training
def past_trips(path) -> list[dict]:
    """Separate export trips with believable dates."""
    from .extract import as_date, clean_ship, is_export, read_rows, text

    seen = {}
    for r in read_rows(path):
        if "SEA" not in text(r["SEGMENT NAME"]).upper():
            continue
        pol, pod = text(r["POL"]).upper(), text(r["POD"]).upper()
        if not is_export(pol, pod):
            continue
        atd, ata = as_date(r["ATD"]), as_date(r["ATA"])
        real = bool(atd and ata)
        start, end = (atd, ata) if real else (as_date(r["ETD"]), as_date(r["ETA"]))
        if not (start and end) or not 1 <= (end - start).days <= config.MAX_TRIP_DAYS or one_month(start, end) \
                or (not real and month_end(end)):
            continue      # typed defaults teach nothing
        spot = lane(pol, pod)
        if spot is None or spot[0] / ((end - start).days * 24) > config.MAX_KNOTS:
            continue
        ship, voyage, line = clean_ship(r["VESSEL NAME"]), text(r["FLIGHT NO"]).upper(), line_key(text(r["CARRIER NAME"]))
        trip = {"start": start, "end": end, "days": (end - start).days, "real": real, "lane": spot, "ship": ship,
                "voyage": voyage, "line": line, "keys": keys(pol, pod, line)}
        trip["r"] = math.log(trip["days"] / spot[0])
        seen[(ship, voyage, line, pol, pod, start, end)] = trip
    return list(seen.values())


def _codes(trips) -> dict:
    out = {}
    for name, pick in (("line", lambda t: t["line"]), ("pol", lambda t: t["keys"][1][:5]),
                       ("pod", lambda t: t["keys"][1][6:]), ("country", lambda t: t["keys"][1][6:8])):
        count = defaultdict(int)
        for t in trips:
            count[pick(t)] += 1
        ranked = sorted((k for k, n in count.items() if n >= 5), key=lambda k: (-count[k], k))
        out[name] = {k: i for i, k in enumerate(ranked)}
    return out


def _fit(trips, today: date):
    """(history, codes, {name: booster}) from trips finished before `today`."""
    import lightgbm as lgb
    import numpy as np

    history, codes = History.learn(trips), _codes(trips)
    # Jobs on one voyage stay together, or the model would peek at the answer.
    voyage = [f"{t['ship']}|{t['voyage']}" if t["ship"] and t["voyage"] else str(i) for i, t in enumerate(trips)]
    dice = random.Random(0)
    fold = {v: dice.randrange(5) for v in dict.fromkeys(voyage)}
    x = [None] * len(trips)
    for k in range(5):
        rest = History.learn([t for t, v in zip(trips, voyage) if fold[v] != k])
        for i, t in enumerate(trips):
            if fold[voyage[i]] == k:
                x[i] = _row(rest, codes, t["lane"], t["keys"], t["line"], not t["ship"])
    x = np.array(x, float)
    y = np.array([t["r"] for t in trips]) - x[:, FEATURES.index("history")]
    w = np.array([(REAL_WEIGHT if t["real"] else 1) * 0.5 ** ((today - t["start"]).days / HALF_LIFE) for t in trips])
    common = dict(subsample=0.8, subsample_freq=1, colsample_bytree=0.6, random_state=0, verbose=-1)
    middle = dict(objective="l1", n_estimators=400, learning_rate=0.03, num_leaves=31, min_child_samples=30)
    edge = dict(objective="quantile", n_estimators=250, learning_rate=0.04, num_leaves=15, min_child_samples=60)
    models = {}
    for name, extra in (("mid", middle), ("low", {**edge, "alpha": 0.1}), ("high", {**edge, "alpha": 0.9})):
        models[name] = lgb.LGBMRegressor(**common, **extra).fit(x, y, sample_weight=w)
    return history, codes, models


def _test(trips, today: date, say) -> tuple[dict, float]:
    """Train on the past, predict the month after, six times over."""
    import numpy as np

    first = today.replace(day=1)
    starts = []
    for back in range(TEST_MONTHS, 0, -1):
        month = first.year * 12 + first.month - 1 - back
        starts.append(date(month // 12, month % 12 + 1, 1))
    rows, inside = [], []
    for begin in starts:
        until = (begin + timedelta(days=32)).replace(day=1)
        past = [t for t in trips if t["end"] < begin]
        new = [t for t in trips if begin <= t["start"] < until]
        if len(past) < 300 or not new:
            continue
        history, codes, models = _fit(past, begin)
        x = np.array([_row(history, codes, t["lane"], t["keys"], t["line"], not t["ship"]) for t in new], float)
        level = x[:, FEATURES.index("history")]
        guess = {n: np.exp(level + m.predict(x)) * x[:, 0] for n, m in models.items()}
        ready = [r["slack"] for r in rows if r["end"] < begin]
        slack = _share(ready, 0.8) if len(ready) >= 50 else None
        for i, t in enumerate(new):
            low, high = guess["low"][i], guess["high"][i]
            if slack is not None:
                inside.append(low * math.exp(-slack) <= t["days"] <= high * math.exp(slack))
            rows.append({"end": t["end"], "slack": max(math.log(low / t["days"]), math.log(t["days"] / high)),
                         "days": abs(guess["mid"][i] - t["days"]), "km": _off(guess["mid"][i], t), "real": t["real"],
                         "old_days": abs(t["lane"][0] / config.DEFAULT_KNOTS / 24 - t["days"]),
                         "old_km": _off(t["lane"][0] / config.DEFAULT_KNOTS / 24, t)})
        say(f"  tested on {begin:%B %Y}: {len(new)} trips")
    if not rows:
        return {}, 0.3
    report = {k: round(median(r[k] for r in rows), 1) for k in ("days", "km", "old_days", "old_km")}
    report.update(trips=len(rows), real=sum(r["real"] for r in rows),
                  held=round(sum(inside) / len(inside), 3) if inside else None)
    return report, _share([r["slack"] for r in rows], 0.8)


def _share(values, share):
    return sorted(values)[min(int(len(values) * share), len(values) - 1)]


def _off(days, trip) -> float:
    """Average km between the guess and an even run, over the whole trip."""
    steps = [(i + 0.5) / 20 for i in range(20)]
    return sum(abs(min(f * trip["days"] / max(days, 0.5), 1) - f) for f in steps) / 20 * trip["lane"][0] * 1.852


def _flat(booster) -> list:
    """Each tree as rows of [input, limit, next if <=, next if >] or [value]."""
    out = []
    for tree in booster.booster_.dump_model()["tree_info"]:
        rows = []

        def add(node):
            at = len(rows)
            rows.append(None)
            if "leaf_value" in node:
                rows[at] = [round(node["leaf_value"], 7)]
            else:
                rows[at] = [node["split_feature"], node["threshold"], add(node["left_child"]), add(node["right_child"])]
            return at
        add(tree["tree_structure"])
        out.append(rows)
    return out


def train(path, today: date | None = None, say=print) -> dict:
    try:
        import lightgbm  # noqa: F401
    except ImportError:
        raise SystemExit("Training needs one more package:  python -m pip install lightgbm") from None
    today = today or date.today()
    say("Reading past exports and measuring their routes. This takes a few minutes.")
    trips = past_trips(path)
    done = [t for t in trips if t["end"] < today]
    if len(done) < 500:
        raise SystemExit(f"Only {len(done)} usable past trips. At least 500 are needed.")
    say(f"  {len(done):,} finished trips, {sum(t['real'] for t in done)} with real dates")
    report, slack = _test(trips, today, say)
    history, codes, models = _fit(done, today)
    found = {"trained": today.isoformat(), "past": len(done), "past_real": sum(t["real"] for t in done), "test": report,
             "slack": slack, "features": FEATURES, "codes": codes,
             "history": [history.xs, history.ys, history.pair, history.route, history.by_line],
             "trees": {name: _flat(m) for name, m in models.items()}}
    config.DATA.mkdir(exist_ok=True)
    temp = config.MODEL.with_suffix(".tmp")
    temp.write_text(json.dumps(found, separators=(",", ":")), encoding="utf-8")
    temp.replace(config.MODEL)
    return found


# ---------------------------------------------------------------- using it
class Model:
    def __init__(self, found: dict):
        self.info = {k: found[k] for k in ("trained", "past", "past_real", "test")}
        self.history, self.codes = History(*found["history"]), found["codes"]
        self.trees, self.slack = found["trees"], found["slack"]
        self._seen = {}

    def _sum(self, name, x):
        total = 0.0
        for tree in self.trees[name]:
            row = tree[0]
            while len(row) > 1:
                row = tree[row[2] if x[row[0]] <= row[1] else row[3]]
            total += row[0]
        return total

    def days(self, pol, pod, carrier, has_ship=True) -> dict | None:
        """Likely trip length in days with an 80% range, or None."""
        line = line_key(carrier)
        ask = (pol, pod, line, bool(has_ship))
        if ask not in self._seen:
            self._seen[ask] = self._days(*ask)
        return self._seen[ask]

    def _days(self, pol, pod, line, has_ship):
        spot = lane(pol, pod)
        if spot is None:
            return None
        x = _row(self.history, self.codes, spot, keys(pol, pod, line), line, not has_ship)
        level = x[FEATURES.index("history")]
        mid, low, high = (spot[0] * math.exp(level + self._sum(n, x)) for n in ("mid", "low", "high"))
        low, high = low * math.exp(-self.slack), high * math.exp(self.slack)
        fastest = spot[0] / config.MAX_KNOTS / 24
        mid = max(mid, fastest)
        return {"mid": mid, "low": min(max(low, fastest), mid), "high": max(high, mid), "trips": x[FEATURES.index("trips")]}


_loaded = {"stamp": None, "model": None}


def load() -> Model | None:
    """The trained model, read again only when the file changes."""
    try:
        stamp = (str(config.MODEL), config.MODEL.stat().st_mtime_ns)
    except OSError:
        return None
    if _loaded["stamp"] != stamp:
        try:
            _loaded["model"] = Model(json.loads(config.MODEL.read_text(encoding="utf-8")))
        except (ValueError, KeyError, TypeError):
            print("data/model.json could not be read. Run:  python -m tracker train")
            _loaded["model"] = None
        _loaded["stamp"] = stamp
    return _loaded["model"]

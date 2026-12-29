"""Sea routes, and moving a point along them."""
from __future__ import annotations

import math
import warnings
from functools import lru_cache

NO_SUEZ = ("northwest", "suez")


def distance_nm(a, b) -> float:
    lat1, lon1, lat2, lon2 = map(math.radians, (a[0], a[1], b[0], b[1]))
    h = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    return 2 * 3440.065 * math.asin(min(1.0, math.sqrt(h)))


class Route:
    """A path as (lat, lon) points. Longitudes run on past 180 so that lines
    crossing the Pacific stay in one piece."""

    def __init__(self, points):
        fixed = [tuple(points[0])]
        for lat, lon in points[1:]:
            while lon - fixed[-1][1] > 180:
                lon -= 360
            while lon - fixed[-1][1] < -180:
                lon += 360
            if (lat, lon) != fixed[-1]:
                fixed.append((lat, lon))
        self.points = fixed
        self.marks = [0.0]
        for a, b in zip(fixed, fixed[1:]):
            self.marks.append(self.marks[-1] + distance_nm(a, b))
        self.length = self.marks[-1]

    def at(self, nm: float):
        nm = min(max(nm, 0.0), self.length)
        for i in range(1, len(self.marks)):
            if nm <= self.marks[i]:
                step = self.marks[i] - self.marks[i - 1]
                t = (nm - self.marks[i - 1]) / step if step else 0.0
                a, b = self.points[i - 1], self.points[i]
                return (a[0] + t * (b[0] - a[0]), a[1] + t * (b[1] - a[1]))
        return self.points[-1]

    def course(self, nm: float) -> float:
        """Compass direction of travel at this distance along the route."""
        a, b = self.at(min(nm, self.length - 6)), self.at(min(nm, self.length - 6) + 5)
        lat1, lat2, dlon = math.radians(a[0]), math.radians(b[0]), math.radians(b[1] - a[1])
        y = math.sin(dlon) * math.cos(lat2)
        x = math.cos(lat1) * math.sin(lat2) - math.sin(lat1) * math.cos(lat2) * math.cos(dlon)
        return math.degrees(math.atan2(y, x)) % 360

    def between(self, start: float, end: float):
        start, end = max(start, 0.0), min(end, self.length)
        inner = [p for p, m in zip(self.points, self.marks) if start < m < end]
        return [self.at(start), *inner, self.at(end)]

    def nearest(self, point) -> tuple[float, float]:
        """(distance off the lane, distance along it), sampled every 25 nm."""
        steps = max(1, int(self.length // 25))
        marks = (self.length * i / steps for i in range(steps + 1))
        return min((distance_nm(point, self.at(m)), m) for m in marks)

    def distance_from(self, point) -> float:
        return self.nearest(point)[0]


@lru_cache(maxsize=4096)
def find(start, end, avoid_suez: bool = False) -> Route | None:
    import searoute

    restrictions = list(NO_SUEZ) if avoid_suez else ["northwest"]
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")   # "no path" is an ordinary answer here
            feature = searoute.searoute((start[1], start[0]), (end[1], end[0]), units="naut",
                                        restrictions=restrictions)
    except Exception:
        return None
    points = [(lat, lon) for lon, lat in feature.geometry["coordinates"]] if feature else []
    if not points:
        return None
    return Route([start, *points, end])


def options(start, end) -> dict[str, Route]:
    """The shortest route and, if that uses Suez, the way round the Cape."""
    direct = find(start, end)
    if direct is None:
        return {}
    around = find(start, end, True)
    if around is None or around.length - direct.length < 50:
        return {"direct": direct}
    return {"suez": direct, "cape": around}

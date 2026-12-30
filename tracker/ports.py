"""Turn the file's port codes into sea coordinates."""
from __future__ import annotations

import csv
import re
from functools import lru_cache

from .config import PORT_FIXES

# Inland places: no ship ever goes there, so a sea route would be wrong.
INLAND = {"INHYD", "INAMD", "INDEL", "INTKD", "INBLR", "INNAG", "INSAU", "USCHI", "USSAT",
          "USDAL", "USATL", "USTXA", "USFOA", "USMTB", "USMKB", "USJDN", "USVYS", "CATOR",
          "CAMIS", "KENBO", "DEAAH", "NLLTE", "CNTAI", "ESBAN"}


@lru_cache(maxsize=1)
def _tables():
    from searoute.data.ports_dict import node_list

    ports, names = {}, {}
    for (lon, lat), props in node_list.items():
        code = props.get("port")
        if code:
            ports[code] = (lat, lon)
            names.setdefault(_norm(props.get("name")), code)
    with open(PORT_FIXES, newline="", encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            if row["use_code"]:
                if row["use_code"] in ports:
                    ports[row["code"]] = ports[row["use_code"]]
            else:
                ports[row["code"]] = (float(row["lat"]), float(row["lon"]))
    return ports, names


def _norm(text) -> str:
    return re.sub(r"[^A-Z]", "", str(text or "").upper())


def locate(code: str | None):
    """(lat, lon) for a UN/LOCODE, or None when inland or unknown."""
    code = (code or "").strip().upper()
    if not code or code in INLAND:
        return None
    return _tables()[0].get(code)


@lru_cache(maxsize=1)
def _labels():
    from searoute.data.ports_dict import node_list

    return {p["port"]: p.get("name") for p in node_list.values() if p.get("port")}


def port_name(code: str | None) -> str | None:
    return _labels().get(code or "")


def choices() -> list[list[str]]:
    """Every seaport we can place, as [code, name]."""
    return sorted(([c, n] for c, n in _labels().items() if n and c not in INLAND), key=lambda p: p[1])


def find_port(text: str | None) -> str | None:
    """A code from what a person types: 'LKCMB', 'LKCMB Colombo' or 'Colombo'."""
    text = (text or "").strip().upper()
    first = text.split(" ")[0]
    if len(first) == 5 and locate(first):
        return first
    same = {c for c, n in _labels().items() if _norm(n) == _norm(text) and locate(c)}
    return same.pop() if len(same) == 1 else None


def parse_destination(text: str | None) -> str | None:
    """Read the free-text destination a crew types into AIS.

    Handles 'INNSA', 'IN NSA', 'LKCMB>INNSA', 'IN NSA >> AE JEA', 'ROTTERDAM'.
    """
    if not text:
        return None
    last = re.split(r">+|=+>|/| TO ", str(text).upper())[-1]
    ports, names = _tables()
    letters = _norm(last)
    if len(letters) >= 5 and re.match(r"^[A-Z]{2}\s?[A-Z]{3}\b", last.strip()) and letters[:5] in ports:
        return letters[:5]
    return names.get(letters) if len(letters) >= 4 else None

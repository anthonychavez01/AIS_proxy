"""Shipping lines: one name and one colour each, however the file spells them."""
from __future__ import annotations

import re

# id, name on the map, colour, how it appears in the job file
KNOWN = [
    ("msc", "MSC", "#d99400", r"MEDITERRANEAN SHIPPING|^MSC\b"),
    ("one", "ONE", "#d4128a", r"OCEAN NETWORK EXPRESS|^ONE\b"),
    ("maersk", "Maersk", "#1289cf", r"MAERSK|SAFMARINE|SEALAND"),
    ("cma", "CMA CGM", "#1b2f86", r"CMA.?CGM"),
    ("anl", "ANL", "#0b8a63", r"^ANL\b"),
    ("wanhai", "Wan Hai", "#7d3cc8", r"WAN HAI"),
    ("hmm", "HMM", "#8a5227", r"HYUNDAI|^HMM\b"),
    ("hapag", "Hapag-Lloyd", "#f2601a", r"HAPAG"),
    ("cosco", "COSCO", "#1d2326", r"COSCO"),
    ("oocl", "OOCL", "#cf1f2e", r"ORIENT OVERSEAS|OOCL"),
    ("ial", "Interasia", "#5f8a00", r"^IAL\b|INTERASIA"),
    ("evergreen", "Evergreen", "#0f6b2f", r"EVERGREEN"),
    ("zim", "ZIM", "#3d5a80", r"^ZIM\b"),
    ("kmtc", "KMTC", "#a8326e", r"KMTC"),
    ("pil", "PIL", "#b3412f", r"^PIL\b"),
    ("rcl", "RCL", "#4a6b6f", r"^RCL\b"),
]
_RULES = [(key, re.compile(rule)) for key, _, _, rule in KNOWN]
INFO = {key: {"id": key, "name": name, "color": color} for key, name, color, _ in KNOWN}


def line_of(carrier: str | None) -> str | None:
    """The line's id, or None for agents and forwarders, who run no ships."""
    text = (carrier or "").strip().upper()
    return next((key for key, rule in _RULES if rule.search(text)), None) if text else None

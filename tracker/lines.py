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
# The lines' own tracking pages. Where the exact page is not known, their site.
TRACKING = {
    "msc": "https://www.msc.com/en/track-a-shipment",
    "one": "https://ecomm.one-line.com/one-ecom/manage-shipment/cargo-tracking",
    "maersk": "https://www.maersk.com/tracking/",
    "cma": "https://www.cma-cgm.com/ebusiness/tracking",
    "anl": "https://www.anl.com.au/",
    "wanhai": "https://www.wanhai.com/",
    "hmm": "https://www.hmm21.com/e-service/general/trackNTrace/TrackNTrace.do",
    "hapag": "https://www.hapag-lloyd.com/en/online-business/track/track-by-container-solution.html",
    "cosco": "https://elines.coscoshipping.com/ebusiness/cargotracking",
    "oocl": "https://www.oocl.com/",
    "ial": "https://www.interasia.cc/",
    "evergreen": "https://www.evergreen-marine.com/",
    "zim": "https://www.zim.com/tools/track-a-shipment",
}
# Owner codes painted on the box. Leased boxes have other codes and stay unknown.
OWNERS = {
    "msc": "MSCU MEDU MSDU MSMU MSNU MSBU", "one": "ONEU NYKU MOAU KKFU KKTU", "maersk": "MAEU MSKU MRKU MRSU MNBU MSWU SUDU HASU",
    "cma": "CMAU ECMU APHU APZU", "anl": "ANNU", "wanhai": "WHLU WHSU", "hmm": "HDMU HMMU KOCU",
    "hapag": "HLCU HLBU HLXU HAMU HAPU UACU UETU", "cosco": "COSU CSNU CBHU CCLU CSLU", "oocl": "OOLU OOCU", "ial": "IAAU",
    "evergreen": "EGHU EGSU EISU EITU EMCU EGLU", "zim": "ZIMU ZCSU", "kmtc": "KMTU",
}
_OWNER = {code: key for key, codes in OWNERS.items() for code in codes.split()}


def tracking(line_id: str | None, containers) -> dict | None:
    """Whose tracking page to ask: the booked line, else the box's owner."""
    guess = None if line_id else next((_OWNER[c[:4]] for c in containers if c[:4] in _OWNER), None)
    key = line_id or guess
    if key not in TRACKING:
        return None
    return {"name": INFO[key]["name"], "url": TRACKING[key], "guess": bool(guess)}


_RULES = [(key, re.compile(rule)) for key, _, _, rule in KNOWN]
INFO = {key: {"id": key, "name": name, "color": color} for key, name, color, _ in KNOWN}


def line_of(carrier: str | None) -> str | None:
    """The line's id, or None for agents and forwarders, who run no ships."""
    text = (carrier or "").strip().upper()
    return next((key for key, rule in _RULES if rule.search(text)), None) if text else None

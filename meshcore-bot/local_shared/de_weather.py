"""DWD weather warnings for a channel of their own, grouped so that one warning for many districts is one line.

DEWarn (de_warn.py) posts one line per district; this is for a channel that carries the weather next to a civil-
protection channel: ``[SL] DWD 🟧 Sturmböen 18:00–23:00: Saarlouis, Merzig-Wadern``. Districts with the same hazard,
level, time and altitude share a line, each line starts with the state. No network, no radio in here.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable

from .de_warn import MAX_BYTES, compact_phenom, level_icon, to_dt, when

# all districts of a state in one line: "ganzes Saarland" (the six districts of the Saarland)
WHOLE_STATE = {"SL": (6, "ganzes Saarland")}


def rank(level: int) -> int:
    """Feed level on one scale: heat 50/51 count as 3/4."""
    return level - 47 if level >= 50 else level


def place(name: str) -> str:
    """'Kreis Südwestpfalz und Stadt Pirmasens' -> 'Südwestpfalz', 'Regionalverband Saarbrücken' -> 'Saarbrücken'."""
    n = " ".join((name or "").split())
    n = re.sub(r"^(Landkreis|Kreis) und Stadt ", "", n)
    n = re.sub(r"^(Regionalverband|Landkreis|Kreis|Landeshauptstadt|Stadt) ", "", n)
    return re.sub(r" und Stadt .*$", "", n) or "?"


def parse_regions(text: str) -> dict:
    """{'RP': ['kusel', 'zweibrücken']} from 'RP: Kusel, Zweibrücken; BW: Ortenaukreis'."""
    out = {}
    for part in (text or "").split(";"):
        state, sep, names = part.partition(":")
        names = [n.strip().lower() for n in names.split(",") if n.strip()]
        if sep and state.strip() and names:
            out[state.strip().upper()] = names
    return out


def items(data: Any, states: Iterable[str], regions: dict, now: datetime, min_level: int = 3,
          ahead_hours: int = 12) -> list:
    """[{key, level, state, place, phenom, span, alt, start, end}], strongest first. start/end are timestamps."""
    warns = data.get("warnings") if isinstance(data, dict) else None
    if not isinstance(warns, dict):
        return []
    states = {s.upper() for s in states}
    tz = now.tzinfo or timezone.utc
    out, seen = [], set()
    for arr in warns.values():
        for w in arr if isinstance(arr, list) else []:
            if not isinstance(w, dict):
                continue
            try:
                level = int(w.get("level") or 0)
            except (TypeError, ValueError):
                continue
            state = str(w.get("stateShort") or "").strip().upper()
            region = str(w.get("regionName") or "")
            if rank(level) < min_level or state not in states:
                continue
            if state in regions and not any(n in region.lower() for n in regions[state]):
                continue
            start, end = to_dt(w.get("start"), tz), to_dt(w.get("end"), tz)
            if (end and end <= now) or (start and start > now + timedelta(hours=ahead_hours)):
                continue
            phenom = compact_phenom(w.get("headline") or w.get("event"))
            alt = w.get("altitudeStart")
            it = {"key": f"{state}::{region.lower()}::{phenom.lower()}", "level": rank(level), "icon": level_icon(level),
                  "state": state, "place": place(region), "phenom": phenom, "span": when(start, end, now),
                  "alt": int(alt) if isinstance(alt, (int, float)) and alt > 0 else 0,
                  "start": start.timestamp() if start else 0.0, "end": end.timestamp() if end else 0.0}
            sig = (it["key"], level, it["start"], it["end"], it["alt"])
            if sig not in seen:
                seen.add(sig)
                out.append(it)
    out.sort(key=lambda i: (-i["level"], i["state"] != "SL", i["state"], i["start"], i["phenom"], i["place"]))
    return out


def lines(found: list, max_bytes: int = MAX_BYTES) -> list:
    """[(text, [items])]: one line per state, hazard, level, time and altitude; places that do not fit become '+2'."""
    groups: dict = {}
    for i in found:
        groups.setdefault((i["state"], i["icon"], i["phenom"], i["span"], i["alt"]), []).append(i)
    out = []
    for (state, icon, phenom, span, alt), members in groups.items():
        names = sorted({m["place"] for m in members})
        head = f"[{state}] DWD {icon} {phenom}" + (f" ab {alt} m" if alt else "") + (f" {span}" if span else "")
        whole = WHOLE_STATE.get(state)
        if whole and len(names) >= whole[0]:
            names = [whole[1]]
        text = ""
        for n in range(len(names), 0, -1):
            rest = len(names) - n
            text = f"{head}: " + ", ".join(names[:n]) + (f" +{rest}" if rest else "")
            if len(text.encode()) <= max_bytes:
                break
        while len(text.encode()) > max_bytes:
            text = text[:-1]
        out.append((text, members))
    return out


def pack(rows: list, max_bytes: int = MAX_BYTES) -> list:
    """Lines packed into as few messages as fit: [(text, [items])]."""
    out: list = []
    for text, members in rows:
        if out and len(f"{out[-1][0]}\n{text}".encode()) <= max_bytes:
            out[-1] = (f"{out[-1][0]}\n{text}", out[-1][1] + members)
        else:
            out.append((text, list(members)))
    return out

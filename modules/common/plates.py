"""Plate text helpers shared by the modules: normalisation and a tolerant comparison.

engine/plates.py already returns upper-case A-Z0-9 text (or "NA"); these helpers also accept text
typed by a person (spaces, dashes, Cyrillic look-alike letters).
"""
from __future__ import annotations

import re

NA = "NA"

# Cyrillic letters that look like Latin ones on a plate
_CYR = str.maketrans({
    "А": "A", "В": "B", "Е": "E", "К": "K", "М": "M", "Н": "H", "О": "O",
    "Р": "P", "С": "C", "Т": "T", "Х": "X", "У": "Y",
})


def normalize(raw: str | None) -> str | None:
    """Upper-case A-Z0-9 plate text, or None when nothing usable was read."""
    if not raw:
        return None
    s = re.sub(r"[^A-Z0-9]", "", str(raw).strip().upper().translate(_CYR))
    return s if s and s != NA else None


def is_known(plate: str | None) -> bool:
    return bool(plate) and plate != NA


def distance(a: str, b: str) -> int:
    """Levenshtein distance (plates are short, so the plain O(n·m) table is enough)."""
    if a == b:
        return 0
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def same(a: str | None, b: str | None, max_dist: int = 1) -> bool:
    """Both known and equal up to `max_dist` misread characters."""
    if not is_known(a) or not is_known(b):
        return False
    return distance(a, b) <= max_dist


def contradicts(a: str | None, b: str | None, max_dist: int = 1) -> bool:
    """Both known and clearly different (more than `max_dist` characters apart)."""
    return is_known(a) and is_known(b) and distance(a, b) > max_dist


def read_of(track) -> tuple[str | None, float]:
    """(normalised text, confidence) of a Track's plate read, (None, 0.0) when there is none."""
    p = getattr(track, "plate", None)
    if p is None:
        return None, 0.0
    text = normalize(getattr(p, "text", None))
    if text is None:
        return None, 0.0
    try:
        conf = float(getattr(p, "conf", 0.0) or 0.0)
    except (TypeError, ValueError):
        conf = 0.0
    return text, conf

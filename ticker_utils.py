"""Canonical Hong Kong ticker formatting shared by every data surface."""

from __future__ import annotations

import re


def normalize_hk_code(symbol: object) -> str:
    """Return Yahoo's HK code without suffix.

    Legacy UI/storage values sometimes pad ordinary four-digit HK codes to
    five characters (``00020``/``00148``).  Those must become ``0020`` and
    ``0148`` for Yahoo.  Genuine five-digit codes (10000 and above) remain
    five digits.
    """
    raw = str(symbol or "").strip().upper().replace(" ", "")
    if raw.endswith(".HK"):
        raw = raw[:-3]
    digits = re.sub(r"\D", "", raw)
    if not digits:
        return raw
    number = int(digits)
    if number <= 9999:
        return f"{number:04d}"
    return str(number)


def to_yahoo_hk_ticker(symbol: object) -> str:
    code = normalize_hk_code(symbol)
    return f"{code}.HK" if code else ""

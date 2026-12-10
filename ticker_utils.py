"""Canonical Hong Kong ticker formatting shared by every data surface."""

from __future__ import annotations

import re
from typing import Any, Mapping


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


def hk_ticker_storage_aliases(symbol: object) -> tuple[str, ...]:
    """Return legacy/local spellings that may represent the same HK ticker."""
    raw = str(symbol or "").strip().upper().replace(" ", "")
    raw_code = raw[:-3] if raw.endswith(".HK") else raw
    canonical = normalize_hk_code(raw)
    aliases = [raw, raw_code, canonical]
    if canonical.isdigit():
        unpadded = str(int(canonical))
        aliases.extend([unpadded, f"{canonical}.HK", f"{unpadded}.HK"])
    output = []
    seen = set()
    for alias in aliases:
        value = str(alias or "").strip().upper()
        if value and value not in seen:
            seen.add(value)
            output.append(value)
    return tuple(output)


def remove_hk_symbol_from_mapping(
    watchlist: Mapping[object, Any] | None,
    symbol: object,
) -> dict[object, Any]:
    """Remove exactly one HK ticker identity while preserving every other row."""
    removed_id = normalize_hk_code(symbol)
    if not isinstance(watchlist, Mapping):
        return {}
    return {
        key: value
        for key, value in watchlist.items()
        if normalize_hk_code(key) != removed_id
    }

"""Shared, source-traceable TOR and amplitude helpers for all app surfaces."""

from __future__ import annotations

from typing import Any, Optional, Tuple

import numpy as np
import pandas as pd

TURNOVER_STATUS_CALCULATED = "CALCULATED"
TURNOVER_STATUS_MISSING_VOLUME = "MISSING_VOLUME"
TURNOVER_STATUS_MISSING_SHARE_BASE = "MISSING_SHARE_BASE"
TURNOVER_STATUS_INVALID_SHARE_BASE = "INVALID_SHARE_BASE"
TURNOVER_STATUS_CALCULATION_ERROR = "CALCULATION_ERROR"


def _clean_series_for_num(s: object) -> pd.Series:
    if isinstance(s, pd.Series):
        return pd.to_numeric(s, errors="coerce").astype(float)
    arr = np.asarray(s, dtype=float)
    return pd.Series(np.where(np.isfinite(arr), arr, np.nan))


def compute_safe_amplitude(
    df: pd.DataFrame,
    *,
    open_col: str = "Open",
    high_col: str = "High",
    low_col: str = "Low",
    close_col: str = "Close",
) -> pd.Series:
    """Compute AASTOCKS-style daily amplitude from unadjusted OHLC rows.

    AASTOCKS defines 振幅 = (最高價 - 最低價) / 前收盤價 * 100.

    Formula: ``(High(t) - Low(t)) / Close(t-1) * 100``.  No substitute
    price is fabricated for missing/invalid High, Low or previous Close.
    Rows are calculated in ascending trade-date order and then restored to
    the caller's original order.
    """
    if not isinstance(df, pd.DataFrame) or close_col not in df.columns:
        return pd.Series(np.nan, index=getattr(df, "index", None), dtype=float)
    original_index = df.index
    work = df.sort_index(kind="stable")
    close = pd.to_numeric(work[close_col], errors="coerce").astype(float)
    high = pd.to_numeric(work[high_col], errors="coerce").astype(float) if high_col in work.columns else pd.Series(np.nan, index=work.index)
    low = pd.to_numeric(work[low_col], errors="coerce").astype(float) if low_col in work.columns else pd.Series(np.nan, index=work.index)
    previous_close = close.shift(1)
    valid = (
        np.isfinite(high) & np.isfinite(low) & np.isfinite(previous_close)
        & (high > 0) & (low > 0) & (previous_close > 0) & (high >= low)
    )
    result = ((high - low) / previous_close * 100.0).where(valid)
    return result.reindex(original_index).astype(float)


def calculate_turnover_rate(
    volume: object,
    share_base: object,
) -> Optional[float]:
    """Calculate turnover rate from volume and share base."""
    try:
        if volume is None or pd.isna(volume):
            return None
        if share_base is None or pd.isna(share_base):
            return None
        share_base_value = float(share_base)
        if share_base_value <= 0:
            return None
        return float(volume) / share_base_value * 100.0
    except Exception:
        return None


def classify_turnover_status(
    volume: object,
    share_base: object,
) -> Tuple[str, Optional[str]]:
    """Classify why turnover is or is not available for a single observation."""
    if volume is None or pd.isna(volume):
        return TURNOVER_STATUS_MISSING_VOLUME, "No usable Volume is available."
    if share_base is None or pd.isna(share_base):
        return TURNOVER_STATUS_MISSING_SHARE_BASE, "No share base is available."
    try:
        share_base_value = float(share_base)
    except Exception:
        return TURNOVER_STATUS_INVALID_SHARE_BASE, "Share base is not numeric."
    if share_base_value <= 0:
        return TURNOVER_STATUS_INVALID_SHARE_BASE, "Share base must be greater than 0."
    return TURNOVER_STATUS_CALCULATED, None


def apply_turnover_rate(
    df: pd.DataFrame,
    share_base: object,
    *,
    volume_column: str = "Volume",
) -> Tuple[pd.DataFrame, str, Optional[str]]:
    """Attach ``Volume / TotalIssuedShares * 100`` without guessed scaling."""
    result_df = df.copy()
    if volume_column not in result_df.columns:
        result_df["Turnover_Rate"] = np.nan
        return (
            result_df,
            TURNOVER_STATUS_MISSING_VOLUME,
            f"Column '{volume_column}' is not present.",
        )

    latest_volume = result_df[volume_column].iloc[-1] if len(result_df) else None
    status, reason = classify_turnover_status(latest_volume, share_base)
    if status != TURNOVER_STATUS_CALCULATED:
        result_df["Turnover_Rate"] = np.nan
        return result_df, status, reason

    sb_value = float(share_base)
    result_df["Turnover_Rate"] = (
        pd.to_numeric(result_df[volume_column], errors="coerce") / sb_value * 100
    )
    return result_df, status, reason


def build_tor_amp_diagnostics(
    df: pd.DataFrame,
    *,
    ticker: str,
    share_base: object,
    price_source: str = "unknown",
    share_base_method: str = "total_issued",
    share_base_source: str = "runtime_provider_or_cache",
    share_base_confidence: str = "unknown",
) -> pd.DataFrame:
    """Return auditable per-row inputs and outputs for TOR/Amp."""
    columns = [
        "ticker", "trade_date", "price_source", "volume_raw",
        "volume_normalized_shares", "high", "low", "previous_close",
        "share_base_raw", "share_base_normalized_shares", "share_base_method",
        "share_base_source", "share_base_confidence", "turnover_rate",
        "amplitude", "calculation_status", "warning",
    ]
    if not isinstance(df, pd.DataFrame) or df.empty:
        return pd.DataFrame(columns=columns)
    work = df.sort_index(kind="stable").copy()
    volume = pd.to_numeric(work.get("Volume"), errors="coerce")
    high = pd.to_numeric(work.get("High"), errors="coerce")
    low = pd.to_numeric(work.get("Low"), errors="coerce")
    close = pd.to_numeric(work.get("Close"), errors="coerce")
    amp = compute_safe_amplitude(work)
    tor_frame, status, reason = apply_turnover_rate(work, share_base)
    tor = tor_frame["Turnover_Rate"]
    rows = pd.DataFrame({
        "ticker": str(ticker),
        "trade_date": pd.to_datetime(work.index).strftime("%Y-%m-%d"),
        "price_source": price_source,
        "volume_raw": volume,
        "volume_normalized_shares": volume,
        "high": high,
        "low": low,
        "previous_close": close.shift(1),
        "share_base_raw": share_base,
        "share_base_normalized_shares": share_base,
        "share_base_method": share_base_method,
        "share_base_source": share_base_source,
        "share_base_confidence": share_base_confidence,
        "turnover_rate": tor,
        "amplitude": amp,
        "calculation_status": status,
        "warning": reason,
    }, index=work.index)
    invalid_amp = rows["amplitude"].isna()
    rows.loc[invalid_amp & rows["warning"].isna(), "warning"] = "Missing/invalid High, Low, or previous Close."
    return rows.reset_index(drop=True)[columns]

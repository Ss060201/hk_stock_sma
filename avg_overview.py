"""Shared calculations and rendering helpers for the Avg overview table."""

from __future__ import annotations

from typing import Any, Dict, Iterable, Optional

import numpy as np
import pandas as pd


PEAK_LOOKBACK = 212
SHORT_WINDOW = 3
SHORT_OUTPUTS = 3
LONG_WINDOW = 5
LONG_OUTPUTS = 5

OVERVIEW_COLUMNS = [
    "Code",
    "Price",
    "IID (d)",
    "Dpnc",
    "Dpnc/d",
    "Dtor",
    "Damp",
    "Davgs1",
    "Davgs2",
    "Davgs3",
    "Davgl1",
    "Davgl2",
    "Davgl3",
    "Davgl4",
    "Davgl5",
]

PERCENT_COLUMNS = [
    "Dpnc",
    "Dpnc/d",
    "Dtor",
    "Damp",
    "Davgs1",
    "Davgs2",
    "Davgs3",
    "Davgl1",
    "Davgl2",
    "Davgl3",
    "Davgl4",
    "Davgl5",
]


def _empty_result(code: object) -> Dict[str, Any]:
    result: Dict[str, Any] = {column: float("nan") for column in OVERVIEW_COLUMNS}
    result["Code"] = str(code or "").strip().upper()
    return result


def _as_numeric(work: pd.DataFrame, column: str) -> pd.Series:
    if column not in work.columns:
        return pd.Series(np.nan, index=work.index, dtype=float)
    return pd.to_numeric(work[column], errors="coerce")


def _daily_average(work: pd.DataFrame) -> pd.Series:
    """Daily Avg is the arithmetic mean of valid OHLC observations."""
    ohlc = pd.concat(
        [_as_numeric(work, column) for column in ("Open", "High", "Low", "Close")],
        axis=1,
    )
    ohlc.columns = ["Open", "High", "Low", "Close"]
    # Require all four fields so that Avg has one stable definition.
    return ohlc.mean(axis=1, skipna=False)


def _window_deviation(avg: pd.Series, anchor: int, window: int) -> float:
    """Return (window * anchor Avg - window sum) / window sum in percent."""
    start = anchor - window + 1
    if start < 0 or anchor < 0 or anchor >= len(avg):
        return float("nan")
    values = pd.to_numeric(avg.iloc[start : anchor + 1], errors="coerce")
    if len(values) != window or values.isna().any():
        return float("nan")
    denominator = float(values.sum())
    anchor_value = float(values.iloc[-1])
    if not np.isfinite(denominator) or denominator == 0 or not np.isfinite(anchor_value):
        return float("nan")
    return (window * anchor_value - denominator) / denominator * 100.0


def _current_over_history(current: object, history: pd.Series) -> float:
    """Current value divided by a historical sum that excludes current day."""
    try:
        current_value = float(current)
    except (TypeError, ValueError):
        return float("nan")
    if not np.isfinite(current_value):
        return float("nan")
    clean_history = pd.to_numeric(history, errors="coerce").dropna()
    if clean_history.empty:
        return float("nan")
    denominator = float(clean_history.sum())
    if not np.isfinite(denominator) or denominator == 0:
        return float("nan")
    return current_value / denominator * 100.0


def calculate_avg_overview_metrics(
    df: pd.DataFrame,
    code: object,
    ref_date: Optional[object] = None,
    peak_lookback: int = PEAK_LOOKBACK,
) -> Dict[str, Any]:
    """Calculate one row for the Avg overview.

    The Dtor/Damp denominator is the peak-to-yesterday slice.  The current
    observation is intentionally excluded, while its TOR/AMP remains the
    numerator.  IID is an observation-position difference (trading days).
    """
    result = _empty_result(code)
    if df is None or not isinstance(df, pd.DataFrame) or df.empty:
        return result

    work = df.copy()
    work.index = pd.to_datetime(work.index, errors="coerce")
    work = work.loc[work.index.notna()].sort_index()
    if ref_date is not None:
        try:
            work = work.loc[work.index <= pd.to_datetime(ref_date)]
        except (TypeError, ValueError):
            return result

    close = _as_numeric(work, "Close")
    work = work.loc[close.notna() & np.isfinite(close) & (close != 0)].copy()
    if work.empty:
        return result

    close = _as_numeric(work, "Close")
    high = _as_numeric(work, "High")
    current_pos = len(work) - 1
    current_price = float(close.iloc[current_pos])
    result["Price"] = current_price

    lookback = max(1, min(int(peak_lookback), len(work)))
    window_start = len(work) - lookback
    daily_peak = pd.concat([close, high], axis=1).max(axis=1, skipna=True)
    peak_window = daily_peak.iloc[window_start:]
    finite_peak = peak_window[np.isfinite(peak_window)]
    if finite_peak.empty:
        return result
    peak_price = float(finite_peak.max())
    # Repeated highs use the most recent observation.
    peak_candidates = np.flatnonzero(np.isclose(daily_peak.to_numpy(dtype=float), peak_price, equal_nan=False))
    peak_candidates = peak_candidates[peak_candidates >= window_start]
    if peak_candidates.size == 0:
        return result
    peak_pos = int(peak_candidates[-1])
    iid = current_pos - peak_pos
    result["IID (d)"] = int(iid)
    result["Dpnc"] = (current_price / peak_price - 1.0) * 100.0 if peak_price != 0 else float("nan")
    result["Dpnc/d"] = result["Dpnc"] / iid if iid > 0 else float("nan")

    # History ends at current_pos - 1.  This is the explicit no-current-day rule.
    history_slice = slice(peak_pos, current_pos)
    turnover = _as_numeric(work, "Turnover_Rate")
    amplitude = _as_numeric(work, "AMP")
    result["Dtor"] = _current_over_history(turnover.iloc[current_pos], turnover.iloc[history_slice])
    result["Damp"] = _current_over_history(amplitude.iloc[current_pos], amplitude.iloc[history_slice])

    avg = _daily_average(work)
    for offset in range(SHORT_OUTPUTS):
        # Davgs1 includes today; Davgs2/3 end one/two trading days earlier.
        result[f"Davgs{offset + 1}"] = _window_deviation(avg, current_pos - offset, SHORT_WINDOW)
    for offset in range(1, LONG_OUTPUTS + 1):
        # Every long window ends before today; Davgl1 ends at t-1.
        result[f"Davgl{offset}"] = _window_deviation(avg, current_pos - offset, LONG_WINDOW)
    return result


def build_avg_overview_frame(rows: Iterable[Dict[str, Any]]) -> pd.DataFrame:
    """Return a stable, ordered DataFrame for desktop and mobile rendering."""
    frame = pd.DataFrame(list(rows or []))
    if frame.empty:
        return pd.DataFrame(columns=OVERVIEW_COLUMNS)
    for column in OVERVIEW_COLUMNS:
        if column not in frame.columns:
            frame[column] = float("nan")
    return frame[OVERVIEW_COLUMNS]


def render_avg_overview_table(st_module: Any, rows: Iterable[Dict[str, Any]], key: str) -> None:
    """Render the shared horizontally scrollable overview table."""
    frame = build_avg_overview_frame(rows)
    if frame.empty:
        return
    st_module.markdown("### Avg（每日均值）变化率总览")
    formatters = {"Price": "{:.2f}", "IID (d)": "{:.0f}"}
    formatters.update({column: "{:+.2f}%" for column in PERCENT_COLUMNS})

    def color_value(value: object) -> str:
        try:
            numeric = float(value)
        except (TypeError, ValueError):
            return ""
        if not np.isfinite(numeric) or numeric == 0:
            return ""
        return "color: #15803d" if numeric > 0 else "color: #dc2626"

    styled = frame.style.format(formatters, na_rep="—")
    if hasattr(styled, "map"):
        styled = styled.map(color_value, subset=PERCENT_COLUMNS)
    else:  # pandas 2.0 compatibility
        styled = styled.applymap(color_value, subset=PERCENT_COLUMNS)
    st_module.dataframe(
        styled,
        use_container_width=True,
        hide_index=True,
        height=min(460, 42 + 35 * len(frame)),
        key=key,
    )



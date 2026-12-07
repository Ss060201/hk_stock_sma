"""Shared trend coefficients and 17-trading-day decline trigger."""

from __future__ import annotations

import numpy as np
import pandas as pd


TREND_DISTRIBUTION_NUMERATORS = [
    4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17.5,
    19, 20.5, 23, 26, 29, 32, 35, 38, 41, 45, 50, 55, 60,
    67, 74, 81, 88, 95, 102, 109,
]

# The published three-decimal Factor columns in Figures 1–3 are authoritative.
# They are kept literal because the 74/9 row shown in the sheet (0.612/1.635)
# intentionally differs from a fresh formula evaluation.
DOWNTREND_FACTORS = [
    0.035, 0.044, 0.052, 0.061, 0.070, 0.079, 0.087, 0.096,
    0.105, 0.114, 0.122, 0.131, 0.140, 0.153, 0.166, 0.179,
    0.201, 0.227, 0.253, 0.280, 0.306, 0.332, 0.358, 0.393,
    0.437, 0.481, 0.524, 0.586, 0.612, 0.708, 0.769, 0.830,
    0.891, 0.953,
]

UPTREND_FACTORS = [
    1.050, 1.122, 1.205, 1.300, 1.413, 1.635, 1.708, 1.907,
    2.081, 2.289, 2.543, 2.791, 3.011, 3.269, 3.576, 3.946,
    4.401, 4.975, 5.582, 6.023, 6.539, 7.152, 7.629, 8.173,
    8.802, 9.536, 10.403, 11.443, 12.714, 14.304, 16.347,
    19.071, 22.886, 28.607,
]

D17_TRADING_DAYS = 17
D17_TRIGGER_PERCENT = -50.0


def calculate_d17_series(close: pd.Series) -> pd.Series:
    """Current close versus the highest close in the prior 17 trading rows."""
    numeric = pd.to_numeric(close, errors="coerce")
    base = (
        numeric.shift(1)
        .rolling(D17_TRADING_DAYS, min_periods=D17_TRADING_DAYS)
        .max()
        .replace(0, np.nan)
    )
    result = (numeric / base - 1.0) * 100.0
    return result.where(np.isfinite(result))


def latest_d17_value(close: pd.Series) -> float:
    values = calculate_d17_series(close)
    if values.empty or pd.isna(values.iloc[-1]):
        return float("nan")
    return float(values.iloc[-1])


def is_d17_triggered(value: object) -> bool:
    try:
        numeric = float(value)
    except (TypeError, ValueError):
        return False
    return bool(np.isfinite(numeric) and numeric < D17_TRIGGER_PERCENT)

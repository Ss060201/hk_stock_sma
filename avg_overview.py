"""Shared calculations and rendering helpers for the Avg overview table."""

from __future__ import annotations

from html import escape
from typing import Any, Dict, Iterable, Optional
from urllib.parse import quote

import numpy as np
import pandas as pd

from trend_utils import DOWNTREND_FACTORS, is_d17_triggered, latest_d17_value
from williams_signals import calculate_new_trigger_signals


PEAK_LOOKBACK = 212
SHORT_WINDOW = 3
SHORT_OUTPUTS = 3
LONG_WINDOW = 5
LONG_OUTPUTS = 5
HISTORY_SUM_DAYS = 14
TTOR_DISPLAY_DAYS = 7
TTOR_HISTORY_COLUMNS = ["Ttor"] + [f"Ttor-{offset}" for offset in range(1, TTOR_DISPLAY_DAYS)]
TTOR_DISPLAY_FORMAT = "{:.2f}"
TUR_DISPLAY_FORMAT = "{:.3f}"
AMP_DISPLAY_FORMAT = "{:.2f}"
UPTREND_TRIGGER_DEV = 1.205
SIGNAL_AUTO_RESET_TRADING_DAYS = 5

TRIGGER_SIGNAL_DEFINITIONS = [
    ("TS1", "下跌趨勢 Dev 低於係數後向上收復", "_TS1_downtrend_recovery", "_TS1_date"),
    ("TS2", "上升趨勢 Dev 大於 1.205", "_TS2_uptrend_1205", "_TS2_date"),
    ("TS3", "D17 跌幅 > 50% 且 Wd < -98，收市後計數 28 個 Wh，Wh 為最近 28 個最低值", "_TS3_williams_bottom", "_TS3_date"),
    ("TS4", "Ttor 連續 3 天小於 40%", "_Ttor_lt40_3d", "_TS4_date"),
    ("TS5", "Ttor 連續 3 天大於 250%", "_Ttor_gt250_3d", "_TS5_date"),
    ("TS6", "Tamp 連續 3 天小於 40%", "_Tamp_lt40_3d", "_TS6_date"),
    ("TS7", "AvgDev 連續超過 14 個交易日 < 0，其後首次 > 0", "_TS7_avgdev_recovery", "_TS7_date"),
    ("TS8", "Dev=(P-Pmax57)/Pmax57 < -0.306；Wd < -98 起計，28 日內維持 -100 至 -80、連續 10 日 < -96；最近 28 Wh 從 -100 回升", "_TS8_williams_rebound", "_TS8_date"),
    ("TS9", "最新 Wh 為最近 28 個小時級別 Williams 指數的最低值", "_TS9_williams_low", "_TS9_date"),
]


def format_cp_display(value: object) -> str:
    """Show HK prices with at most three decimals and no redundant zero tail."""
    try:
        return f"{float(value):.3f}".rstrip("0").rstrip(".")
    except (TypeError, ValueError):
        return "—"

OVERVIEW_COLUMNS = [
    "Code",
    "Price",
    "IID (d)",
    "Dpnc",
    "Dpnc/d",
    "Ttor",
    "Tamp",
    "Davgs1",
    "Davgs2",
    "Davgs3",
    "Davgl1",
    "Davgl2",
    "Davgl3",
    "Davgl4",
    "Davgl5",
]

INTERNAL_ALERT_COLUMNS = [
    "_TS1_downtrend_recovery",
    "_TS2_uptrend_1205",
    "_Ttor_gt250_3d",
    "_Ttor_lt40_3d",
    "_Tamp_lt40_3d",
    "_D17_drop_50",
    "_TS3_williams_bottom",
    "_TS7_avgdev_recovery",
    "_TS8_williams_rebound",
    "_TS9_williams_low",
]

INTERNAL_SIGNAL_DATE_COLUMNS = [f"_TS{number}_date" for number in range(1, 10)]

PERCENT_COLUMNS = [
    "Dpnc",
    "Dpnc/d",
    "Ttor",
    "Tamp",
    "Davgs1",
    "Davgs2",
    "Davgs3",
    "Davgl1",
    "Davgl2",
    "Davgl3",
    "Davgl4",
    "Davgl5",
]

SORT_MODES = [
    "原始順序",
    "Dpnc (%)",
    "IID (d)",
    "Davgs1",
    "Davgs2",
    "Davgs3",
    "Ttor",
    "Ttor 連續3天 > 250%",
    "Ttor 連續3天 < 40%",
    "Tamp 連續3天 < 40%",
]


def _empty_result(code: object) -> Dict[str, Any]:
    result: Dict[str, Any] = {column: float("nan") for column in OVERVIEW_COLUMNS}
    result.update({column: False for column in INTERNAL_ALERT_COLUMNS})
    result.update({column: None for column in INTERNAL_SIGNAL_DATE_COLUMNS})
    result["_williams_hourly_ready"] = False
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


def _prior_window_deviation(avg: pd.Series, anchor: int, window: int) -> float:
    """Compare anchor Avg with the sum of the preceding window, excluding anchor."""
    start = anchor - window
    if start < 0 or anchor < 0 or anchor >= len(avg):
        return float("nan")
    values = pd.to_numeric(avg.iloc[start:anchor], errors="coerce")
    anchor_value = pd.to_numeric(pd.Series([avg.iloc[anchor]]), errors="coerce").iloc[0]
    if len(values) != window or values.isna().any() or pd.isna(anchor_value):
        return float("nan")
    denominator = float(values.sum())
    anchor_value = float(anchor_value)
    if not np.isfinite(denominator) or denominator == 0 or not np.isfinite(anchor_value):
        return float("nan")
    return (window * anchor_value - denominator) / denominator * 100.0


def _current_over_history(current: object, history: pd.Series) -> float:
    """Return 14 * current / sum(previous 14 trading days), in percent."""
    try:
        current_value = float(current)
    except (TypeError, ValueError):
        return float("nan")
    if not np.isfinite(current_value):
        return float("nan")
    clean_history = pd.to_numeric(history, errors="coerce")
    if len(clean_history) != HISTORY_SUM_DAYS or clean_history.isna().any():
        return float("nan")
    denominator = float(clean_history.sum())
    if not np.isfinite(denominator) or denominator == 0:
        return float("nan")
    return HISTORY_SUM_DAYS * current_value / denominator * 100.0


def _ratio_series(series: pd.Series) -> pd.Series:
    """Vector of 14 * value(t) / sum(t-14..t-1), expressed in percent."""
    numeric = pd.to_numeric(series, errors="coerce")
    history_sum = numeric.shift(1).rolling(HISTORY_SUM_DAYS, min_periods=HISTORY_SUM_DAYS).sum()
    history_count = numeric.shift(1).rolling(HISTORY_SUM_DAYS, min_periods=HISTORY_SUM_DAYS).count()
    ratio = HISTORY_SUM_DAYS * numeric / history_sum.replace(0, np.nan) * 100.0
    return ratio.where(history_count == HISTORY_SUM_DAYS)


def add_ttor_history_columns(
    frame: pd.DataFrame,
    turnover_column: str = "Turnover_Rate",
    days: int = TTOR_DISPLAY_DAYS,
) -> pd.DataFrame:
    """Append Ttor(t)..Ttor(t-6) without changing the source row order.

    Each Ttor observation uses that observation's preceding 14 trading rows
    (t-14..t-1).  The shifted display columns therefore expose seven
    consecutive, independently calculated Ttor values without future data.
    """
    result = frame.copy() if isinstance(frame, pd.DataFrame) else pd.DataFrame()
    display_days = max(1, int(days))
    turnover = _as_numeric(result, turnover_column)
    ttor = _ratio_series(turnover)
    for offset in range(display_days):
        column = "Ttor" if offset == 0 else f"Ttor-{offset}"
        result[column] = ttor.shift(offset)
    return result


def _last_three_all(series: pd.Series, predicate: Any) -> bool:
    values = pd.to_numeric(series, errors="coerce").tail(3)
    return bool(len(values) == 3 and values.notna().all() and predicate(values).all())


def _current_true_run_start(mask: pd.Series) -> Optional[str]:
    """Return the first trade date of the currently active True run."""
    values = pd.Series(mask, index=mask.index).fillna(False).astype(bool)
    if values.empty or not bool(values.iloc[-1]):
        return None
    start = len(values) - 1
    while start > 0 and bool(values.iloc[start - 1]):
        start -= 1
    try:
        return pd.Timestamp(values.index[start]).strftime("%Y-%m-%d")
    except (TypeError, ValueError):
        return None


def _signal_auto_reset_due(index: pd.Index, trigger_date: Optional[object]) -> bool:
    """Return True on the fifth trading row after a signal first triggered."""
    if not trigger_date or index is None or len(index) == 0:
        return False
    dates = pd.to_datetime(pd.Index(index), errors="coerce")
    try:
        trigger = pd.Timestamp(trigger_date).normalize()
    except (TypeError, ValueError):
        return False
    valid_positions = np.flatnonzero(dates.notna() & (dates.normalize() == trigger))
    if valid_positions.size == 0:
        return False
    trading_days_after_trigger = len(dates) - 1 - int(valid_positions[-1])
    return trading_days_after_trigger >= SIGNAL_AUTO_RESET_TRADING_DAYS


def calculate_avg_overview_metrics(
    df: pd.DataFrame,
    code: object,
    ref_date: Optional[object] = None,
    peak_lookback: int = PEAK_LOOKBACK,
    pb_value: Optional[object] = None,
    hourly_data: Optional[pd.DataFrame] = None,
    now: Optional[object] = None,
) -> Dict[str, Any]:
    """Calculate one row for the Avg overview.

    Ttor/Tamp compare the current value with the average of the previous
    14 trading days.  Their denominator slice is exactly t-14..t-1, so the
    current observation never enters the sum.  IID is an observation-position
    difference (trading days).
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

    signal_work = work.copy()  # do not bridge missing daily values in TS7
    close = _as_numeric(work, "Close")
    work = work.loc[close.notna() & np.isfinite(close) & (close != 0)].copy()
    if work.empty:
        return result

    close = _as_numeric(work, "Close")
    high = _as_numeric(work, "High")
    current_pos = len(work) - 1
    current_price = float(close.iloc[current_pos])
    result["Price"] = current_price
    # Keep D17 as an independent diagnostic; it is no longer sufficient for TS3.
    result["_D17_drop_50"] = is_d17_triggered(latest_d17_value(close))
    result.update(calculate_new_trigger_signals(signal_work, hourly_data, ref_date, now))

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

    # TS1 follows the existing Pmax downtrend factor ladder.  A recovery is a
    # fresh upward crossing: the preceding close was at/below a listed factor
    # of Pmax and the current close has moved back above it.
    if current_pos > 0 and peak_price > 0:
        previous_price = float(close.iloc[current_pos - 1])
        previous_dev = previous_price / peak_price
        current_dev = current_price / peak_price
        result["_TS1_downtrend_recovery"] = any(
            previous_dev <= float(factor) < current_dev
            for factor in DOWNTREND_FACTORS
        )
        if result["_TS1_downtrend_recovery"]:
            result["_TS1_date"] = pd.Timestamp(work.index[current_pos]).strftime("%Y-%m-%d")

    # TS2 reuses the buy-point definition Dev=CP/Pb.  Use the saved Pb when
    # supplied; otherwise use the same 212-row Low fallback as the stock page.
    pb = pd.to_numeric(pd.Series([pb_value]), errors="coerce").iloc[0]
    if pd.isna(pb) or not np.isfinite(float(pb)) or float(pb) <= 0:
        low_window = _as_numeric(work.iloc[-lookback:], "Low")
        low_window = low_window[np.isfinite(low_window) & (low_window > 0)]
        pb = float(low_window.min()) if not low_window.empty else float("nan")
    if pd.notna(pb) and np.isfinite(float(pb)) and float(pb) > 0:
        uptrend_mask = (close / float(pb)) > UPTREND_TRIGGER_DEV
        result["_TS2_uptrend_1205"] = bool(uptrend_mask.iloc[-1])
        result["_TS2_date"] = _current_true_run_start(uptrend_mask)

    turnover = _as_numeric(work, "Turnover_Rate")
    amplitude = _as_numeric(work, "AMP")
    ttor_series = _ratio_series(turnover)
    tamp_series = _ratio_series(amplitude)
    result["Ttor"] = float(ttor_series.iloc[current_pos]) if pd.notna(ttor_series.iloc[current_pos]) else float("nan")
    result["Tamp"] = float(tamp_series.iloc[current_pos]) if pd.notna(tamp_series.iloc[current_pos]) else float("nan")
    result["_Ttor_gt250_3d"] = _last_three_all(ttor_series, lambda s: s > 250.0)
    result["_Ttor_lt40_3d"] = _last_three_all(ttor_series, lambda s: s < 40.0)
    result["_Tamp_lt40_3d"] = _last_three_all(tamp_series, lambda s: s < 40.0)
    ttor_valid = ttor_series.notna() & np.isfinite(ttor_series)
    tamp_valid = tamp_series.notna() & np.isfinite(tamp_series)
    ttor_lt_hits = ((ttor_series < 40.0) & ttor_valid).rolling(3, min_periods=3).sum().eq(3)
    ttor_gt_hits = ((ttor_series > 250.0) & ttor_valid).rolling(3, min_periods=3).sum().eq(3)
    tamp_lt_hits = ((tamp_series < 40.0) & tamp_valid).rolling(3, min_periods=3).sum().eq(3)
    result["_TS4_date"] = _current_true_run_start(ttor_lt_hits)
    result["_TS5_date"] = _current_true_run_start(ttor_gt_hits)
    result["_TS6_date"] = _current_true_run_start(tamp_lt_hits)

    # Keep each continuously active signal visible for five subsequent trading
    # rows.  On the fifth trading day after its first trigger it is reset; it
    # can appear again only after the condition clears and starts a new run.
    for _, _, flag_column, date_column in TRIGGER_SIGNAL_DEFINITIONS:
        if (
            flag_column
            and date_column
            and bool(result.get(flag_column, False))
            and _signal_auto_reset_due(work.index, result.get(date_column))
        ):
            result[flag_column] = False

    avg = _daily_average(work)
    for offset in range(SHORT_OUTPUTS):
        # Davgs1 includes today; Davgs2/3 end one/two trading days earlier.
        result[f"Davgs{offset + 1}"] = _window_deviation(avg, current_pos - offset, SHORT_WINDOW)
    for output_no in range(1, LONG_OUTPUTS + 1):
        # Design: Davgl1 anchor=n-3 and prior window=n-8..n-4.
        # Davgl2..5 then advance the anchor backward one trading day each.
        anchor = current_pos - (output_no + 2)
        result[f"Davgl{output_no}"] = _prior_window_deviation(avg, anchor, LONG_WINDOW)
    return result


def build_avg_overview_frame(rows: Iterable[Dict[str, Any]]) -> pd.DataFrame:
    """Return a stable, ordered DataFrame for desktop and mobile rendering."""
    frame = pd.DataFrame(list(rows or []))
    if frame.empty:
        return pd.DataFrame(columns=OVERVIEW_COLUMNS)
    for column in OVERVIEW_COLUMNS:
        if column not in frame.columns:
            frame[column] = float("nan")
    for column in INTERNAL_ALERT_COLUMNS:
        if column not in frame.columns:
            frame[column] = False
        frame[column] = frame[column].fillna(False).astype(bool)
    for column in INTERNAL_SIGNAL_DATE_COLUMNS:
        if column not in frame.columns:
            frame[column] = None
    return frame[OVERVIEW_COLUMNS + INTERNAL_ALERT_COLUMNS + INTERNAL_SIGNAL_DATE_COLUMNS]


def sort_and_filter_avg_overview_frame(
    frame: pd.DataFrame,
    mode: str,
    descending: bool = True,
) -> pd.DataFrame:
    """Apply the overview's user-selected metric sort or threshold filter."""
    if frame is None or frame.empty or mode == "原始順序":
        return frame
    rules = {
        "Ttor 連續3天 > 250%": ("Ttor", "_Ttor_gt250_3d", False),
        "Ttor 連續3天 < 40%": ("Ttor", "_Ttor_lt40_3d", True),
        "Tamp 連續3天 < 40%": ("Tamp", "_Tamp_lt40_3d", True),
    }
    if mode in rules:
        column, alert_column, ascending = rules[mode]
        numeric = pd.to_numeric(frame[column], errors="coerce")
        filtered = frame.loc[numeric.notna() & frame[alert_column].fillna(False)].copy()
        return filtered.sort_values(column, ascending=ascending, na_position="last", kind="stable")
    metric_columns = {
        "Dpnc (%)": "Dpnc",
        "IID (d)": "IID (d)",
        "Davgs1": "Davgs1",
        "Davgs2": "Davgs2",
        "Davgs3": "Davgs3",
        "Ttor": "Ttor",
    }
    column = metric_columns.get(mode)
    if column is None:
        return frame
    return frame.sort_values(column, ascending=not descending, na_position="last", kind="stable")


def build_trigger_signal_rows(
    rows: Iterable[Dict[str, Any]],
    suppressed: Optional[Dict[str, bool]] = None,
) -> list[Dict[str, Any]]:
    """Build TS1..TS9 rows from the shared overview calculations."""
    frame = build_avg_overview_frame(rows)
    output: list[Dict[str, Any]] = []
    suppressed = suppressed or {}
    for signal_code, details, flag_column, date_column in TRIGGER_SIGNAL_DEFINITIONS:
        codes: list[str] = []
        dates: list[str] = []
        if flag_column and not frame.empty:
            active = frame.loc[frame[flag_column].fillna(False)].copy()
            for _, row in active.iterrows():
                code = str(row.get("Code") or "").strip().upper()
                if not code or suppressed.get(f"{signal_code}|{code}", False):
                    continue
                codes.append(code)
                date_value = row.get(date_column) if date_column else None
                dates.append(str(date_value or "—"))
        output.append({"S code": signal_code, "Code": codes, "Date STd": dates, "details": details})
    return output


def render_trigger_signal_list(st_module: Any, rows: Iterable[Dict[str, Any]]) -> None:
    """Render the homepage trigger list in its compact five-column table."""
    rows = list(rows or [])
    frame = build_avg_overview_frame(rows)
    session_state = getattr(st_module, "session_state", {})
    try:
        suppressed = dict(session_state.get("trigger_signal_suppressed", {}) or {})
    except Exception:
        suppressed = {}

    # Reset is latched only while the same condition remains active.  Once it
    # becomes false, re-arm that stock/signal for the next fresh trigger.
    if not frame.empty:
        for signal_code, _, flag_column, _ in TRIGGER_SIGNAL_DEFINITIONS:
            if not flag_column:
                continue
            for _, row in frame.iterrows():
                code = str(row.get("Code") or "").strip().upper()
                if code and not bool(row.get(flag_column, False)):
                    suppressed.pop(f"{signal_code}|{code}", None)
    try:
        session_state["trigger_signal_suppressed"] = suppressed
    except Exception:
        pass

    signal_rows = build_trigger_signal_rows(rows, suppressed=suppressed)
    body = []
    for item in signal_rows:
        links = []
        dates = []
        reset_links = []
        for index, code in enumerate(item["Code"]):
            code_text = str(code).strip().upper()
            # Use the same normal stock-page entry route as the working
            # navigation controls.  The former wl_section/data hash forced a
            # deep render before the page had finished loading.
            href = f"?wl_action=nav&amp;wl_ticker={quote(code_text)}"
            links.append(f'<a href="{href}" target="_self">{escape(code_text)}</a>')
            dates.append(escape(item["Date STd"][index]))
            reset_href = (
                f"?wl_action=signal_reset&amp;wl_ticker={quote(code_text)}"
                f"&amp;signal_id={quote(item['S code'])}#trigger-signals"
            )
            reset_links.append(f'<a href="{reset_href}" target="_self">Reset</a>')
        code_html = "<br>".join(links) if links else "—"
        date_html = "<br>".join(dates) if dates else "—"
        reset_html = "<br>".join(reset_links) if reset_links else "—"
        body.append(
            "<tr>"
            f"<td>{escape(item['S code'])}</td>"
            f"<td>{code_html}</td>"
            f"<td>{reset_html}</td>"
            f"<td>{date_html}</td>"
            f"<td>{escape(item['details'])}</td>"
            "</tr>"
        )
    st_module.markdown(
        """
        <style>
        .trigger-signal-table-wrap{width:100%;overflow-x:auto;-webkit-overflow-scrolling:touch;margin:0 0 1rem 0}
        .trigger-signal-table{width:100%;border-collapse:collapse;table-layout:fixed;margin:0}
        .trigger-signal-table th,.trigger-signal-table td{border:1px solid #6b7280;padding:.38rem .35rem;text-align:left;vertical-align:top;line-height:2.325}
        .trigger-signal-table th{background:#84cc16;color:#17220a}
        .trigger-signal-table th:nth-child(1),.trigger-signal-table td:nth-child(1){width:11%;font-weight:700;white-space:nowrap}
        .trigger-signal-table th:nth-child(2),.trigger-signal-table td:nth-child(2){width:24%;white-space:nowrap}
        .trigger-signal-table th:nth-child(3),.trigger-signal-table td:nth-child(3){width:15%;white-space:nowrap}
        .trigger-signal-table th:nth-child(4),.trigger-signal-table td:nth-child(4){width:27%;white-space:nowrap}
        .trigger-signal-table th:nth-child(5),.trigger-signal-table td:nth-child(5){width:23%;overflow-wrap:anywhere}
        .trigger-signal-table a{display:inline-block;font-weight:750;color:#075985;text-decoration:underline}
        @media (max-width:640px){
          .trigger-signal-table th,.trigger-signal-table td{padding:.3rem .2rem;font-size:.76rem;line-height:2.25}
        }
        </style>
        <h3 id="trigger-signals">Trigger signal list</h3>
        <div class="trigger-signal-table-wrap">
        <table class="trigger-signal-table">
          <thead><tr><th>S code</th><th>Code</th><th>Reset</th><th>Date STd</th><th>details</th></tr></thead>
          <tbody>
        """
        + "".join(body)
        + "</tbody></table></div>",
        unsafe_allow_html=True,
    )


def render_avg_overview_table(st_module: Any, rows: Iterable[Dict[str, Any]], key: str) -> None:
    """Render the shared horizontally scrollable overview table."""
    frame = build_avg_overview_frame(rows)
    if frame.empty:
        return
    st_module.markdown("### Avg（每日均值）变化率总览")
    mode = st_module.selectbox(
        "排序／篩選",
        SORT_MODES,
        key=f"{key}_sort_mode",
    )
    descending = st_module.checkbox(
        "數值排序使用遞減",
        value=True,
        key=f"{key}_sort_desc",
    )
    frame = sort_and_filter_avg_overview_frame(frame, mode, descending)
    if frame.empty:
        st_module.info("沒有符合目前條件的股票。")
        return
    alerts = []
    for _, row in frame.iterrows():
        code = str(row.get("Code") or "")
        if bool(row.get("_Ttor_gt250_3d", False)):
            alerts.append(f"{code}: Ttor 連續3天 > 250%")
        if bool(row.get("_Ttor_lt40_3d", False)):
            alerts.append(f"{code}: Ttor 連續3天 < 40%")
        if bool(row.get("_Tamp_lt40_3d", False)):
            alerts.append(f"{code}: Tamp 連續3天 < 40%")
    if alerts:
        st_module.warning("預警｜" + "；".join(alerts))
    d17_codes = set(
        frame.loc[frame["_D17_drop_50"].fillna(False), "Code"].astype(str)
    )
    frame = frame[OVERVIEW_COLUMNS]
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
    code_style = lambda value: (
        "background-color:#fde047;color:#991b1b;font-weight:800"
        if str(value) in d17_codes else ""
    )
    if hasattr(styled, "map"):
        styled = styled.map(code_style, subset=["Code"])
    else:
        styled = styled.applymap(code_style, subset=["Code"])
    st_module.dataframe(
        styled,
        use_container_width=True,
        hide_index=True,
        height=min(460, 42 + 35 * len(frame)),
        key=key,
    )



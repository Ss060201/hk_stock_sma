"""Williams %R(35), the 57-day data list and shared trigger conditions.

Daily observations are Hong Kong trading dates; hourly observations are completed
60-trading-minute candles ending at the five times specified in the data list.
All rolling computations use trailing observations only.
"""
from __future__ import annotations

from html import escape

import numpy as np
import pandas as pd

from trend_utils import calculate_d17_series

WILLIAMS_PERIOD = 35
DISPLAY_DAYS = 57
DAILY_WINDOWS = (5, 8, 13, 21, 35)
HOURLY_WINDOWS = (3, 5, 8, 21, 35)
HOURLY_TIMES = ("10:30", "11:30", "13:30", "14:30", "15:30")
HK_TZ = "Asia/Hong_Kong"
SIGNAL_HOLD_DAYS = 5


def _hk_index(index):
    dates = pd.DatetimeIndex(pd.to_datetime(index, errors="coerce"))
    if dates.tz is not None:
        dates = dates.tz_convert(HK_TZ).tz_localize(None)
    return dates


def _hk_now(now=None):
    value = pd.Timestamp.now(tz=HK_TZ) if now is None else pd.Timestamp(now)
    return value.tz_convert(HK_TZ).tz_localize(None) if value.tzinfo else value


def _clean(frame, daily=False):
    if not isinstance(frame, pd.DataFrame) or frame.empty:
        return pd.DataFrame(columns=["High", "Low", "Close"], index=pd.DatetimeIndex([]))
    work = frame.copy()
    work.index = _hk_index(work.index)
    if daily:
        work.index = work.index.normalize()
    work = work.loc[work.index.notna()].sort_index()
    work = work.loc[~work.index.duplicated(keep="last")]
    for col in ("High", "Low", "Close"):
        work[col] = pd.to_numeric(work[col], errors="coerce") if col in work else np.nan
    return work


def calculate_williams_r(frame: pd.DataFrame, period: int = WILLIAMS_PERIOD) -> pd.Series:
    """-100 * (highest high - close) / (highest high - lowest low)."""
    high, low, close = (pd.to_numeric(frame[c], errors="coerce") for c in ("High", "Low", "Close"))
    valid = np.isfinite(high) & np.isfinite(low) & np.isfinite(close) & (high >= close) & (close >= low) & (low > 0)
    hh = high.where(valid).rolling(period, min_periods=period).max()
    ll = low.where(valid).rolling(period, min_periods=period).min()
    wr = -100.0 * (hh - close.where(valid)) / (hh - ll).replace(0, np.nan)
    return wr.where(np.isfinite(wr)).clip(-100.0, 0.0)


def calculate_avg_dev(close: pd.Series) -> pd.Series:
    """Same six Dev0..5 values as the Pmax table; require all six."""
    prices = pd.to_numeric(close, errors="coerce")
    prices = prices.where(np.isfinite(prices) & prices.gt(0))
    avg3 = prices.rolling(3, min_periods=3).mean()
    devs = [(prices - avg3.shift(k)) / avg3.shift(k) * 100.0 for k in range(6)]
    return pd.concat(devs, axis=1).mean(axis=1, skipna=False).rename("AvgDev")


def avgdev_crossovers(avgdev: pd.Series) -> pd.Series:
    """Strictly more than 14 consecutive negative observations, then >0."""
    negative = avgdev.lt(0)
    # Zero, missing data, or any positive observation breaks the negative run.
    return avgdev.gt(0) & negative.shift(1, fill_value=False).rolling(15, min_periods=15).sum().eq(15)


def prepare_williams(daily, hourly=None, ref_date=None, now=None):
    """Align the provider bars to trading dates and discard unfinished/future bars.

    Missing scheduled candles are NaN, not fabricated prices or bridged windows.
    The latest date may contain only the hourly candles that have closed so far.
    """
    now = _hk_now(now)
    ref = _hk_now(ref_date).normalize() if ref_date is not None else now.normalize()
    cutoff = min(now, ref + pd.Timedelta(days=1) - pd.Timedelta(nanoseconds=1))
    day = _clean(daily, daily=True)
    day = day.loc[day.index <= cutoff.normalize()]
    # Wd is explicitly the close-of-day reading, not the live partial daily bar.
    closed = day.index + pd.Timedelta(hours=16) <= cutoff
    wd = calculate_williams_r(day).where(closed)

    hour = _clean(hourly)
    hour = hour.loc[hour.index <= cutoff]
    # Build exactly the five user-specified trading-hour slots per trading day.
    # This prevents a missing bar from quietly shortening a 28/35-bar window.
    grid = pd.DatetimeIndex([
        date + pd.Timedelta(hours=int(t[:2]), minutes=int(t[3:]))
        for date in day.index for t in HOURLY_TIMES
    ])
    grid = grid[grid <= cutoff]
    # No provider history: an empty series is sufficient and avoids thousands
    # of artificial NaN slots. Otherwise keep missing slots from first date onward.
    grid = grid[grid >= hour.index[0].normalize()] if len(hour) else grid[:0]
    hourly_aligned = hour.reindex(grid)
    wh = calculate_williams_r(hourly_aligned)
    return day, wd, wh


def build_williams_data_list(daily, hourly=None, ref_date=None, now=None) -> pd.DataFrame:
    day, wd, wh = prepare_williams(daily, hourly, ref_date, now)
    data = pd.DataFrame(index=day.index)
    data["Wd"] = wd
    for n in DAILY_WINDOWS:
        data[f"AVGwd {n}"] = wd.rolling(n, min_periods=n).mean()
    for n in HOURLY_WINDOWS:
        roll = wh.rolling(n, min_periods=n).mean()
        # At each date take the last elapsed slot, even if its value is missing.
        data[f"AVGwh {n}"] = roll.groupby(roll.index.normalize()).agg(lambda x: x.iloc[-1])
    for time in HOURLY_TIMES:
        readings = wh[wh.index.strftime("%H:%M") == time]
        data[f"Wh {time}"] = pd.Series(readings.to_numpy(), index=readings.index.normalize())
    data = data.tail(DISPLAY_DAYS).copy()
    data.insert(0, "Date", data.index.strftime("%Y-%m-%d"))
    return data.reset_index(drop=True)


def _recent_minima(wh):
    return wh.notna() & wh.eq(wh.rolling(28, min_periods=28).min())


def _oversold_setup(wd, dev):
    """TS8 setup: an episode starts at Wd<-98, remains in [-100,-80],
    contains 10 consecutive Wd<-96, and is no older than 28 trading days.
    """
    ready = pd.Series(False, index=wd.index)
    start = None
    run = 0
    qualified = False
    for i, value in enumerate(wd):
        if pd.isna(value) or not -100 <= value <= -80:
            start, run, qualified = None, 0, False
            continue
        if start is not None and i - start >= 28:
            start, run, qualified = None, 0, False
        if start is None and value < -98:
            start = i
        if start is None:
            continue
        run = run + 1 if value < -96 else 0
        qualified |= run >= 10
        ready.iloc[i] = qualified and pd.notna(dev.iloc[i]) and dev.iloc[i] < -0.306
    return ready


def _ts3_events(wd, d17, wh):
    """Arm after D17<-50 and closing Wd<-98; count from the next hourly bar.
    Trigger at the first qualifying 28-bar minimum once 28 bars have elapsed.
    """
    armed_days = (d17.lt(-50) & wd.lt(-98))
    starts = list(wd.index[armed_days & ~armed_days.shift(1, fill_value=False)])
    minima = _recent_minima(wh)
    events = []
    for i, day in enumerate(starts):
        pos = wd.index.get_loc(day)
        if not len(wh) or pos + 1 >= len(wd) or wh.index[0].normalize() > wd.index[pos + 1]:
            continue  # setup predates available intraday history
        end = starts[i + 1] + pd.Timedelta(hours=16) if i + 1 < len(starts) else pd.Timestamp.max
        eligible = minima.loc[(minima.index > day + pd.Timedelta(hours=16)) & (minima.index <= end)]
        # First 27 bars cannot qualify even if the global trailing minimum does.
        hit = eligible.iloc[27:]
        hit = hit[hit]
        if len(hit):
            events.append(hit.index[0])
    return events


def _ts8_events(wd, dev, wh):
    ready = _oversold_setup(wd, dev)
    low28 = wh.rolling(28, min_periods=28).min()
    rebounded = low28.le(-100 + 1e-8) & wh.gt(-100 + 1e-8)
    # During the trading session only the previous session's Wd is known.
    # After close today's setup may be evaluated with today's final Wh.
    events = []
    prev_active = False
    by_day = {date: values for date, values in rebounded.groupby(rebounded.index.normalize())}
    for i, day in enumerate(wd.index):
        h = by_day.get(day, rebounded.iloc[:0])
        earlier_ready = bool(ready.iloc[i-1]) if i else False
        current = (h & earlier_ready).copy()
        if len(h) and ready.iloc[i] and bool(h.iloc[-1]):
            current.iloc[-1] = True
        for stamp, active in current.items():
            if active and not prev_active:
                events.append(stamp)
            prev_active = bool(active)
    return events


def calculate_new_trigger_signals(daily, hourly=None, ref_date=None, now=None):
    """Return shared TS3/7/8/9 flags and trade dates for the homepage list."""
    result = {}
    definitions = {
        3: "_TS3_williams_bottom", 7: "_TS7_avgdev_recovery",
        8: "_TS8_williams_rebound", 9: "_TS9_williams_low",
    }
    for num, key in definitions.items():
        result[key] = False
        result[f"_TS{num}_date"] = None
    day, wd, wh = prepare_williams(daily, hourly, ref_date, now)
    result["_williams_hourly_ready"] = bool(len(wh) >= 28 and wh.iloc[-28:].notna().all())
    if day.empty:
        return result

    # TS7 uses the exact existing AvgDev calculation; missing history cannot trigger.
    closed = day.index + pd.Timedelta(hours=16) <= _hk_now(now)
    ts7 = avgdev_crossovers(calculate_avg_dev(day["Close"].where(closed)))
    d17 = calculate_d17_series(day["Close"])
    peak57 = day["High"].rolling(57, min_periods=57).max().replace(0, np.nan)
    dev = (day["Close"] - peak57) / peak57
    events = {
        3: _ts3_events(wd, d17, wh),
        7: list(ts7.index[ts7]),
        8: _ts8_events(wd, dev, wh),
        9: list(wh.index[_recent_minima(wh)]),
    }
    for num, stamps in events.items():
        if not stamps:
            continue
        stamp = pd.Timestamp(stamps[-1])
        date = stamp.normalize()
        pos = day.index.get_indexer([date])[0]
        if pos < 0:
            continue
        # TS9 is a live condition (not a past low): only the latest elapsed
        # Wh qualifies. The other signals are discrete events, visible for
        # the same five-trading-day lifespan as existing trigger signals.
        active = (len(wh) > 0 and stamp == wh.index[-1]) if num == 9 else (
            len(day) - 1 - pos < SIGNAL_HOLD_DAYS
        )
        result[definitions[num]] = bool(active)
        result[f"_TS{num}_date"] = date.strftime("%Y-%m-%d")
    return result


def render_williams_data_list(st, daily, hourly, ref_date=None, source="", now=None):
    data = build_williams_data_list(daily, hourly, ref_date, now)
    st.markdown("##### Williams index data list（%R = 35；最近 57 個交易日）")
    st.caption("Wd：日線收市值；AVGwd：最近 N 日平均；AVGwh：截至該日最後一個已完成時段的最近 N 個小時值平均。Wh 採香港時間。")
    if data.empty:
        st.info("暫無日線數據可計算 Williams 指數。")
        return
    valid = data[[f"Wh {t}" for t in HOURLY_TIMES]].notna().any(axis=1).sum()
    if valid < len(data):
        st.caption(f"小時數據有效交易日：{valid}/{len(data)}。資料不足、未完成時段及無成交的值以 — 顯示；不以日線補值。")
    if source:
        st.caption(f"小時數據來源：{source}")
    head = ('<tr><th rowspan="2">Date</th><th rowspan="2">Wd</th>'
            '<th colspan="5">AVGwd</th><th colspan="5">AVGwh</th><th colspan="5">Wh</th></tr><tr>'
            + "".join(f"<th>{n}</th>" for n in (*DAILY_WINDOWS, *HOURLY_WINDOWS, *HOURLY_TIMES)) + "</tr>")
    body = []
    for row in data.itertuples(index=False, name=None):
        cells = [f"<td>{escape(str(row[0]))}</td>"]
        cells += [f"<td>{value:.2f}</td>" if pd.notna(value) else "<td>—</td>" for value in row[1:]]
        body.append("<tr>" + "".join(cells) + "</tr>")
    st.markdown(
        "<style>.wr-list-wrap{overflow-x:auto;width:100%;-webkit-overflow-scrolling:touch}"
        ".wr-list{border-collapse:collapse;min-width:1060px;font-size:.86rem}"
        ".wr-list th,.wr-list td{border:1px solid #6b7280;padding:5px;text-align:right;white-space:nowrap}"
        ".wr-list th{background:#92d050;color:#17220a;text-align:center}"
        ".wr-list td:first-child{text-align:left}</style>"
        '<div class="wr-list-wrap"><table class="wr-list"><thead>' + head +
        "</thead><tbody>" + "".join(body) + "</tbody></table></div>",
        unsafe_allow_html=True,
    )

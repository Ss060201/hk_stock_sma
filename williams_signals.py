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
# HKEX securities-market annual holiday schedules (2025–27); December
# eves are half sessions whenever they are actual trading dates.
LUNAR_EVE_HALF_DAYS = frozenset({"2024-02-09", "2025-01-28", "2026-02-16", "2027-02-05"})


def is_hk_half_day(day):
    day = pd.Timestamp(day)
    return (day.month == 12 and day.day in (24, 31)) or day.strftime("%Y-%m-%d") in LUNAR_EVE_HALF_DAYS


def session_close(day):
    """Continuous session plus closing auction; avoids masking a half-day until 16:00."""
    day = pd.Timestamp(day).normalize()
    return day + pd.Timedelta(hours=12 if is_hk_half_day(day) else 16, minutes=10)


def hourly_grid(days, cutoff):
    """Only scheduled full trading-hour candles, never fictional half-day afternoons."""
    return pd.DatetimeIndex([
        date + pd.Timedelta(hours=int(t[:2]), minutes=int(t[3:]))
        for date in pd.DatetimeIndex(days).normalize().unique()
        for t in (HOURLY_TIMES[:2] if is_hk_half_day(date) else HOURLY_TIMES)
        if date + pd.Timedelta(hours=int(t[:2]), minutes=int(t[3:])) <= cutoff
    ]).sort_values()


def five_minute_grid(day, cutoff):
    day = pd.Timestamp(day).normalize()
    morning = pd.date_range(day + pd.Timedelta(hours=9, minutes=35), day + pd.Timedelta(hours=12), freq="5min")
    afternoon = pd.date_range(day + pd.Timedelta(hours=13, minutes=5), day + pd.Timedelta(hours=16), freq="5min")
    grid = morning if is_hk_half_day(day) else morning.append(afternoon)
    return grid[grid <= cutoff]


def live_wd_series(five_minute, day, now=None):
    """35 completed 5-minute bars, reset every session, with lunch excluded."""
    cutoff = _hk_now(now)
    grid = five_minute_grid(day, cutoff)
    return calculate_williams_r(_clean(five_minute).reindex(grid))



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
        return pd.DataFrame(columns=["High", "Low", "Close"], index=pd.DatetimeIndex([]), dtype=float)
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
    closed = pd.DatetimeIndex([session_close(d) for d in day.index]) <= cutoff
    wd = calculate_williams_r(day).where(closed)

    hour = _clean(hourly)
    hour = hour.loc[hour.index <= cutoff]
    # Build exactly the five user-specified trading-hour slots per trading day.
    # This prevents a missing bar from quietly shortening a 28/35-bar window.
    grid = hourly_grid(day.index, cutoff)
    # No provider history: an empty series is sufficient and avoids thousands
    # of artificial NaN slots. Otherwise keep missing slots from first date onward.
    grid = grid[grid >= hour.index[0].normalize()] if len(hour) else grid[:0]
    hourly_aligned = hour.reindex(grid)
    wh = calculate_williams_r(hourly_aligned)
    return day, wd, wh


def build_williams_data_list(daily, hourly=None, ref_date=None, now=None, five_minute=None) -> pd.DataFrame:
    now = _hk_now(now)
    ref = _hk_now(ref_date).normalize() if ref_date is not None else now.normalize()
    day, wd, wh = prepare_williams(daily, hourly, ref, now)
    data = pd.DataFrame(index=day.index)
    data["Price"] = day["Close"].where(day["Close"].gt(0))
    data["Wd"] = wd

    # A cached daily frame can lack today's row even though intraday data
    # already exists. Add only a date evidenced by actual today's candles.
    today = now.normalize()
    live = ref == today
    if live:
        intraday = _clean(five_minute)
        intraday = intraday.loc[(intraday.index.normalize() == today) & (intraday.index <= now)]
        valid_price = intraday["Close"].where(np.isfinite(intraday["Close"]) & intraday["Close"].gt(0)).dropna()
        # Prefer the last completed 5m price. Historical rows always keep
        # their actual daily closing prices. Never use yesterday as today.
        hour_today = _clean(hourly)
        hour_today = hour_today.loc[(hour_today.index.normalize() == today) & (hour_today.index <= now)]
        if (len(valid_price) or len(hour_today)) and today not in data.index:
            data.loc[today, ["Price", "Wd"]] = np.nan
            data = data.sort_index()
            wd = wd.reindex(data.index)
            # Re-align hourly values to the newly evidenced trading date.
            augmented = day.reindex(data.index)
            _, _, wh = prepare_williams(augmented, hourly, ref, now)
        if len(valid_price):
            quote_time = getattr(five_minute, "attrs", {}).get("quote_time")
            quote_price = getattr(five_minute, "attrs", {}).get("quote_price")
            if quote_time is not None and pd.notna(quote_time) and _hk_now(quote_time).normalize() == today and _hk_now(quote_time) <= now and quote_price is not None and np.isfinite(quote_price) and quote_price > 0:
                data.loc[today, "Price"] = quote_price
            elif now < session_close(today) or pd.isna(data.loc[today, "Price"]):
                data.loc[today, "Price"] = valid_price.iloc[-1]
        elif len(hour_today) and today in data.index and pd.isna(data.loc[today, "Price"]):
            data.loc[today, "Price"] = hour_today["Close"].iloc[-1]
        if today in data.index and (now < session_close(today) or pd.isna(wd.loc[today])):
            live_wd = live_wd_series(five_minute, today, now)
            # Before close (or while the closing daily bar has not reached
            # the cache) display the explicitly requested 5m Wd.
            data.loc[today, "Wd"] = live_wd.iloc[-1] if len(live_wd) else np.nan

    for n in DAILY_WINDOWS:
        # Preserve the original closing daily rolling average for dates with
        # a completed daily Wd; during today's session use the previous N
        # completed daily Wd values (never mix the live 5m Wd with daily Wd).
        avg = wd.rolling(n, min_periods=n).mean()
        if live and today in data.index and (now < session_close(today) or pd.isna(wd.loc[today])):
            avg.loc[today] = wd.shift(1).rolling(n, min_periods=n).mean().loc[today]
        data[f"AVGwd {n}"] = avg
    for n in HOURLY_WINDOWS:
        roll = wh.rolling(n, min_periods=n).mean()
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
        end = session_close(starts[i + 1]) if i + 1 < len(starts) else pd.Timestamp.max
        eligible = minima.loc[(minima.index > session_close(day)) & (minima.index <= end)]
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
    closed = pd.DatetimeIndex([session_close(d) for d in day.index]) <= _hk_now(now)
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


def render_williams_data_list(st, daily, hourly, ref_date=None, source="", now=None, five_minute=None,
                              five_source="", mobile=False):
    data = build_williams_data_list(daily, hourly, ref_date, now, five_minute)
    st.markdown("##### Williams index data list（%R = 35；最近 57 個交易日）")
    st.caption("Price：今日最新可用價格／歷史收盤價；Wd：盤中或日線尚未更新時用最近35根5分鐘K線，歷史35日收市值；AVGwd：最近 N 個已收市交易日的日線 Wd 平均；AVGwh：最近 N 個已完成小時值平均。香港時間。")
    if data.empty:
        st.info("暫無日線數據可計算 Williams 指數。")
        return
    valid = data[[f"Wh {t}" for t in HOURLY_TIMES]].notna().any(axis=1).sum()
    if valid < len(data):
        st.caption(f"小時數據有效交易日：{valid}/{len(data)}。資料不足、未完成時段以 — 顯示；半日市下午不計入公式。")
    if source:
        st.caption(f"小時數據來源：{source}")
    now = _hk_now(now)
    if ref_date is None or _hk_now(ref_date).normalize() == now.normalize():
        recent = _clean(five_minute)
        recent = recent.loc[(recent.index.normalize() == now.normalize()) & (recent.index <= now)]
        if len(recent):
            quote_time = getattr(five_minute, "attrs", {}).get("quote_time")
            quote_label = f"；現價時間 {_hk_now(quote_time):%H:%M}" if quote_time is not None and pd.notna(quote_time) and _hk_now(quote_time).normalize() == now.normalize() else ""
            st.caption(f"5分鐘行情：{five_source}；最近完成時段 {recent.index[-1]:%H:%M}{quote_label} HKT。盤中每5分鐘刷新，行情可能延遲。")
        elif now < session_close(now):
            st.caption("今日5分鐘行情暫無資料；第一個 Wd 需完成35根5分鐘K線（全日市13:25）。")
    head = ('<tr><th rowspan="2">Date</th><th rowspan="2">Price</th><th rowspan="2">Wd</th>'
            '<th colspan="5">AVGwd</th><th colspan="5">AVGwh</th><th colspan="5">Wh</th></tr><tr>'
            + "".join(f"<th>{n}</th>" for n in (*DAILY_WINDOWS, *HOURLY_WINDOWS, *HOURLY_TIMES)) + "</tr>")
    body = []
    for row in data.itertuples(index=False, name=None):
        date_label = str(row[0])[2:].replace("-", "/") if mobile else str(row[0])
        cells = [f'<td title="{escape(str(row[0]))}">{escape(date_label)}</td>']
        price = f"{row[1]:.3f}".rstrip("0").rstrip(".") if pd.notna(row[1]) else "—"
        cells.append(f"<td>{price}</td>")
        cells += [f"<td>{value:.2f}</td>" if pd.notna(value) else "<td>—</td>" for value in row[2:]]
        body.append("<tr>" + "".join(cells) + "</tr>")
    compact = " wr-compact" if mobile else ""
    st.markdown(
        "<style>.wr-list-wrap{overflow-x:auto;width:100%;-webkit-overflow-scrolling:touch}"
        ".wr-list{border-collapse:collapse;width:max-content;font-size:.86rem;font-variant-numeric:tabular-nums}"
        ".wr-list th,.wr-list td{border:1px solid #6b7280;padding:4px 5px;text-align:right;white-space:nowrap;line-height:1.25}"
        ".wr-list th{background:#92d050;color:#17220a;text-align:center}"
        ".wr-list td:first-child{text-align:left}"
        ".wr-list-wrap.wr-compact .wr-list{font-size:.68rem}"
        ".wr-list-wrap.wr-compact .wr-list th,.wr-list-wrap.wr-compact .wr-list td{padding:3px 3px}"
        "@media(max-width:600px){.wr-list{font-size:.68rem}.wr-list th,.wr-list td{padding:3px 3px}}"
        '</style><div class="wr-list-wrap' + compact + '"><table class="wr-list"><thead>' + head +
        "</thead><tbody>" + "".join(body) + "</tbody></table></div>",
        unsafe_allow_html=True,
    )


def render_live_williams_data_list(st, daily, symbol, ref_date=None, mobile=False):
    """Refresh the detail table independently without rerunning the whole app."""
    from williams_data import get_williams_hourly, get_williams_five_minute

    def draw():
        now = _hk_now()
        hourly, source = get_williams_hourly(symbol, ref_date)
        is_today = ref_date is None or _hk_now(ref_date).normalize() == now.normalize()
        five, five_source = get_williams_five_minute(symbol, ref_date) if is_today else (None, "")
        render_williams_data_list(st, daily, hourly, ref_date, source, now,
                                  five, five_source, mobile)

    now = _hk_now()
    today = ref_date is None or _hk_now(ref_date).normalize() == now.normalize()
    # Older Streamlit versions still support the manual refresh button.
    # Avoid unattended polling historical pages or after the market closes.
    if today and now.weekday() < 5 and now <= session_close(now) and hasattr(st, "fragment"):
        st.fragment(run_every=300)(draw)()
    else:
        draw()

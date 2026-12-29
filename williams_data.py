"""Intraday market-data adapter for the Williams table.

Kept separate from the daily OHLCV cache: a 30-minute response must never
overwrite the daily candles or daily share-base calculations.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
import time

import pandas as pd

from ticker_utils import to_yahoo_hk_ticker
from williams_signals import HK_TZ, HOURLY_TIMES, _hk_now, hourly_grid, five_minute_grid, is_hk_half_day

OHLC = ["Open", "High", "Low", "Close"]
# Each consecutive pair of half-hour candles makes an hour of *trading* time.
# Lunch is excluded: 11:30–12:00 plus 13:00–13:30 form the third slot.
SLOT_PARTS = (
    ("10:00", "10:30"), ("11:00", "11:30"),
    ("12:00", "13:30"), ("14:00", "14:30"), ("15:00", "15:30"),
)
CACHE_SECONDS = 5 * 60


def _empty():
    return pd.DataFrame(columns=OHLC, index=pd.DatetimeIndex([]))


def aggregate_hk_hourly(half_hour: pd.DataFrame, now=None) -> pd.DataFrame:
    """Aggregate 30m bars labelled by end time into the requested five Wh slots.

    An incomplete pair is not treated as an hour.  The 15:30–16:00 residual
    half hour is not one of the requested table columns and is not counted.
    """
    if half_hour is None or half_hour.empty:
        return _empty()
    frame = half_hour.copy()
    idx = pd.DatetimeIndex(pd.to_datetime(frame.index, errors="coerce"))
    if idx.tz is not None:
        idx = idx.tz_convert(HK_TZ).tz_localize(None)
    frame.index = idx
    frame = frame.loc[frame.index.notna()].sort_index()
    frame = frame.loc[~frame.index.duplicated(keep="last"), OHLC]
    frame = frame.apply(pd.to_numeric, errors="coerce")
    cutoff = _hk_now(now)
    frame = frame.loc[frame.index <= cutoff]
    rows = []
    for day, candles in frame.groupby(frame.index.normalize()):
        times = candles.index.strftime("%H:%M")
        candles = candles.copy()
        candles.index = times
        for parts, end in list(zip(SLOT_PARTS, HOURLY_TIMES))[:2 if is_hk_half_day(day) else 5]:
            pair = candles.reindex(parts)
            if pair.isna().any().any():
                continue
            if (pair <= 0).any().any() or (pair["High"] < pair[["Open", "Close"]].max(axis=1)).any() or (pair["Low"] > pair[["Open", "Close"]].min(axis=1)).any():
                continue
            stamp = day + pd.Timedelta(hours=int(end[:2]), minutes=int(end[3:]))
            if stamp <= cutoff:
                rows.append((stamp, pair["Open"].iloc[0], pair["High"].max(),
                             pair["Low"].min(), pair["Close"].iloc[-1]))
    if not rows:
        return _empty()
    return pd.DataFrame(rows, columns=["Date", *OHLC]).set_index("Date")


def _eastmoney_interval(ticker: str, ref_date: str, minutes: int) -> pd.DataFrame:
    import requests

    # Eastmoney HK board code uses the five-digit exchange symbol.
    code = str(int(ticker.split(".")[0])).zfill(5)
    response = requests.get(
        "https://push2his.eastmoney.com/api/qt/stock/kline/get",
        params={"secid": "116." + code, "fields1": "f1,f2,f3,f4,f5,f6",
                "fields2": "f51,f52,f53,f54,f55,f56", "klt": minutes, "fqt": 0,
                "end": pd.Timestamp(ref_date).strftime("%Y%m%d"), "lmt": 1500 if minutes == 30 else 1000},
        headers={"User-Agent": "Mozilla/5.0", "Referer": "https://quote.eastmoney.com/"},
        timeout=(3, 5),
    )
    response.raise_for_status()
    rows = []
    for entry in ((response.json().get("data") or {}).get("klines") or []):
        fields = entry.split(",")
        if len(fields) >= 5:
            rows.append((fields[0], fields[1], fields[3], fields[4], fields[2]))
    if not rows:
        return _empty()
    return pd.DataFrame(rows, columns=["Date", *OHLC]).set_index("Date")


def _yahoo_interval(ticker: str, ref_date: str, minutes: int, host="query1") -> pd.DataFrame:
    import requests

    # Yahoo's 30m chart data is limited to about 60 calendar days, so this
    # fallback may not fill the whole 57-trading-day display.
    response = requests.get(
        f"https://{host}.finance.yahoo.com/v8/finance/chart/{ticker}",
        params={"range": "60d" if minutes == 30 else "1mo", "interval": f"{minutes}m", "includePrePost": "false"},
        headers={"User-Agent": "Mozilla/5.0"}, timeout=(3, 5),
    )
    response.raise_for_status()
    payload = (response.json().get("chart", {}).get("result") or [])[0]
    quote = payload["indicators"]["quote"][0]
    index = (pd.to_datetime(payload["timestamp"], unit="s", utc=True)
             .tz_convert(HK_TZ).tz_localize(None) + pd.Timedelta(minutes=minutes))
    frame = pd.DataFrame({col: quote[col.lower()] for col in OHLC}, index=index)
    meta = payload.get("meta", {})
    if meta.get("regularMarketTime") and meta.get("regularMarketPrice") is not None:
        frame.attrs["quote_time"] = pd.Timestamp(meta["regularMarketTime"], unit="s", tz="UTC").tz_convert(HK_TZ).tz_localize(None)
        frame.attrs["quote_price"] = float(meta["regularMarketPrice"])
    return frame


def _eastmoney_half_hour(ticker, ref_date):
    return _eastmoney_interval(ticker, ref_date, 30)


def _yahoo_half_hour(ticker, ref_date):
    return _yahoo_interval(ticker, ref_date, 30)


def _clean_5m(frame, cutoff):
    if frame is None or frame.empty:
        return _empty()
    frame = frame.copy()
    idx = pd.DatetimeIndex(pd.to_datetime(frame.index, errors="coerce"))
    if idx.tz is not None:
        idx = idx.tz_convert(HK_TZ).tz_localize(None)
    frame.index = idx
    frame = frame.loc[frame.index.notna()].sort_index()
    frame = frame.loc[~frame.index.duplicated(keep="last"), OHLC].apply(pd.to_numeric, errors="coerce")
    grid = pd.DatetimeIndex([stamp for day in frame.index.normalize().unique()
                             for stamp in five_minute_grid(day, cutoff)])
    frame = frame.reindex(grid).dropna(subset=OHLC)
    valid = (frame > 0).all(axis=1) & (frame.High >= frame[["Open", "Close"]].max(axis=1)) & (frame.Low <= frame[["Open", "Close"]].min(axis=1))
    return frame.loc[valid]


def aggregate_five_minute_to_hourly(frame, now=None):
    """Backfill true hourly candles from six completed 5m candles per half hour."""
    cutoff = _hk_now(now)
    frame = _clean_5m(frame, cutoff)
    rows = []
    for day, candles in frame.groupby(frame.index.normalize()):
        grid = five_minute_grid(day, cutoff)
        for end in grid[grid.minute.isin([0, 30])]:
            # Each half hour includes six distinct 5m bars; no interpolation.
            pair = candles.reindex(pd.date_range(end - pd.Timedelta(minutes=25), end, freq="5min"))
            if len(pair) == 6 and not pair.isna().any().any():
                rows.append((end, pair.Open.iloc[0], pair.High.max(), pair.Low.min(), pair.Close.iloc[-1]))
    half = pd.DataFrame(rows, columns=["Date", *OHLC]).set_index("Date") if rows else _empty()
    return aggregate_hk_hourly(half, cutoff)


def _compatible_fill(primary, secondary):
    """Use actual alternate-provider candles only after checking raw price scale."""
    if primary.empty:
        return secondary.copy(), bool(len(secondary))
    if secondary.empty:
        return primary.copy(), False
    overlap = primary.index.intersection(secondary.index)
    if len(overlap) < 3:
        return primary.copy(), False
    # Compare closing prices with a small tolerance for provider tick rounding.
    a = primary.loc[overlap, "Close"]
    b = secondary.loc[overlap, "Close"]
    if not ((a - b).abs() <= a.abs() * 0.01 + 1e-8).mean() >= 0.95:
        return primary.copy(), False
    added = len(secondary.index.difference(primary.index)) > 0
    return primary.combine_first(secondary).sort_index(), added


def _recent_coverage(frame, cutoff):
    """Don't treat a source four calendar days old as sufficiently fresh."""
    if frame.empty:
        return False
    latest_date = frame.index[-1].normalize()
    today = cutoff.normalize()
    # The reference date may be a weekend/holiday; trying a second provider
    # is preferable to accepting a stale date as up to date.
    days = pd.bdate_range(min(latest_date, today - pd.offsets.BDay(2)), today)
    expected = hourly_grid(days, cutoff)
    if expected.empty:
        return False
    return expected[-1] == frame.index[-1] and expected.isin(frame.index).all()


@lru_cache(maxsize=256)
def _load_five_cached(ticker, ref_date, time_bucket):
    cutoff = min(_hk_now(), pd.Timestamp(ref_date) + pd.Timedelta(days=1) - pd.Timedelta(nanoseconds=1))
    candidates, errors = [], []
    for name, provider in (("Eastmoney · 5m", lambda: _eastmoney_interval(ticker, ref_date, 5)),
                           ("Yahoo Finance · 5m", lambda: _yahoo_interval(ticker, ref_date, 5)),
                           ("Yahoo Finance query2 · 5m", lambda: _yahoo_interval(ticker, ref_date, 5, "query2"))):
        try:
            frame = _clean_5m(provider(), cutoff)
            if frame.empty:
                errors.append(name + " 無數據")
                continue
            candidates.append((frame, name))
            today_grid = five_minute_grid(cutoff.normalize(), cutoff)
            if len(today_grid) and today_grid[-1] == frame.index[-1] and today_grid.isin(frame.index).all():
                break
        except Exception as exc:
            errors.append(name + "：" + type(exc).__name__)
    if not candidates:
        return _empty(), "；".join(errors) or "暫無5分鐘行情"
    candidates.sort(key=lambda x: (x[0].index[-1], len(x[0])), reverse=True)
    frame, name = candidates[0]
    quote_attrs = dict(frame.attrs)
    for other, other_name in candidates[1:]:
        frame, added = _compatible_fill(frame, other)
        if added:
            name += " + " + other_name
        t = other.attrs.get("quote_time")
        if t is not None and (quote_attrs.get("quote_time") is None or t > quote_attrs["quote_time"]):
            quote_attrs = dict(other.attrs)
    frame.attrs.update(quote_attrs)
    return frame, name


@lru_cache(maxsize=256)
def _load_cached(ticker: str, ref_date: str, time_bucket: int):
    cutoff = min(_hk_now(), pd.Timestamp(ref_date) + pd.Timedelta(days=1) - pd.Timedelta(nanoseconds=1))
    candidates, errors = [], []
    for name, provider in (("Eastmoney · 30m", _eastmoney_half_hour),
                           ("Yahoo Finance · 30m", _yahoo_half_hour)):
        try:
            frame = aggregate_hk_hourly(provider(ticker, ref_date), now=cutoff)
            if not frame.empty:
                candidates.append((frame, name))
                if len(frame) >= 57 * 5 + 69 and _recent_coverage(frame, cutoff):
                    break
            else:
                errors.append(name + " 無數據")
        except Exception as exc:
            errors.append(name + "：" + type(exc).__name__)
    if not candidates or not _recent_coverage(max(candidates, key=lambda x: x[0].index[-1])[0], cutoff):
        # Yahoo chart 30m can lag or omit a session. Rebuild only real,
        # completed hour candles from available five-minute history.
        try:
            five, source = _load_five_cached(ticker, ref_date, time_bucket)
            frame = aggregate_five_minute_to_hourly(five, cutoff)
            if not frame.empty:
                candidates.append((frame, source + " → 1h"))
        except Exception:
            pass
    if candidates:
        # Keep the longest historical series; fill recent gaps from other
        # compatible, unadjusted OHLC sources. Latest timestamp includes time.
        candidates.sort(key=lambda x: (len(x[0]), x[0].index[-1]), reverse=True)
        frame, source = candidates[0]
        for other, other_name in candidates[1:]:
            merged, added = _compatible_fill(frame, other)
            if added:
                frame, source = merged, source + " + " + other_name
            elif other.index[-1] > frame.index[-1]:
                # When prices cannot be safely reconciled, use the freshest
                # single series rather than fabricating a splice.
                frame, source = other, other_name
        return frame, source
    return _empty(), "；".join(errors) or "暫無小時數據"


def get_williams_hourly(symbol, ref_date=None):
    ticker = to_yahoo_hk_ticker(symbol)
    if not ticker:
        return _empty(), "無效港股代號"
    date = str(pd.Timestamp(ref_date or _hk_now()).date())
    try:
        frame, source = _load_cached(ticker, date, int(time.time() // CACHE_SECONDS))
        return frame.copy(), source
    except Exception as exc:
        return _empty(), f"小時數據暫不可用：{type(exc).__name__}"


def get_williams_five_minute(symbol, ref_date=None):
    ticker = to_yahoo_hk_ticker(symbol)
    if not ticker:
        return _empty(), "無效港股代號"
    date = str(pd.Timestamp(ref_date or _hk_now()).date())
    try:
        frame, source = _load_five_cached(ticker, date, int(time.time() // CACHE_SECONDS))
        return frame.copy(), source
    except Exception as exc:
        return _empty(), f"5分鐘數據暫不可用：{type(exc).__name__}"


def get_williams_hourly_batch(symbols, ref_date=None):
    """Bounded parallel fetching; callers can still render daily data on failure."""
    symbols = list(dict.fromkeys(symbols))
    if not symbols:
        return {}
    with ThreadPoolExecutor(max_workers=min(4, len(symbols))) as pool:
        results = pool.map(lambda sym: get_williams_hourly(sym, ref_date), symbols)
        return dict(zip(symbols, results))


def clear_williams_cache():
    _load_cached.cache_clear()
    _load_five_cached.cache_clear()

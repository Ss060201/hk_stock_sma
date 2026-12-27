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
from williams_signals import HK_TZ, HOURLY_TIMES, _hk_now

OHLC = ["Open", "High", "Low", "Close"]
# Each consecutive pair of half-hour candles makes an hour of *trading* time.
# Lunch is excluded: 11:30–12:00 plus 13:00–13:30 form the third slot.
SLOT_PARTS = (
    ("10:00", "10:30"), ("11:00", "11:30"),
    ("12:00", "13:30"), ("14:00", "14:30"), ("15:00", "15:30"),
)
CACHE_SECONDS = 15 * 60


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
        for parts, end in zip(SLOT_PARTS, HOURLY_TIMES):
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


def _eastmoney_half_hour(ticker: str, ref_date: str) -> pd.DataFrame:
    import requests

    # Eastmoney HK board code uses the five-digit exchange symbol.
    code = str(int(ticker.split(".")[0])).zfill(5)
    response = requests.get(
        "https://push2his.eastmoney.com/api/qt/stock/kline/get",
        params={"secid": "116." + code, "fields1": "f1,f2,f3,f4,f5,f6",
                "fields2": "f51,f52,f53,f54,f55,f56", "klt": 30, "fqt": 0,
                "end": pd.Timestamp(ref_date).strftime("%Y%m%d"), "lmt": 1500},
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


def _yahoo_half_hour(ticker: str, ref_date: str) -> pd.DataFrame:
    import requests

    # Yahoo's 30m chart data is limited to about 60 calendar days, so this
    # fallback may not fill the whole 57-trading-day display.
    response = requests.get(
        f"https://query1.finance.yahoo.com/v8/finance/chart/{ticker}",
        params={"range": "60d", "interval": "30m", "includePrePost": "false"},
        headers={"User-Agent": "Mozilla/5.0"}, timeout=(3, 5),
    )
    response.raise_for_status()
    payload = (response.json().get("chart", {}).get("result") or [])[0]
    quote = payload["indicators"]["quote"][0]
    index = (pd.to_datetime(payload["timestamp"], unit="s", utc=True)
             .tz_convert(HK_TZ).tz_localize(None) + pd.Timedelta(minutes=30))
    return pd.DataFrame({col: quote[col.lower()] for col in OHLC}, index=index)


@lru_cache(maxsize=256)
def _load_cached(ticker: str, ref_date: str, time_bucket: int):
    cutoff = min(_hk_now(), pd.Timestamp(ref_date) + pd.Timedelta(days=1) - pd.Timedelta(nanoseconds=1))
    candidates = []
    errors = []
    for name, provider in (("Eastmoney · 30m", _eastmoney_half_hour),
                           ("Yahoo Finance · 30m", _yahoo_half_hour)):
        try:
            frame = aggregate_hk_hourly(provider(ticker, ref_date), now=cutoff)
            if not frame.empty:
                candidates.append((frame, name))
                # 57 display days plus the 35 hourly + 35 average warm-up bars.
                if len(frame) >= 57 * 5 + 69 and frame.index[-1].normalize() >= cutoff.normalize() - pd.Timedelta(days=4):
                    break
            else:
                errors.append(name + " 無數據")
        except Exception as exc:
            errors.append(name + "：" + type(exc).__name__)
    if candidates:
        # Keep a single price source; never splice differently adjusted candles.
        frame, source = max(candidates, key=lambda x: (x[0].index[-1].normalize(), len(x[0])))
        return frame, source
    return _empty(), "；".join(errors) or "暫無小時數據"


def get_williams_hourly(symbol, ref_date=None):
    ticker = to_yahoo_hk_ticker(symbol)
    if not ticker:
        return _empty(), "無效港股代號"
    date = str(pd.Timestamp(ref_date or _hk_now()).date())
    try:
        # DataFrame copies prevent callers from mutating the shared cache.
        frame, source = _load_cached(ticker, date, int(time.time() // CACHE_SECONDS))
        return frame.copy(), source
    except Exception as exc:
        return _empty(), f"小時數據暫不可用：{type(exc).__name__}"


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

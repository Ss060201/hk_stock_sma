"""yfinance-backed turnover share-base provider."""

from __future__ import annotations

from typing import Any

from providers.base_share_provider import BaseShareProvider, ShareBaseLookupResult


class YahooShareBaseProvider(BaseShareProvider):
    """Resolve turnover share base from Yahoo Finance.

    AASTOCKS-compatible TOR uses total issued/outstanding shares.  Yahoo's
    ``floatShares`` is deliberately not accepted as a fallback because it can
    inflate TOR materially (02723 is a known regression case).
    """

    def get_share_base(self, ticker_obj: Any) -> ShareBaseLookupResult:
        ticker = self._normalize_ticker(getattr(ticker_obj, "ticker", ticker_obj))
        info = {}
        try:
            info = ticker_obj.info or {}
        except Exception:
            info = {}

        shares_out = self._normalize_share_base(info.get("sharesOutstanding"))
        if shares_out is not None:
            return ShareBaseLookupResult(
                ticker=ticker,
                share_base=shares_out,
                method="shares_outstanding",
                source="yfinance",
                confidence="medium",
            )

        implied = self._normalize_share_base(info.get("impliedSharesOutstanding"))
        if implied is not None:
            return ShareBaseLookupResult(
                ticker=ticker,
                share_base=implied,
                method="implied_shares_outstanding",
                source="yfinance",
                confidence="low",
                warning=(
                    f"No sharesOutstanding available for {ticker}; using "
                    "impliedSharesOutstanding as a lower-confidence total-share proxy."
                ),
            )

        # Yahoo exposes a separate historical shares endpoint which often
        # remains available when ``Ticker.info`` is rate-limited or partial.
        # Use the latest positive observation as a total-issued-share fallback.
        try:
            shares_history = ticker_obj.get_shares_full()
        except Exception:
            shares_history = None
        if shares_history is not None:
            try:
                clean_history = shares_history.dropna()
                clean_history = clean_history[clean_history > 0]
                historical_total = self._normalize_share_base(
                    clean_history.iloc[-1] if len(clean_history) else None
                )
            except Exception:
                historical_total = None
            if historical_total is not None:
                return ShareBaseLookupResult(
                    ticker=ticker,
                    share_base=historical_total,
                    method="shares_full_latest",
                    source="yfinance_shares_timeseries",
                    confidence="medium",
                    warning=(
                        f"Ticker.info had no total shares for {ticker}; using "
                        "the latest positive get_shares_full observation."
                    ),
                )

        return ShareBaseLookupResult(
            ticker=ticker,
            share_base=None,
            method=None,
            warning=(
                f"No total issued-share field (sharesOutstanding or "
                f"impliedSharesOutstanding or get_shares_full) is available from Yahoo for {ticker}; "
                "floatShares was rejected because it is not the TOR denominator."
            ),
            source="yfinance",
            confidence="low",
        )

    @staticmethod
    def _normalize_ticker(ticker: object) -> str:
        raw = str(ticker or "").strip().upper().replace(" ", "")
        if raw.endswith(".HK"):
            raw = raw[:-3]
        if raw.isdigit():
            return f"{int(raw):04d}"
        return raw

    @staticmethod
    def _normalize_share_base(value: object) -> int | None:
        try:
            if value is None:
                return None
            number = float(value)
        except (TypeError, ValueError):
            return None
        if number <= 0:
            return None
        return int(number)

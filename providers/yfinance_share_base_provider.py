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

        return ShareBaseLookupResult(
            ticker=ticker,
            share_base=None,
            method=None,
            warning=(
                f"No total issued-share field (sharesOutstanding or "
                f"impliedSharesOutstanding) is available from Yahoo for {ticker}; "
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

"""Old TOR/Amp calculation artifacts must never survive a formula change."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

import pandas as pd

from cache_layer import (
    CACHE_CALCULATION_VERSION,
    get_cached_ohlcv,
    get_db,
    list_watchlist_symbols,
    upsert_ohlcv,
    upsert_watchlist_symbol,
)


class TorAmpCacheVersionTests(unittest.TestCase):
    def test_canonical_ticker_can_read_legacy_five_digit_cache_key(self) -> None:
        path = str(Path(tempfile.mkdtemp()) / "cache.sqlite")
        frame = pd.DataFrame(
            {"Close": [1.02, 1.05], "Volume": [1000, 1200]},
            index=pd.to_datetime(["2026-11-19", "2026-11-20"]),
        )
        upsert_ohlcv("00020.HK", frame, 1_000_000_000, db_path=path)

        cached, share_base, status = get_cached_ohlcv(
            "0020.HK", db_path=path, bump_stats=False
        )

        self.assertEqual(status, "HIT")
        self.assertIsNotNone(cached)
        self.assertEqual(share_base, 1_000_000_000)

    def test_connections_and_watchlists_are_isolated_by_database_path(self) -> None:
        source_path = str(Path(tempfile.mkdtemp()) / "source.sqlite")
        artifact_path = str(Path(tempfile.mkdtemp()) / "artifact.sqlite")
        upsert_watchlist_symbol(
            "00700.HK", params={"sma1": 20}, source="user", db_path=source_path
        )
        upsert_watchlist_symbol(
            "00005.HK", params={"sma1": 10}, source="artifact", db_path=artifact_path
        )

        source_rows = list_watchlist_symbols(
            db_path=source_path, include_params=True
        )
        artifact_rows = list_watchlist_symbols(
            db_path=artifact_path, include_params=True
        )

        self.assertEqual([row["symbol"] for row in source_rows], ["00700.HK"])
        self.assertEqual([row["symbol"] for row in artifact_rows], ["00005.HK"])

        for row in source_rows:
            upsert_watchlist_symbol(
                row["symbol"], params=row["params"], source=row["source"],
                db_path=artifact_path,
            )
        merged = list_watchlist_symbols(db_path=artifact_path, include_params=True)
        self.assertEqual(
            {row["symbol"] for row in merged}, {"00005.HK", "00700.HK"}
        )

    def test_transient_lookup_failure_keeps_current_version_total_shares(self) -> None:
        path = str(Path(tempfile.mkdtemp()) / "cache.sqlite")
        first = pd.DataFrame(
            {"Close": [10.0, 10.2], "Volume": [1000, 1200]},
            index=pd.to_datetime(["2026-01-02", "2026-01-05"]),
        )
        refreshed = pd.DataFrame(
            {"Close": [10.2, 10.4], "Volume": [1200, 1500]},
            index=pd.to_datetime(["2026-01-05", "2026-01-06"]),
        )
        upsert_ohlcv("00700.HK", first, 9_600_000_000, db_path=path)
        upsert_ohlcv("00700.HK", refreshed, None, db_path=path)

        _, share_base, status = get_cached_ohlcv(
            "00700.HK", db_path=path, bump_stats=False
        )

        self.assertEqual(status, "HIT")
        self.assertEqual(share_base, 9_600_000_000)

    def test_old_calculation_version_is_a_cache_miss(self) -> None:
        path = str(Path(tempfile.mkdtemp()) / "cache.sqlite")
        df = pd.DataFrame(
            {
                "Open": [10.0, 10.2], "High": [10.5, 10.6],
                "Low": [9.8, 10.0], "Close": [10.2, 10.4],
                "Volume": [1000, 1200],
            },
            index=pd.to_datetime(["2026-01-02", "2026-01-05"]),
        )
        upsert_ohlcv("02723.HK", df, 906_791_750, db_path=path)
        _, _, status = get_cached_ohlcv("02723.HK", db_path=path, bump_stats=False)
        self.assertEqual(status, "HIT")
        with get_db(path) as conn:
            stored = conn.execute(
                "SELECT calc_version FROM ohlcv_cache WHERE symbol='02723.HK'"
            ).fetchone()[0]
            self.assertEqual(stored, CACHE_CALCULATION_VERSION)
            conn.execute(
                "UPDATE ohlcv_cache SET calc_version='legacy_float_amp' WHERE symbol='02723.HK'"
            )
        cached_df, share_base, status = get_cached_ohlcv(
            "02723.HK", db_path=path, bump_stats=False
        )
        self.assertEqual(status, "MISS")
        self.assertIsNone(cached_df)
        self.assertIsNone(share_base)


if __name__ == "__main__":
    unittest.main()

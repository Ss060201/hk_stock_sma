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
    upsert_ohlcv,
)


class TorAmpCacheVersionTests(unittest.TestCase):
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

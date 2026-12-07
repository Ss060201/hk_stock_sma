import unittest
from pathlib import Path

import numpy as np
import pandas as pd

from trend_utils import (
    DOWNTREND_FACTORS,
    UPTREND_FACTORS,
    calculate_d17_series,
    is_d17_triggered,
    latest_d17_value,
)


class TrendUpdatesTests(unittest.TestCase):
    def test_figure_one_generates_34_downtrend_factors(self) -> None:
        expected = [
            0.035, 0.044, 0.052, 0.061, 0.070, 0.079, 0.087, 0.096,
            0.105, 0.114, 0.122, 0.131, 0.140, 0.153, 0.166, 0.179,
            0.201, 0.227, 0.253, 0.280, 0.306, 0.332, 0.358, 0.393,
            0.437, 0.481, 0.524, 0.586, 0.612, 0.708, 0.769, 0.830,
            0.891, 0.953,
        ]
        self.assertEqual(DOWNTREND_FACTORS, expected)

    def test_figure_three_generates_34_ascending_uptrend_factors(self) -> None:
        expected = [
            1.050, 1.122, 1.205, 1.300, 1.413, 1.635, 1.708, 1.907,
            2.081, 2.289, 2.543, 2.791, 3.011, 3.269, 3.576, 3.946,
            4.401, 4.975, 5.582, 6.023, 6.539, 7.152, 7.629, 8.173,
            8.802, 9.536, 10.403, 11.443, 12.714, 14.304, 16.347,
            19.071, 22.886, 28.607,
        ]
        self.assertEqual(UPTREND_FACTORS, expected)

    def test_d17_uses_trading_rows_and_requires_more_than_50_percent(self) -> None:
        index = pd.bdate_range("2026-01-01", periods=18)
        close = pd.Series([100.0] + [90.0] * 16 + [50.0], index=index)
        result = calculate_d17_series(close)
        self.assertTrue(np.isnan(result.iloc[16]))
        self.assertAlmostEqual(result.iloc[17], -50.0)
        self.assertAlmostEqual(latest_d17_value(close), -50.0)
        self.assertFalse(is_d17_triggered(result.iloc[17]))
        self.assertTrue(is_d17_triggered(-50.01))
        self.assertFalse(is_d17_triggered(-49.99))

    def test_d17_ignores_zero_when_other_valid_history_exists(self) -> None:
        close = pd.Series([0.0] + [10.0] * 17)
        self.assertAlmostEqual(latest_d17_value(close), 0.0)

    def test_d17_insufficient_history_returns_empty(self) -> None:
        self.assertTrue(np.isnan(latest_d17_value(pd.Series([100.0] * 17))))

    def test_d17_detects_a_peak_anywhere_inside_prior_17_rows(self) -> None:
        close = pd.Series([10.0] * 12 + [100.0] + [80.0] * 5 + [40.0])
        self.assertAlmostEqual(latest_d17_value(close), -60.0)
        self.assertTrue(is_d17_triggered(latest_d17_value(close)))

    def test_desktop_and_mobile_use_shared_34_factor_lists_and_d17(self) -> None:
        root = Path(__file__).resolve().parents[1]
        desktop = (root / "app.py").read_text(encoding="utf-8")
        mobile = (root / "app_mobile.py").read_text(encoding="utf-8")
        for source in (desktop, mobile):
            self.assertIn("enumerate(DOWNTREND_FACTORS)", source)
            self.assertIn("BUY_POINT_34_FACTORS", source)
            self.assertIn("list(UPTREND_FACTORS)", source)
            self.assertIn("recent_rows=34", source)
            self.assertIn('calculate_d17_series', source)
            self.assertIn('subset=["D17"]', source)

        self.assertIn('"D17": d17_value', desktop)
        self.assertIn("home-d17-trigger", desktop)


if __name__ == "__main__":
    unittest.main()

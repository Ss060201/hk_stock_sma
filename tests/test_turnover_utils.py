"""Regression tests for shared turnover helpers."""

from __future__ import annotations

import unittest

import pandas as pd
import numpy as np

from turnover_utils import (
    TURNOVER_STATUS_CALCULATED,
    TURNOVER_STATUS_INVALID_SHARE_BASE,
    TURNOVER_STATUS_MISSING_SHARE_BASE,
    TURNOVER_STATUS_MISSING_VOLUME,
    apply_turnover_rate,
    calculate_turnover_rate,
    classify_turnover_status,
    compute_safe_amplitude,
    build_tor_amp_diagnostics,
)


class TurnoverUtilsTests(unittest.TestCase):
    def test_regression_sample_6681_like_values(self) -> None:
        tor = calculate_turnover_rate(19_989_000, 1_358_280_000)

        self.assertIsNotNone(tor)
        self.assertAlmostEqual(tor, 1.47164, places=4)

    def test_apply_turnover_rate_calculates_value(self) -> None:
        df = pd.DataFrame({"Volume": [19_989_000]})

        result_df, status, reason = apply_turnover_rate(df, 1_358_280_000)

        self.assertEqual(status, TURNOVER_STATUS_CALCULATED)
        self.assertIsNone(reason)
        self.assertAlmostEqual(result_df["Turnover_Rate"].iloc[0], 1.47164, places=4)

    def test_missing_share_base_stays_missing(self) -> None:
        df = pd.DataFrame({"Volume": [1000]})

        result_df, status, reason = apply_turnover_rate(df, None)

        self.assertEqual(status, TURNOVER_STATUS_MISSING_SHARE_BASE)
        self.assertTrue(pd.isna(result_df["Turnover_Rate"].iloc[0]))
        self.assertIn("share base", reason.lower())

    def test_invalid_share_base_stays_missing(self) -> None:
        df = pd.DataFrame({"Volume": [1000]})

        result_df, status, reason = apply_turnover_rate(df, 0)

        self.assertEqual(status, TURNOVER_STATUS_INVALID_SHARE_BASE)
        self.assertTrue(pd.isna(result_df["Turnover_Rate"].iloc[0]))
        self.assertIn("greater than 0", reason)

    def test_missing_volume_status(self) -> None:
        status, reason = classify_turnover_status(None, 1000)

        self.assertEqual(status, TURNOVER_STATUS_MISSING_VOLUME)
        self.assertIn("Volume", reason)

    def test_02723_amplitude_uses_previous_close(self) -> None:
        df = pd.DataFrame(
            {
                "Open": [20.0, 21.04], "High": [21.0, 23.7],
                "Low": [19.5, 20.3], "Close": [20.8, 23.0],
            },
            index=pd.to_datetime(["2026-11-27", "2026-11-30"]),
        )
        amp = compute_safe_amplitude(df)
        self.assertAlmostEqual(amp.iloc[-1], 16.3461538462, places=6)
        self.assertNotAlmostEqual(amp.iloc[-1], (23.7 - 20.3) / 23.0 * 100, places=3)
        self.assertNotAlmostEqual(amp.iloc[-1], (23.7 - 20.3) / 21.04 * 100, places=3)
        self.assertNotAlmostEqual(amp.iloc[-1], (23.7 - 20.3) / 22.004 * 100, places=3)

    def test_02723_turnover_uses_total_issued_shares(self) -> None:
        volume = 6_386_000
        total_issued = 906_791_750
        float_shares = 222_998_227
        self.assertAlmostEqual(calculate_turnover_rate(volume, total_issued), 0.70425, places=4)
        self.assertGreater(calculate_turnover_rate(volume, float_shares), 2.8)

    def test_02723_old_intraday_inputs_reproduce_reported_float_error(self) -> None:
        float_shares = 222_998_227
        old_intraday_volume = float_shares * 0.02642
        self.assertAlmostEqual(calculate_turnover_rate(old_intraday_volume, float_shares), 2.642, places=3)

    def test_amplitude_missing_or_invalid_inputs_stay_missing(self) -> None:
        df = pd.DataFrame(
            {"High": [10.0, np.nan, 8.0], "Low": [9.0, 8.0, 9.0], "Close": [9.5, 9.0, 9.2]},
            index=pd.to_datetime(["2026-01-02", "2026-01-05", "2026-01-06"]),
        )
        amp = compute_safe_amplitude(df)
        self.assertTrue(np.isnan(amp.iloc[0]))
        self.assertTrue(np.isnan(amp.iloc[1]))
        self.assertTrue(np.isnan(amp.iloc[2]))

    def test_amplitude_sorts_by_trade_date_before_previous_close(self) -> None:
        df = pd.DataFrame(
            {"High": [23.7, 21.0], "Low": [20.3, 19.5], "Close": [23.0, 20.8]},
            index=pd.to_datetime(["2026-11-30", "2026-11-27"]),
        )
        amp = compute_safe_amplitude(df)
        self.assertAlmostEqual(amp.loc[pd.Timestamp("2026-11-30")], 16.3461538462, places=6)

    def test_diagnostics_expose_actual_denominator(self) -> None:
        df = pd.DataFrame(
            {"High": [21.0, 23.7], "Low": [19.5, 20.3], "Close": [20.8, 23.0], "Volume": [1_000, 6_386_000]},
            index=pd.to_datetime(["2026-11-27", "2026-11-30"]),
        )
        diag = build_tor_amp_diagnostics(
            df, ticker="02723", share_base=906_791_750,
            share_base_method="shares_outstanding", share_base_source="yfinance",
        )
        last = diag.iloc[-1]
        self.assertEqual(last["share_base_normalized_shares"], 906_791_750)
        self.assertAlmostEqual(last["turnover_rate"], 0.70425, places=4)
        self.assertAlmostEqual(last["amplitude"], 16.3461538462, places=6)


if __name__ == "__main__":
    unittest.main()

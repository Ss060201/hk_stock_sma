import unittest

import numpy as np
import pandas as pd

from avg_overview import calculate_avg_overview_metrics, render_avg_overview_table


def make_frame(periods=12):
    index = pd.bdate_range("2026-01-01", periods=periods)
    close = np.array([20.0] + [10.0 + i for i in range(1, periods)])
    return pd.DataFrame(
        {
            "Open": close - 0.5,
            "High": close,
            "Low": close - 1.0,
            "Close": close - 0.25,
            "Turnover_Rate": np.arange(1.0, periods + 1.0),
            "AMP": np.arange(2.0, 2.0 * periods + 1.0, 2.0),
        },
        index=index,
    )


class AvgOverviewTests(unittest.TestCase):
    def test_dtor_and_damp_denominators_exclude_current_day(self):
        frame = make_frame(4)
        frame["High"] = [30.0, 20.0, 19.0, 18.0]
        frame["Close"] = [29.0, 19.0, 18.0, 17.0]
        frame["Turnover_Rate"] = [10.0, 20.0, 30.0, 100.0]
        frame["AMP"] = [1.0, 2.0, 3.0, 40.0]
        row = calculate_avg_overview_metrics(frame, "0005")
        self.assertAlmostEqual(row["Dtor"], 100.0 / 60.0 * 100.0)
        self.assertAlmostEqual(row["Damp"], 40.0 / 6.0 * 100.0)

    def test_current_value_does_not_change_historical_denominator(self):
        frame = make_frame(4)
        frame["High"] = [30.0, 20.0, 19.0, 18.0]
        frame["Close"] = [29.0, 19.0, 18.0, 17.0]
        first = calculate_avg_overview_metrics(frame, "0005")
        frame.loc[frame.index[-1], "Turnover_Rate"] *= 1000
        frame.loc[frame.index[-1], "AMP"] *= 1000
        second = calculate_avg_overview_metrics(frame, "0005")
        self.assertAlmostEqual(second["Dtor"] / first["Dtor"], 1000.0)
        self.assertAlmostEqual(second["Damp"] / first["Damp"], 1000.0)

    def test_insufficient_history_and_zero_denominator_return_nan(self):
        frame = make_frame(1)
        frame["Turnover_Rate"] = 0.0
        frame["AMP"] = 0.0
        row = calculate_avg_overview_metrics(frame, "0005")
        self.assertTrue(np.isnan(row["Dtor"]))
        self.assertTrue(np.isnan(row["Damp"]))
        self.assertTrue(np.isnan(row["Dpnc/d"]))

    def test_nan_history_uses_only_valid_allowed_observations(self):
        frame = make_frame(4)
        frame["High"] = [30.0, 20.0, 19.0, 18.0]
        frame["Close"] = [29.0, 19.0, 18.0, 17.0]
        frame["Turnover_Rate"] = [10.0, np.nan, 30.0, 100.0]
        frame["AMP"] = [1.0, np.nan, 3.0, 40.0]
        row = calculate_avg_overview_metrics(frame, "0005")
        self.assertAlmostEqual(row["Dtor"], 100.0 / 40.0 * 100.0)
        self.assertAlmostEqual(row["Damp"], 40.0 / 4.0 * 100.0)

    def test_ref_date_excludes_future_and_iid_counts_trading_rows(self):
        frame = make_frame(8)
        frame["High"] = [30.0, 20.0, 19.0, 18.0, 17.0, 16.0, 1000.0, 2000.0]
        frame["Close"] = [29.0, 19.0, 18.0, 17.0, 16.0, 15.0, 999.0, 1999.0]
        row = calculate_avg_overview_metrics(frame, "0005", ref_date=frame.index[5])
        self.assertEqual(row["Price"], 15.0)
        self.assertEqual(row["IID (d)"], 5)

    def test_repeated_peak_uses_most_recent_observation(self):
        frame = make_frame(6)
        frame["High"] = [30.0, 20.0, 30.0, 18.0, 17.0, 16.0]
        frame["Close"] = [29.0, 19.0, 29.0, 17.0, 16.0, 15.0]
        row = calculate_avg_overview_metrics(frame, "0005")
        self.assertEqual(row["IID (d)"], 3)

    def test_short_window_includes_today_long_window_does_not(self):
        frame = make_frame(12)
        row_a = calculate_avg_overview_metrics(frame, "0005")
        frame.loc[frame.index[-1], ["Open", "High", "Low", "Close"]] = 9999.0
        row_b = calculate_avg_overview_metrics(frame, "0005")
        self.assertNotEqual(row_a["Davgs1"], row_b["Davgs1"])
        for name in ["Davgl1", "Davgl2", "Davgl3", "Davgl4", "Davgl5"]:
            self.assertAlmostEqual(row_a[name], row_b[name])

    def test_shared_renderer_supports_desktop_and_mobile_calls(self):
        class FakeStreamlit:
            def __init__(self):
                self.calls = []

            def markdown(self, value):
                self.calls.append(("markdown", value))

            def dataframe(self, value, **kwargs):
                self.calls.append(("dataframe", kwargs))

        row = calculate_avg_overview_metrics(make_frame(12), "0005")
        fake = FakeStreamlit()
        render_avg_overview_table(fake, [row], key="desktop")
        render_avg_overview_table(fake, [row], key="mobile")
        dataframe_calls = [call for call in fake.calls if call[0] == "dataframe"]
        self.assertEqual(len(dataframe_calls), 2)
        self.assertEqual(dataframe_calls[0][1]["key"], "desktop")
        self.assertEqual(dataframe_calls[1][1]["key"], "mobile")


if __name__ == "__main__":
    unittest.main()


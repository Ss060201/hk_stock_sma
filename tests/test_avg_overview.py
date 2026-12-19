import unittest

import numpy as np
import pandas as pd

from avg_overview import (
    AMP_DISPLAY_FORMAT,
    TTOR_DISPLAY_FORMAT,
    TTOR_HISTORY_COLUMNS,
    TUR_DISPLAY_FORMAT,
    add_ttor_history_columns,
    build_avg_overview_frame,
    build_trigger_signal_rows,
    calculate_avg_overview_metrics,
    format_cp_display,
    render_avg_overview_table,
    render_trigger_signal_list,
    sort_and_filter_avg_overview_frame,
)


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
    def test_ttor_and_tamp_use_previous_14_days_and_exclude_current(self):
        frame = make_frame(15)
        frame["High"] = np.linspace(30.0, 16.0, 15)
        frame["Close"] = np.linspace(29.0, 15.0, 15)
        frame["Turnover_Rate"] = list(range(1, 15)) + [100.0]
        frame["AMP"] = list(range(2, 30, 2)) + [40.0]
        row = calculate_avg_overview_metrics(frame, "0005")
        self.assertAlmostEqual(row["Ttor"], 14.0 * 100.0 / sum(range(1, 15)) * 100.0)
        self.assertAlmostEqual(row["Tamp"], 14.0 * 40.0 / sum(range(2, 30, 2)) * 100.0)

    def test_current_value_does_not_change_historical_denominator(self):
        frame = make_frame(15)
        frame["High"] = np.linspace(30.0, 16.0, 15)
        frame["Close"] = np.linspace(29.0, 15.0, 15)
        first = calculate_avg_overview_metrics(frame, "0005")
        frame.loc[frame.index[-1], "Turnover_Rate"] *= 1000
        frame.loc[frame.index[-1], "AMP"] *= 1000
        second = calculate_avg_overview_metrics(frame, "0005")
        self.assertAlmostEqual(second["Ttor"] / first["Ttor"], 1000.0)
        self.assertAlmostEqual(second["Tamp"] / first["Tamp"], 1000.0)

    def test_insufficient_history_and_zero_denominator_return_nan(self):
        frame = make_frame(1)
        frame["Turnover_Rate"] = 0.0
        frame["AMP"] = 0.0
        row = calculate_avg_overview_metrics(frame, "0005")
        self.assertTrue(np.isnan(row["Ttor"]))
        self.assertTrue(np.isnan(row["Tamp"]))
        self.assertTrue(np.isnan(row["Dpnc/d"]))

    def test_nan_inside_required_14_day_history_returns_nan(self):
        frame = make_frame(15)
        frame.loc[frame.index[5], "Turnover_Rate"] = np.nan
        frame.loc[frame.index[7], "AMP"] = np.nan
        row = calculate_avg_overview_metrics(frame, "0005")
        self.assertTrue(np.isnan(row["Ttor"]))
        self.assertTrue(np.isnan(row["Tamp"]))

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

    def test_short_window_includes_today_long_window_uses_prior_five_days(self):
        frame = make_frame(20)
        row_a = calculate_avg_overview_metrics(frame, "0005")
        frame.loc[frame.index[-1], ["Open", "High", "Low", "Close"]] = 9999.0
        row_b = calculate_avg_overview_metrics(frame, "0005")
        self.assertNotEqual(row_a["Davgs1"], row_b["Davgs1"])
        for name in ["Davgl1", "Davgl2", "Davgl3", "Davgl4", "Davgl5"]:
            self.assertAlmostEqual(row_a[name], row_b[name])

        avg = frame[["Open", "High", "Low", "Close"]].mean(axis=1)
        anchor = len(avg) - 1 - 3
        prior_sum = avg.iloc[anchor - 5 : anchor].sum()
        expected = (5 * avg.iloc[anchor] - prior_sum) / prior_sum * 100.0
        self.assertAlmostEqual(row_b["Davgl1"], expected)

    def test_shared_renderer_supports_desktop_and_mobile_calls(self):
        class FakeStreamlit:
            def __init__(self):
                self.calls = []

            def markdown(self, value):
                self.calls.append(("markdown", value))

            def selectbox(self, label, options, key):
                self.calls.append(("selectbox", key))
                return options[0]

            def checkbox(self, label, value, key):
                self.calls.append(("checkbox", key))
                return value

            def info(self, value):
                self.calls.append(("info", value))

            def warning(self, value):
                self.calls.append(("warning", value))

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

    def test_threshold_filters_and_metric_sorting(self):
        frame = build_avg_overview_frame(
            [
                {"Code": "A", "Ttor": 300.0, "Tamp": 60.0, "Dpnc": -2.0, "_Ttor_gt250_3d": True},
                {"Code": "B", "Ttor": 30.0, "Tamp": 20.0, "Dpnc": 5.0, "_Ttor_lt40_3d": True, "_Tamp_lt40_3d": True},
                {"Code": "C", "Ttor": 100.0, "Tamp": 30.0, "Dpnc": 1.0, "_Tamp_lt40_3d": True},
            ]
        )
        self.assertEqual(
            sort_and_filter_avg_overview_frame(frame, "Ttor 連續3天 > 250%")["Code"].tolist(),
            ["A"],
        )
        self.assertEqual(
            sort_and_filter_avg_overview_frame(frame, "Ttor 連續3天 < 40%")["Code"].tolist(),
            ["B"],
        )
        self.assertEqual(
            sort_and_filter_avg_overview_frame(frame, "Tamp 連續3天 < 40%")["Code"].tolist(),
            ["B", "C"],
        )
        self.assertEqual(
            sort_and_filter_avg_overview_frame(frame, "Dpnc (%)", descending=True)["Code"].tolist(),
            ["B", "C", "A"],
        )
        self.assertEqual(
            sort_and_filter_avg_overview_frame(frame, "Ttor", descending=True)["Code"].tolist(),
            ["A", "C", "B"],
        )

    def test_diagnostic_table_adds_seven_consecutive_ttor_columns(self):
        frame = make_frame(23)
        output = add_ttor_history_columns(frame)
        self.assertEqual(TTOR_HISTORY_COLUMNS, ["Ttor", "Ttor-1", "Ttor-2", "Ttor-3", "Ttor-4", "Ttor-5", "Ttor-6"])
        self.assertTrue(all(column in output.columns for column in TTOR_HISTORY_COLUMNS))

        expected = 14.0 * 23.0 / sum(range(9, 23)) * 100.0
        expected_previous = 14.0 * 22.0 / sum(range(8, 22)) * 100.0
        self.assertAlmostEqual(output.iloc[-1]["Ttor"], expected)
        self.assertAlmostEqual(output.iloc[-1]["Ttor-1"], expected_previous)
        self.assertTrue(np.isnan(output.iloc[14]["Ttor-1"]))

    def test_ttor_display_format_uses_two_decimal_places(self):
        self.assertEqual(TTOR_DISPLAY_FORMAT.format(132.7), "132.70")
        self.assertEqual(TTOR_DISPLAY_FORMAT.format(40.84), "40.84")

    def test_diagnostic_number_formats_remove_redundant_zeroes(self):
        self.assertEqual(format_cp_display(1.31), "1.31")
        self.assertEqual(format_cp_display(1.265), "1.265")
        self.assertEqual(TUR_DISPLAY_FORMAT.format(0.701), "0.701")
        self.assertEqual(AMP_DISPLAY_FORMAT.format(3.45), "3.45")

    def test_ttor_history_columns_do_not_use_future_turnover(self):
        frame = make_frame(23)
        before = add_ttor_history_columns(frame)
        frame.loc[frame.index[-1], "Turnover_Rate"] = 999999.0
        after = add_ttor_history_columns(frame)
        for column in TTOR_HISTORY_COLUMNS[1:]:
            self.assertAlmostEqual(before.iloc[-1][column], after.iloc[-1][column])

    def test_three_day_alert_requires_three_consecutive_ratio_hits(self):
        frame = make_frame(17)
        frame["High"] = np.linspace(30.0, 14.0, 17)
        frame["Close"] = np.linspace(29.0, 13.0, 17)
        frame["Turnover_Rate"] = [1.0] * 14 + [3.0, 3.5, 4.0]
        frame["AMP"] = [100.0] * 14 + [30.0, 25.0, 20.0]
        row = calculate_avg_overview_metrics(frame, "0005")
        self.assertTrue(row["_Ttor_gt250_3d"])
        self.assertFalse(row["_Ttor_lt40_3d"])
        self.assertTrue(row["_Tamp_lt40_3d"])

        frame.loc[frame.index[-2], "Turnover_Rate"] = 1.0
        row_broken = calculate_avg_overview_metrics(frame, "0005")
        self.assertFalse(row_broken["_Ttor_gt250_3d"])

    def test_d17_drop_trigger_is_propagated_to_overview_row(self):
        frame = make_frame(18)
        frame["Close"] = [100.0] + [90.0] * 16 + [49.0]
        frame["High"] = frame["Close"]
        row = calculate_avg_overview_metrics(frame, "0005")
        self.assertTrue(row["_D17_drop_50"])

        frame.loc[frame.index[-1], ["Close", "High"]] = 51.0
        row_not_triggered = calculate_avg_overview_metrics(frame, "0005")
        self.assertFalse(row_not_triggered["_D17_drop_50"])

    def test_ts1_detects_fresh_recovery_across_downtrend_factor(self):
        frame = make_frame(30)
        frame["High"] = 100.0
        frame["Close"] = [100.0] + [50.0] * 27 + [43.0, 45.0]
        row = calculate_avg_overview_metrics(frame, "0005")
        self.assertTrue(row["_TS1_downtrend_recovery"])

    def test_ts2_uses_cp_over_pb_and_strict_1205_threshold(self):
        frame = make_frame(20)
        frame["Close"] = 10.0
        frame["High"] = 10.0
        frame.loc[frame.index[-1], "Close"] = 12.06
        frame.loc[frame.index[-1], "High"] = 12.10
        row = calculate_avg_overview_metrics(frame, "0005", pb_value=10.0)
        self.assertTrue(row["_TS2_uptrend_1205"])
        frame.loc[frame.index[-1], "Close"] = 12.05
        row_equal = calculate_avg_overview_metrics(frame, "0005", pb_value=10.0)
        self.assertFalse(row_equal["_TS2_uptrend_1205"])

    def test_active_signal_auto_resets_on_fifth_trading_day_after_trigger(self):
        frame = make_frame(10)
        frame["Close"] = 10.0
        frame["High"] = 10.0
        frame.loc[frame.index[4]:, "Close"] = 13.0
        frame.loc[frame.index[4]:, "High"] = 13.0

        before_reset = calculate_avg_overview_metrics(
            frame,
            "0005",
            ref_date=frame.index[8],
            pb_value=10.0,
        )
        on_reset_day = calculate_avg_overview_metrics(
            frame,
            "0005",
            ref_date=frame.index[9],
            pb_value=10.0,
        )

        self.assertTrue(before_reset["_TS2_uptrend_1205"])
        self.assertFalse(on_reset_day["_TS2_uptrend_1205"])
        self.assertEqual(on_reset_day["_TS2_date"], frame.index[4].strftime("%Y-%m-%d"))

    def test_trigger_signal_rows_map_ts1_to_ts9(self):
        rows = [
            {"Code": "0005.HK", "_TS1_downtrend_recovery": True, "_Ttor_lt40_3d": True},
            {"Code": "0700.HK", "_TS2_uptrend_1205": True, "_D17_drop_50": True},
        ]
        signals = build_trigger_signal_rows(rows)
        self.assertEqual([row["S code"] for row in signals], [f"TS{i}" for i in range(1, 10)])
        self.assertEqual(signals[0]["Code"], ["0005.HK"])
        self.assertEqual(signals[1]["Code"], ["0700.HK"])
        self.assertEqual(signals[2]["Code"], ["0700.HK"])
        self.assertEqual(signals[6]["Code"], [])
        self.assertEqual(signals[6]["Date STd"], [])

    def test_trigger_signal_renderer_uses_in_session_stock_navigation(self):
        class FakeColumn:
            def __init__(self, owner):
                self.owner = owner

            def markdown(self, value, **kwargs):
                self.owner.html += value

            def button(self, label, key, **kwargs):
                self.owner.button_keys.append(key)
                return key == self.owner.clicked_key

        class FakeStreamlit:
            def __init__(self, clicked_key=None):
                self.html = ""
                self.session_state = {}
                self.clicked_key = clicked_key
                self.button_keys = []
                self.rerun_called = False

            def markdown(self, value, **kwargs):
                self.html += value

            def columns(self, widths, **kwargs):
                return [FakeColumn(self) for _ in widths]

            def rerun(self):
                self.rerun_called = True

        fake = FakeStreamlit(clicked_key="trigger_nav_TS3_0005_HK")
        render_trigger_signal_list(
            fake,
            [{"Code": "0005.HK", "_D17_drop_50": True, "_TS3_date": "2026-12-09"}],
        )
        self.assertIn("Trigger signal list", fake.html)
        self.assertIn("trigger_nav_TS3_0005_HK", fake.button_keys)
        self.assertIn("trigger_reset_TS3_0005_HK", fake.button_keys)
        self.assertIn("2026-12-09", fake.html)
        self.assertEqual(fake.session_state["current_view"], "0005")
        self.assertEqual(fake.session_state["current_page"], "stock")
        self.assertEqual(fake.session_state["pending_scroll_target"], "stock-data")
        self.assertTrue(fake.rerun_called)

    def test_reset_suppresses_active_signal_until_condition_clears(self):
        active = [{"Code": "0005.HK", "_D17_drop_50": True, "_TS3_date": "2026-12-09"}]
        suppressed = {"TS3|0005.HK": True}
        self.assertEqual(build_trigger_signal_rows(active, suppressed)[2]["Code"], [])
        cleared = [{"Code": "0005.HK", "_D17_drop_50": False}]

        class FakeStreamlit:
            def __init__(self):
                self.session_state = {"trigger_signal_suppressed": dict(suppressed)}

            def markdown(self, value, **kwargs):
                pass

            def columns(self, widths, **kwargs):
                class FakeColumn:
                    def markdown(self, value, **kwargs):
                        pass

                    def button(self, label, key, **kwargs):
                        return False

                return [FakeColumn() for _ in widths]

        fake = FakeStreamlit()
        render_trigger_signal_list(fake, cleared)
        self.assertNotIn("TS3|0005.HK", fake.session_state["trigger_signal_suppressed"])

    def test_signal_trigger_dates_use_trade_dates(self):
        frame = make_frame(18)
        frame["Close"] = [100.0] + [90.0] * 16 + [49.0]
        frame["High"] = frame["Close"]
        row = calculate_avg_overview_metrics(frame, "0005")
        self.assertEqual(row["_TS3_date"], frame.index[-1].strftime("%Y-%m-%d"))


if __name__ == "__main__":
    unittest.main()


import unittest
from unittest.mock import patch

import numpy as np
import pandas as pd

from avg_overview import calculate_avg_overview_metrics, build_trigger_signal_rows
from williams_signals import (
    HOURLY_TIMES, calculate_williams_r, calculate_avg_dev, avgdev_crossovers,
    build_williams_data_list, prepare_williams, calculate_new_trigger_signals,
    _ts3_events, _oversold_setup, _ts8_events, _recent_minima,
    hourly_grid, five_minute_grid, live_wd_series, session_close, render_williams_data_list,
)
from williams_data import (aggregate_hk_hourly, get_williams_hourly, clear_williams_cache,
                           aggregate_five_minute_to_hourly, _compatible_fill, _recent_coverage)


def ohlc(index, close, high=None, low=None):
    n = len(index)
    close = np.broadcast_to(np.asarray(close, dtype=float), (n,)).copy()
    high = close + 1 if high is None else np.broadcast_to(high, (n,)).copy()
    low = close - 1 if low is None else np.broadcast_to(low, (n,)).copy()
    return pd.DataFrame({"Open": close, "High": high, "Low": low, "Close": close}, index=index)


def hours_for(days):
    return pd.DatetimeIndex([pd.Timestamp(str(d.date()) + " " + t) for d in days for t in HOURLY_TIMES])


class WilliamsTests(unittest.TestCase):
    def test_williams_period_and_zero_range(self):
        dates = pd.bdate_range("2025-01-01", periods=36)
        prices = ohlc(dates, 80., 100., 50.)
        values = calculate_williams_r(prices)
        self.assertTrue(values.iloc[:34].isna().all())
        self.assertAlmostEqual(values.iloc[34], -40)
        prices.iloc[-1, prices.columns.get_loc("Close")] = 50
        self.assertEqual(calculate_williams_r(prices).iloc[-1], -100)
        self.assertTrue(calculate_williams_r(ohlc(dates, 50., 50., 50.)).isna().all())

    def test_57_dates_and_windows_with_no_future_leak(self):
        dates = pd.bdate_range("2025-01-01", periods=100)
        daily = ohlc(dates, 80., 100., 50.)
        hours = hours_for(dates)
        hour = ohlc(hours, 70., 100., 50.)
        view = build_williams_data_list(daily, hour, ref_date=dates[-1], now="2026-01-01")
        self.assertEqual(len(view), 57)
        self.assertEqual(len(view.columns), 18)
        self.assertEqual(list(view.columns[:3]), ["Date", "Price", "Wd"])
        self.assertAlmostEqual(view.iloc[-1]["Wd"], -40)
        self.assertAlmostEqual(view.iloc[-1]["AVGwd 35"], -40)
        self.assertAlmostEqual(view.iloc[-1]["AVGwh 35"], -60)
        self.assertAlmostEqual(view.iloc[-1]["Wh 15:30"], -60)
        before = build_williams_data_list(daily, hour, ref_date=dates[-2], now="2026-01-01")
        daily.loc[dates[-1], "Close"] = 50
        hour.loc[hours[-5:], "Close"] = 50
        pd.testing.assert_frame_equal(before, build_williams_data_list(daily, hour, ref_date=dates[-2], now="2026-01-01"))

    def test_incomplete_current_session_and_missing_bar(self):
        dates = pd.bdate_range("2025-01-01", periods=80)
        daily = ohlc(dates, 80., 100., 50.)
        hours = hours_for(dates)
        hour = ohlc(hours, 70., 100., 50.)
        view = build_williams_data_list(daily, hour, ref_date=dates[-1], now=dates[-1]+pd.Timedelta(hours=11))
        self.assertTrue(pd.isna(view.iloc[-1]["Wd"]))
        self.assertAlmostEqual(view.iloc[-1]["Wh 10:30"], -60)
        self.assertTrue(pd.isna(view.iloc[-1]["Wh 11:30"]))
        hour = hour.drop(hours[-3])
        view = build_williams_data_list(daily, hour, ref_date=dates[-1], now="2026-01-01")
        self.assertTrue(pd.isna(view.iloc[-1]["Wh 13:30"]))
        self.assertTrue(pd.isna(view.iloc[-1]["AVGwh 3"]))

    def test_christmas_half_day_does_not_poison_later_hours(self):
        dates = pd.bdate_range("2026-10-01", "2026-12-29").difference(pd.to_datetime(["2026-12-25"]))
        daily = ohlc(dates, 80., 100., 50.)
        # Christmas Eve really ends at noon: only two full hourly slots.
        hours = hourly_grid(dates, pd.Timestamp("2026-12-29 16:30"))
        hour = ohlc(hours, 70., 100., 50.)
        view = build_williams_data_list(daily, hour, now="2026-12-29 16:30", ref_date=dates[-1])
        half = view.loc[view.Date.eq("2026-12-24")].iloc[0]
        self.assertTrue(pd.isna(half["Wh 13:30"]))
        self.assertAlmostEqual(half["Wh 11:30"], -60.)
        self.assertAlmostEqual(half["AVGwh 35"], -60.)
        for date in ("2026-12-28", "2026-12-29"):
            row = view.loc[view.Date.eq(date)].iloc[0]
            self.assertAlmostEqual(row["Wh 15:30"], -60.)
            self.assertAlmostEqual(row["AVGwh 35"], -60.)
        self.assertEqual(session_close("2026-12-24"), pd.Timestamp("2026-12-24 12:10"))

    def test_live_wd_175_trading_minutes_and_previous_daily_average(self):
        dates = pd.bdate_range("2026-08-03", periods=100)
        today = dates[-1]
        daily = ohlc(dates, np.linspace(60, 90, len(dates)), 100., 50.)
        all_five = five_minute_grid(today, today + pd.Timedelta(hours=16))
        five = ohlc(all_five, 75., 100., 50.)
        five.loc[all_five[35], "Close"] = 80.
        early = today + pd.Timedelta(hours=13, minutes=20)
        first = today + pd.Timedelta(hours=13, minutes=25)
        next_ = today + pd.Timedelta(hours=13, minutes=30)
        self.assertEqual(len(five_minute_grid(today, first)), 35)
        self.assertTrue(live_wd_series(five, today, early).isna().all())
        self.assertAlmostEqual(live_wd_series(five, today, first).iloc[-1], -50.)
        self.assertAlmostEqual(live_wd_series(five, today, next_).iloc[-1], -40.)
        # Missing 5m bar cannot count as a completed observation.
        self.assertTrue(pd.isna(live_wd_series(five.drop(all_five[1]), today, first).iloc[-1]))
        prev = calculate_williams_r(daily.iloc[:-1])
        before = build_williams_data_list(daily, now=early, five_minute=five)
        after = build_williams_data_list(daily, now=next_, five_minute=five)
        self.assertTrue(pd.isna(before.iloc[-1]["Wd"]))
        self.assertAlmostEqual(before.iloc[-1]["AVGwd 5"], prev.tail(5).mean())
        self.assertAlmostEqual(after.iloc[-1]["AVGwd 35"], prev.tail(35).mean())
        self.assertAlmostEqual(after.iloc[-1]["Wd"], -40.)
        self.assertAlmostEqual(after.iloc[-1]["Price"], 80.)
        closed = build_williams_data_list(daily, now=today + pd.Timedelta(hours=17), five_minute=five)
        expected = calculate_williams_r(daily)
        self.assertAlmostEqual(closed.iloc[-1]["Wd"], expected.iloc[-1])
        self.assertAlmostEqual(closed.iloc[-1]["AVGwd 5"], expected.tail(5).mean())
        # Current row can be missing from the daily cache; don't lose today's quote.
        missing = build_williams_data_list(daily.iloc[:-1], now=next_, five_minute=five)
        self.assertEqual(missing.iloc[-1]["Date"], today.strftime("%Y-%m-%d"))
        self.assertAlmostEqual(missing.iloc[-1]["Price"], 80.)
        self.assertAlmostEqual(missing.iloc[-1]["AVGwd 5"], prev.tail(5).mean())
        self.assertEqual(len(five_minute_grid("2026-12-24", pd.Timestamp("2026-12-24 16:00"))), 30)

    def test_mobile_table_price_between_date_and_wd(self):
        class Fake:
            def __init__(self): self.html = []
            def markdown(self, text, **kwargs): self.html.append(text)
            def caption(self, text): pass
            def info(self, text): pass
        fake = Fake()
        dates = pd.bdate_range("2025-01-01", periods=90)
        render_williams_data_list(fake, ohlc(dates, 80.), None, now="2026-01-01", ref_date=dates[-1], mobile=True)
        self.assertIn('Date</th><th rowspan="2">Price</th><th rowspan="2">Wd', fake.html[-1])
        self.assertIn('wr-compact', fake.html[-1])
        self.assertNotIn('min-width:1060px', fake.html[-1])

    def test_avgdev_uses_all_six_and_exact_threshold(self):
        close = pd.Series(np.arange(20., 60.))
        actual = calculate_avg_dev(close)
        self.assertTrue(actual.iloc[:7].isna().all())
        avg3 = close.rolling(3).mean()
        expected = sum((close.iloc[-1] - avg3.iloc[-1-k]) / avg3.iloc[-1-k] * 100 for k in range(6)) / 6
        self.assertAlmostEqual(actual.iloc[-1], expected)
        for count, expected in ((14, False), (15, True), (16, True)):
            seq = pd.Series([-1.] * count + [1.])
            self.assertEqual(bool(avgdev_crossovers(seq).iloc[-1]), expected)
        for break_value in (0., np.nan, 1.):
            seq = pd.Series([-1.] * 15 + [break_value, -1., 1.])
            self.assertFalse(avgdev_crossovers(seq).iloc[-1])

    def test_ts3_requires_daily_setup_and_28_subsequent_hours(self):
        dates = pd.bdate_range("2025-01-01", periods=9)
        wd = pd.Series([-99.] + [-95.] * 8, index=dates)
        d17 = pd.Series([-51.] + [-10.] * 8, index=dates)
        hour_index = hours_for(dates)
        wh = pd.Series(np.linspace(-10, -95, len(hour_index)), index=hour_index)
        self.assertEqual(_ts3_events(wd, d17, wh.iloc[:32]), [])
        self.assertEqual(_ts3_events(wd, d17, wh.iloc[:33]), [wh.index[32]])
        self.assertEqual(_ts3_events(wd, d17, wh), [wh.index[32]])
        self.assertEqual(_ts3_events(wd.replace(-99., -98.), d17, wh), [])
        self.assertEqual(_ts3_events(wd, d17.replace(-51., -50.), wh), [])
        # Missing windows cannot trigger at the 28th slot.
        wh.iloc[6] = np.nan
        self.assertEqual(_ts3_events(wd, d17, wh.iloc[:33]), [])

    def test_ts8_full_sequence_and_hourly_rebound(self):
        dates = pd.bdate_range("2025-01-01", periods=30)
        wd = pd.Series([-99.] + [-97.] * 9 + [-90.] * 20, index=dates)
        dev = pd.Series(-.307, index=dates)
        ready = _oversold_setup(wd, dev)
        self.assertFalse(ready.iloc[8])
        self.assertTrue(ready.iloc[9])
        self.assertTrue(ready.iloc[27])
        self.assertFalse(ready.iloc[28])
        self.assertFalse(_oversold_setup(wd, dev.replace(-.307, -.306)).any())
        broken = wd.copy()
        broken.iloc[5] = -96
        self.assertFalse(_oversold_setup(broken, dev).any())
        out_of_band = wd.copy()
        out_of_band.iloc[10] = -79
        self.assertFalse(_oversold_setup(out_of_band, dev).iloc[10])
        wh = pd.Series(-90., index=hours_for(dates))
        wh.iloc[44] = -100.
        events = _ts8_events(wd, dev, wh)
        self.assertTrue(events)
        self.assertGreaterEqual(events[0].normalize(), dates[9])
        self.assertEqual(_ts8_events(wd, dev, wh.replace(-100., -99.)), [])

    def test_ts9_latest_is_28_bar_minimum_not_old_minimum(self):
        wh = pd.Series(np.arange(-1., -30., -1.))
        self.assertFalse(_recent_minima(wh.iloc[:27]).iloc[-1])
        self.assertTrue(_recent_minima(wh).iloc[-1])
        wh.iloc[-1] = -5
        self.assertFalse(_recent_minima(wh).iloc[-1])
        wh.iloc[-1] = -28
        self.assertTrue(_recent_minima(wh).iloc[-1])

    def test_full_overview_ts7_and_ts9_and_missing_data(self):
        dates = pd.bdate_range("2025-01-01", periods=90)
        close = np.r_[np.linspace(200, 80, 89), 120]
        daily = ohlc(dates, close)
        h = hours_for(dates)
        hour = ohlc(h, np.linspace(100, 50, len(h)), 120., 40.)
        # Force latest close to rolling low without invalidate high/low data.
        hour.iloc[-1, hour.columns.get_loc("Close")] = 40
        result = calculate_avg_overview_metrics(daily, "0700", hourly_data=hour, now="2026-01-01")
        self.assertTrue(result["_TS7_avgdev_recovery"])
        self.assertEqual(result["_TS7_date"], dates[-1].strftime("%Y-%m-%d"))
        self.assertTrue(result["_TS9_williams_low"])
        rows = build_trigger_signal_rows([result])
        self.assertEqual(rows[6]["Code"], ["0700"])
        self.assertEqual(rows[8]["Code"], ["0700"])
        missing = calculate_new_trigger_signals(daily, None, now="2026-01-01")
        self.assertFalse(missing["_TS3_williams_bottom"])
        self.assertFalse(missing["_TS8_williams_rebound"])
        self.assertFalse(missing["_TS9_williams_low"])


class IntradayAdapterTests(unittest.TestCase):
    def test_aggregation_exact_hourly_slots_and_lunch(self):
        ends = pd.to_datetime(["2025-01-02 " + t for t in (
            "10:00", "10:30", "11:00", "11:30", "12:00", "13:30",
            "14:00", "14:30", "15:00", "15:30", "16:00")])
        data = ohlc(ends, np.arange(10., 21.))
        result = aggregate_hk_hourly(data, now="2025-01-02 16:00")
        self.assertEqual(tuple(result.index.strftime("%H:%M")), HOURLY_TIMES)
        self.assertEqual(result.iloc[2]["Open"], 14)
        self.assertEqual(result.iloc[2]["Close"], 15)
        self.assertEqual(result.iloc[2]["High"], 16)
        self.assertEqual(result.iloc[2]["Low"], 13)
        self.assertEqual(len(aggregate_hk_hourly(data, now="2025-01-02 11:31")), 2)
        self.assertEqual(len(aggregate_hk_hourly(data.drop(ends[4]), now="2025-01-02 16:00")), 4)

    def test_five_minute_hour_backfill_and_price_scale(self):
        day = pd.Timestamp("2026-12-28")
        grid = five_minute_grid(day, day + pd.Timedelta(hours=16))
        five = ohlc(grid, 70., 100., 50.)
        hourly = aggregate_five_minute_to_hourly(five, day + pd.Timedelta(hours=16))
        self.assertEqual(tuple(hourly.index.strftime("%H:%M")), HOURLY_TIMES)
        self.assertEqual(len(aggregate_five_minute_to_hourly(five.drop(grid[0]), day + pd.Timedelta(hours=16))), 4)
        primary = hourly.iloc[:-1]
        filled, added = _compatible_fill(primary, hourly)
        self.assertTrue(added)
        self.assertEqual(len(filled), 5)
        filled, added = _compatible_fill(primary, hourly * 2)
        self.assertFalse(added)
        self.assertEqual(len(filled), 4)
        self.assertFalse(_recent_coverage(primary, day + pd.Timedelta(hours=16)))

    def test_recent_missing_days_are_backfilled_from_real_five_minute_bars(self):
        dates = pd.bdate_range("2026-10-01", "2026-12-29").difference(pd.to_datetime(["2026-12-25"]))
        end = pd.Timestamp("2026-12-29 16:15")
        recent_dates = dates[-9:]
        half_indices = []
        for day in dates[:-2]:
            # Half-hour end times, with half-day afternoons excluded.
            half_indices.extend(five_minute_grid(day, end)[five_minute_grid(day, end).minute.isin([0, 30])])
        half = ohlc(pd.DatetimeIndex(half_indices), 70., 100., 50.)
        five_indices = pd.DatetimeIndex([stamp for day in recent_dates for stamp in five_minute_grid(day, end)])
        five = ohlc(five_indices, 70., 100., 50.)
        clear_williams_cache()
        with patch("williams_data._hk_now", return_value=end), \
                patch("williams_data._eastmoney_half_hour", side_effect=RuntimeError("unavailable")), \
                patch("williams_data._yahoo_half_hour", return_value=half), \
                patch("williams_data._eastmoney_interval", return_value=five):
            hour, source = get_williams_hourly("0700", "2026-12-29")
            self.assertEqual(hour.index[-1], pd.Timestamp("2026-12-29 15:30"))
            self.assertIn("5m", source)
            self.assertIn("30m", source)
            result = build_williams_data_list(ohlc(dates, 80., 100., 50.), hour, now=end)
            self.assertTrue(result.iloc[-2:][["Wh 15:30", "AVGwh 35"]].notna().all().all())
        clear_williams_cache()

    def test_adapter_graceful_failure_and_cache(self):
        clear_williams_cache()
        with patch("williams_data._eastmoney_half_hour", side_effect=RuntimeError("unavailable")) as east, \
                patch("williams_data._yahoo_half_hour", side_effect=RuntimeError("unavailable")) as yahoo:
            frame, reason = get_williams_hourly("0700", "2025-01-02")
            self.assertTrue(frame.empty)
            self.assertIn("Eastmoney", reason)
            get_williams_hourly("00700", "2025-01-02")
            self.assertEqual(east.call_count, 1)
            self.assertEqual(yahoo.call_count, 1)
        clear_williams_cache()


if __name__ == "__main__":
    unittest.main()

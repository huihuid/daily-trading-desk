from datetime import date, timedelta
import json
from threading import Thread
from unittest import TestCase
from unittest.mock import patch
from urllib.request import urlopen

from app import DeskServer
from backtest import INITIAL, NOT_TESTED, SLIPPAGE, Replay, Trade, run, scoring_window, summarize
from desk import Holding
from market_data import Bar, MarketData, SECTOR
from strategies import History, RULES, Signal


def bar(day, opening=100, low=97, close=100):
    return Bar(day, opening, max(opening, close) + 3, low, close, 1_000_000)


class BacktestTest(TestCase):
    def test_snapshot_route_is_available_independently_of_demo_mode(self):
        with DeskServer(("127.0.0.1", 0), True) as server:
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            base = f"http://127.0.0.1:{server.server_port}"
            try:
                with urlopen(base + "/", timeout=3) as response:
                    self.assertIn(b'href="/backtest"', response.read())
                with urlopen(base + "/backtest", timeout=3) as response:
                    self.assertIn(b"Survivorship bias is not corrected", response.read())
                with urlopen(base + "/api/backtest?mode=demo", timeout=3) as response:
                    result = json.load(response)
                self.assertEqual(result["source"], "Nasdaq historical daily OHLCV")
                self.assertEqual((result["core_overlay"]["spy_weight"], result["core_overlay"]["s5_weight"]),
                                 (.80, .20))
                self.assertEqual({row["id"] for row in result["strategies"]}, set(RULES))
            finally:
                server.shutdown()
                server.loader.shutdown()
                thread.join()

    def test_signal_is_filled_next_open_with_repriced_size_and_gap_stop(self):
        first, second, third = "2025-01-02", "2025-01-03", "2025-01-06"
        signal = Signal("S1-SEPA", "test", 100, 97, 112, triggered=True)
        other = Signal("S4-KELL-CYCLE", "test", 100, 97, 112, triggered=True)
        book = Replay()
        history = History([bar(first)] * 253)
        picks = [("NVDA", signal, 100), ("AMD", other, 90)]
        session = {}, {"NVDA": history, "AMD": history}, {}, picks
        market = {"regime": "Confirmed Uptrend", "ceiling": 1, "new_limit": 3, "risk": .005,
                  "base_risk": .01, "multiplier": .5, "gate": None, "month_lock_date": None}
        with patch("backtest.outlook", return_value=market) as outlook:
            book.close(first, 0, session, signal.strategy, warmup=True)
        self.assertEqual(outlook.call_args.args[2], picks)
        self.assertEqual(book.positions, {})
        book.execute(second, 1, {"NVDA": bar(second, 101, 98, 102), "AMD": bar(second, 101, 98, 102)})
        entry = 101 * (1 + SLIPPAGE)
        shares = int(INITIAL * .005 / (entry - signal.stop))
        self.assertEqual(set(book.positions), {"NVDA"})
        self.assertEqual(book.positions["NVDA"].holding.shares, shares)
        self.assertAlmostEqual(book.positions["NVDA"].holding.entry, entry)
        self.assertAlmostEqual(book.cash, INITIAL - shares * entry)
        book.pending = None
        book.execute(third, 2, {"NVDA": bar(third, 92, 91, 99)})
        self.assertEqual(book.positions, {})
        self.assertEqual(len(book.trades), 1)
        pnl, cost = book.trades[0]
        self.assertAlmostEqual(pnl, shares * 92 * (1 - SLIPPAGE) - cost)

    def test_partial_sales_count_as_one_trade_and_stop_applies_on_entry_bar(self):
        day = "2025-01-02"
        history = History([bar(day)] * 253)
        signal = Signal("S1-SEPA", "test", 100, 98, 112, triggered=True)
        market = {"regime": "Confirmed Uptrend", "ceiling": 1, "new_limit": 3, "risk": .005}
        risk = {"drawdown": 0, "risk_used": 0}
        book = Replay()
        book.pending = {"NVDA": history}, [("NVDA", signal, 100)], market, risk, {}
        book.execute(day, 1, {"NVDA": bar(day)})
        self.assertEqual(len(book.trades), 1)
        self.assertLess(book.trades[0][0], 0)
        self.assertEqual(book.positions, {})
        book.execute("2025-01-03", 2, {"NVDA": bar("2025-01-03", low=99)})
        holding = book.positions["NVDA"].holding
        book.sell("NVDA", 3, 1, 120, holding.stop, trimmed=True)
        self.assertTrue(book.positions["NVDA"].holding.trimmed)
        self.assertEqual(len(book.trades), 1)
        book.sell("NVDA", 4, holding.shares - 1, 105, holding.stop)
        self.assertEqual(len(book.trades), 2)
        self.assertGreater(book.trades[-1][0], 0)

    def test_open_rechecks_the_shared_strategy_reward_to_risk_floor(self):
        day = "2025-01-02"
        history = History([bar(day)] * 253)
        signal = Signal("S8-WEEKLY-BASE", "test", 100, 98, 112, triggered=True)
        market = {"regime": "Confirmed Uptrend", "ceiling": 1, "new_limit": 3, "risk": .005}
        risk = {"drawdown": 0, "risk_used": 0}
        book = Replay()
        book.pending = {"NVDA": history}, [("NVDA", signal, 100)], market, risk, {}
        book.execute(day, 1, {"NVDA": bar(day, opening=101, low=99)})
        self.assertEqual(book.positions, {})
        book.execute(day, 1, {"NVDA": bar(day, low=99)})
        self.assertIn("NVDA", book.positions)

    def test_open_exit_to_cash_restores_pilot_sizing_for_queued_entry(self):
        day = "2025-01-02"
        history = History([bar(day)] * 253)
        scenarios = [
            ("Confirmed Uptrend", 1, .005, 100, 95, 94, "S1-SEPA"),
            ("Correction", .20, .0015, 202, 100, 99, "S4-KELL-CYCLE"),
        ]
        for regime, ceiling, budget, held, stop, opening, strategy in scenarios:
            with self.subTest(regime=regime):
                signal = Signal(strategy, "test", 100, 97, 112, triggered=True, reversal=True)
                market = {"regime": regime, "ceiling": ceiling, "new_limit": 1,
                          "risk": budget, "multiplier": 1}
                risk = {"drawdown": 0, "risk_used": 0}
                book = Replay()
                book.pilot = False
                cost = held * 100
                book.cash -= cost
                book.positions["AMD"] = Trade(Holding("AMD", held, 100, stop, stop, strategy,
                                                      "2024-12-31", False), cost)
                book.pending = {"NVDA": history}, [("NVDA", signal, 100)], market, risk, {}
                book.execute(day, 1, {"AMD": bar(day, opening, 92), "NVDA": bar(day, low=99)})
                entry = 100 * (1 + SLIPPAGE)
                equity = INITIAL - cost + held * opening * (1 - SLIPPAGE)
                self.assertEqual(set(book.positions), {"NVDA"})
                self.assertTrue(book.pilot)
                self.assertEqual(book.cycle_start, equity)
                self.assertEqual(book.positions["NVDA"].holding.shares,
                                 int(equity * budget * .5 / (entry - signal.stop)))

    def test_close_without_indexes_locks_entries_even_after_equity_recovers(self):
        missing, next_day = "2025-01-06", "2025-01-07"
        signal = Signal("S1-SEPA", "test", 100, 97, 112, triggered=True)
        book = Replay()
        book.cash -= 20_000
        book.positions["AMD"] = Trade(Holding("AMD", 200, 100, 60, 60, signal.strategy,
                                              "2025-01-03", False), 20_000)
        book.execute(missing, 1, {"AMD": bar(missing, 100, 69, 70)})
        book.close(missing, 1, None, signal.strategy)
        self.assertEqual(book.curve[-1], 94_000)
        self.assertEqual(book.month_lock_date, missing)
        self.assertIsNone(book.pending)
        book.execute(next_day, 2, {"AMD": bar(next_day)})
        history = History([bar(next_day)] * 253)
        indexes = dict.fromkeys(("SPY", "QQQ"), history)
        session = indexes, {"AMD": history, "NVDA": history}, dict.fromkeys(SECTOR, history), [("NVDA", signal, 100)]
        book.close(next_day, 2, session, signal.strategy)
        self.assertEqual(book.curve[-1], INITIAL)
        self.assertEqual(book.month_lock_date, missing)
        self.assertEqual(book.pending[1], [])
        self.assertIn("monthly loss", book.pending[2]["gate"])
        book.execute("2025-02-03", 3, {})
        self.assertIsNone(book.month_lock_date)

    def test_scoring_window_and_missing_index_session_validation(self):
        start, end = date(2019, 10, 1), date(2026, 12, 8)
        dates = [start + timedelta(days=i) for i in range((end - start).days + 1)]
        bars = [bar(day.isoformat()) for day in dates if day.weekday() < 5]
        data = MarketData({"SPY": bars, "QQQ": bars}, "fixture", "")
        warmup, days = scoring_window(data, end)
        self.assertEqual((warmup, days[0], days[-1]), ("2021-12-07", "2021-12-08", "2026-12-08"))
        data.bars["QQQ"] = bars[:-2] + bars[-1:]
        with self.assertRaisesRegex(ValueError, "missing index sessions"):
            scoring_window(data, end)

    def test_stock_only_session_executes_queued_buy_and_active_stop(self):
        warmup, first, missing, last = "2025-01-02", "2025-01-03", "2025-01-06", "2025-01-07"
        index_bars = [bar(day) for day in (warmup, first, last)]
        stock_bars = [bar(first), bar(missing, 101, 96), bar(last)]
        data = MarketData({"SPY": index_bars, "QQQ": index_bars, "NVDA": stock_bars}, "fixture", "")
        history = History([bar(first)] * 253)
        signal = Signal("S1-SEPA", "test", 100, 97, 112, triggered=True)
        session = {}, {"NVDA": history}, dict.fromkeys(SECTOR), [("NVDA", signal, 100)]
        market = {"regime": "Confirmed Uptrend", "ceiling": 1, "new_limit": 3, "risk": .005,
                  "base_risk": .01, "gate": None, "month_lock_date": None}
        with (patch("backtest.scoring_window", return_value=(warmup, [first, last])),
              patch("backtest.session_inputs", side_effect=[None, session, None]) as session_inputs,
              patch("backtest.outlook", return_value=market)):
            result = run(data, date.fromisoformat(last))
        self.assertEqual([call.args[1] for call in session_inputs.call_args_list], [warmup, first, last])
        self.assertEqual(result["missing_index_sessions"], [missing])
        self.assertEqual(result["sessions"], 3)
        row = next(row for row in result["strategies"] if row["id"] == signal.strategy)
        entry = 101 * (1 + SLIPPAGE)
        shares = int(INITIAL * .005 / (entry - signal.stop))
        self.assertEqual(row["trades"], 1)
        self.assertAlmostEqual(row["total_return"], shares * (97 * (1 - SLIPPAGE) - entry) / INITIAL)

    def test_metrics_and_scoring_coverage(self):
        days = ["2020-01-02", "2025-01-02"]
        score = summarize([100, 120, 90, 110], days, [(20, 100), (-5, 100)])
        self.assertAlmostEqual(score["total_return"], .1)
        self.assertAlmostEqual(score["annualized_return"], 1.1 ** .2 - 1, places=4)
        self.assertAlmostEqual(score["max_drawdown"], .25)
        self.assertEqual(score["trades"], 2)
        self.assertEqual(score["win_rate"], .5)
        self.assertAlmostEqual(score["expectancy"], .075)

        warmup = "2019-12-31"
        missing = "2023-01-03"
        bars = [bar(warmup), bar(days[0]), bar(days[1], close=120)]
        data = MarketData({"SPY": bars, "QQQ": bars + [bar(missing)]}, "fixture", "")
        session = {}, {}, dict.fromkeys(SECTOR), []
        market = {"base_risk": .01, "ceiling": 1, "gate": "test", "month_lock_date": None,
                  "regime": "Correction"}
        with (patch("backtest.scoring_window", return_value=(warmup, days)),
              patch("backtest.session_inputs", return_value=session),
              patch("backtest.outlook", return_value=market)):
            result = run(data, date.fromisoformat(days[-1]))
        self.assertAlmostEqual(result["benchmark"]["total_return"], 1.2 * (1 - SLIPPAGE) / (1 + SLIPPAGE) - 1)
        self.assertEqual(result["missing_index_sessions"], [missing])
        self.assertEqual(result["sessions"], 3)
        self.assertEqual(result["correction_sessions"], 2)
        self.assertEqual(result["core_overlay"]["s5_weight"], .20)
        self.assertAlmostEqual(result["core_overlay"]["total_return"], result["benchmark"]["total_return"] * .80)
        self.assertEqual({row["id"] for row in result["strategies"]}, set(RULES))
        for row in result["strategies"]:
            if row["id"] in NOT_TESTED:
                self.assertIn("reason", row)
                self.assertNotIn("total_return", row)
            else:
                self.assertEqual(row["total_return"], 0)
                self.assertEqual(row["trades"], 0)
                self.assertIsNone(row["expectancy"])
                self.assertAlmostEqual(row["vs_spy"], -result["benchmark"]["total_return"])

    def test_core_and_overlay_have_separate_capital_and_overlay_only_trade_stats(self):
        warmup, first, last = "2024-12-31", "2025-01-02", "2025-01-03"
        data = MarketData({
            "SPY": [bar(warmup), bar(first), bar(last, close=110)],
            "QQQ": [bar(warmup), bar(first), bar(last, close=105)],
            "NVDA": [bar(first, low=99), bar(last, low=99, close=105)],
        }, "fixture", "")
        strategy = "S5-PULLBACK-RECLAIM"
        history = History([bar(warmup)] * 253)
        signal = Signal(strategy, "test", 100, 98, 112, triggered=True)
        session = {}, {"NVDA": history}, dict.fromkeys(SECTOR), [("NVDA", signal, 100)]
        market = {"regime": "Confirmed Uptrend", "ceiling": 1, "new_limit": 3, "risk": .005,
                  "base_risk": .01, "gate": None, "month_lock_date": None}
        with (patch("backtest.scoring_window", return_value=(warmup, [first, last])),
              patch("backtest.session_inputs", return_value=session),
              patch("backtest.outlook", return_value=market)):
            result = run(data, date.fromisoformat(last))
        overlay = result["core_overlay"]
        entry = 100 * (1 + SLIPPAGE)
        exit_price = 105 * (1 - SLIPPAGE)
        sleeve = INITIAL * .20
        shares = min(int(sleeve * .005 / (entry - signal.stop)), int(sleeve * .20 / entry))
        self.assertEqual(overlay["trades"], 1)
        self.assertEqual(overlay["win_rate"], 1)
        self.assertAlmostEqual(overlay["expectancy"], exit_price / entry - 1)
        self.assertAlmostEqual(overlay["total_return"],
                               result["benchmark"]["total_return"] * .80 + shares * (exit_price - entry) / INITIAL)
        self.assertAlmostEqual(overlay["vs_spy"], overlay["total_return"] - result["benchmark"]["total_return"])

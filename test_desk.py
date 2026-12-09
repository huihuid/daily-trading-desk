from dataclasses import replace
from datetime import date, datetime, timedelta
import json
from pathlib import Path
from shutil import which
import socket
import subprocess
from tempfile import TemporaryDirectory
from threading import Event, Thread
from time import monotonic
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from app import DeskServer, Handler, sample_portfolio
from desk import Holding, build_report, history_as_of, holding_action, index_state, inputs, outlook, plan, suggested_shares
from market_data import ET, Bar, MarketData, decode, demo_market, expected_session, load_market, sessions
from strategies import History, breakout, kell, make_signal, pullback, theme, theme_strength, weekly_base


class DeskRulesTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.data = demo_market()
        cls.day = sessions(cls.data)[0]
        cls.portfolio = sample_portfolio(cls.data)

    def management_fixture(self, strategy, closes, age):
        days = [b.date for b in self.data.bars["SPY"][-len(closes):]]
        history = History([Bar(day, close, close+1, close-1, close, 1_000_000)
                           for day, close in zip(days, closes)])
        holding = Holding("NVDA", 30, 100, 85, 85, strategy, days[-1-age], False)
        return holding, history, {"regime": "Confirmed Uptrend"}

    def test_nasdaq_decode_filters_future_invalid_and_unordered_rows(self):
        bar = {"open": "$100.00", "high": "$103.11", "low": "$99.50", "close": "$101.20",
               "volume": "12,500,000"}
        rows = [dict(bar, date=d) for d in ("01/05/2026", "01/02/2026", "01/06/2026", "01/02/2026")]
        rows.append(dict(bar, date="01/01/2026", close="nan"))
        actual = decode(rows, date(2026, 1, 5))
        self.assertEqual([b.date for b in actual], ["2026-01-02", "2026-01-05"])
        self.assertEqual(actual[0].volume, 12_500_000)

    def test_nasdaq_failure_uses_labeled_demo_with_or_without_stale_cache(self):
        with TemporaryDirectory() as tmp, patch("market_data.fetch", return_value=[]) as fetch:
            cache = Path(tmp) / "nasdaq.json"
            with patch("market_data.CACHE", cache):
                for has_stale_cache in (False, True):
                    with self.subTest(has_stale_cache=has_stale_cache):
                        if has_stale_cache:
                            cache.write_text(json.dumps({
                                "fetched": "2000-01-01T21:00:00-05:00",
                                "bars": {s: [list(vars(b).values()) for b in bars]
                                         for s, bars in self.data.bars.items()},
                            }))
                        fetch.reset_mock()
                        data = load_market()
                        fetch.assert_called()
                        self.assertTrue(data.sample)
                        self.assertEqual(data.source, "Synthetic demo")
                        self.assertIn("fictional", data.detail)

    def test_sepa_uses_prior_pivot_and_trigger_volume(self):
        report = build_report(self.data, self.day, {})
        signals = [v for v in report["watch"] if v["symbol"] == "PLTR" and v["strategy"] == "S1-SEPA"]
        self.assertEqual(len(signals), 1)
        signal = signals[0]
        self.assertTrue(signal["triggered"])
        self.assertIn("Closed above the pivot", signal["reason"])
        bars = self.data.bars["PLTR"]
        self.assertGreater(signal["entry"], max(b.high for b in bars[-11:-1]))
        self.assertEqual(signal["stop"], min(b.low for b in bars[-11:-1]))
        without_volume = dict(self.data.bars, PLTR=bars[:-1] + [replace(bars[-1], volume=1_600_000)])
        report = build_report(MarketData(without_volume, "test", ""), self.day, {})
        signal = next(v for v in report["watch"] if v["symbol"] == "PLTR" and v["strategy"] == "S1-SEPA")
        self.assertFalse(signal["triggered"])
        self.assertIn(f'Needs a close above ${signal["entry"]:.2f}', signal["reason"])
        self.assertIn("1.4× average volume", signal["reason"])

    def test_episodic_pivot_is_watch_only_never_a_buy(self):
        r = build_report(self.data, self.day, {})
        gap = next(v for v in r["watch"] if v["symbol"] == "COIN" and v["strategy"] == "S3-EP")
        self.assertTrue(gap["watch_only"])
        self.assertFalse(gap["triggered"])
        self.assertIn("News and early trading still need confirmation", gap["reason"])
        self.assertNotIn("COIN", [v["symbol"] for v in r["positions"]])

    def test_episodic_watch_retains_wide_day_low_stop(self):
        bars = self.data.bars["COIN"]
        wide_bar = replace(bars[-1], low=bars[-1].close * .89)
        data = MarketData(dict(self.data.bars, COIN=bars[:-1] + [wide_bar]), "test", "")
        r = build_report(data, self.day, {})
        gap = next(v for v in r["watch"] if v["symbol"] == "COIN" and v["strategy"] == "S3-EP")
        self.assertTrue(gap["watch_only"])
        self.assertEqual(gap["stop"], wide_bar.low)
        self.assertNotIn("COIN", [v["symbol"] for v in r["positions"]])

    def test_no_lookahead_and_future_holding_excluded(self):
        day = sessions(self.data)[12]
        clipped = {s: [b for b in bars if b.date <= day] for s, bars in self.data.bars.items()}
        report = build_report(self.data, day, self.portfolio)
        self.assertEqual(report, build_report(MarketData(clipped, "test", ""), day, self.portfolio))
        self.assertEqual(report["excluded"], ["AMD", "NET", "NVDA"])

    def test_demo_has_all_four_actions_and_risk_is_bounded(self):
        report = build_report(self.data, self.day, self.portfolio)
        self.assertEqual({r["action"] for r in report["positions"]}, {"BUY", "HOLD", "TRIM", "EXIT"})
        buy = next(r for r in report["positions"] if r["action"] == "BUY")
        self.assertLessEqual(buy["risk_dollars"], report["market"]["risk"] * report["equity"])
        self.assertLessEqual(buy["weight"], .20)
        self.assertEqual(buy["target"], int(buy["target"]))

    def test_market_outlook_explains_the_active_regime_and_setup_limit(self):
        market = build_report(self.data, self.day, {})["market"]
        self.assertEqual((market["regime"], market["setups"], market["ceiling"]),
                         ("Confirmed Uptrend", 2, .60))
        self.assertTrue(any("Only 2 stocks triggered" in reason for reason in market["drivers"]))
        for distribution, regime, evidence in (
                (4, "Uptrend Under Pressure", "4 selling days"),
                (5, "Correction", "5 selling days")):
            with self.subTest(regime=regime):
                states = dict(market["indexes"])
                states["SPY"] = dict(states["SPY"], distribution=[self.day] * distribution)
                with patch("desk.index_state", side_effect=states.values()):
                    result = build_report(self.data, self.day, {})["market"]
                self.assertEqual(result["regime"], regime)
                self.assertTrue(any(evidence in reason for reason in result["drivers"]))

    def test_section_5_position_tags_identify_the_rule_that_fired(self):
        report = build_report(self.data, self.day, self.portfolio)
        positions = {r["symbol"]: r for r in report["positions"]}
        self.assertEqual((positions["PLTR"]["strategy"], positions["PLTR"]["rule"]),
                         ("S1-SEPA", "S1.entry"))
        self.assertEqual((positions["NVDA"]["strategy"], positions["NVDA"]["rule"]),
                         ("S9-CANSLIM-LEADER", "S9.freeroll"))
        self.assertEqual((positions["AMD"]["strategy"], positions["AMD"]["rule"]),
                         ("S2-MOMO-BO", "R4.stop"))
        constrained = build_report(self.data, self.day, dict(self.portfolio, equity=4500))
        self.assertEqual(next(r["rule"] for r in constrained["positions"] if r["symbol"] == "NET"), "R4.exposure")

    def test_higher_equity_changes_shares_and_month_breaker_blocks_buys(self):
        report = build_report(self.data, self.day, {"equity": 80_000})
        bigger = build_report(self.data, self.day, {"equity": 160_000})
        self.assertGreater(bigger["positions"][0]["target"], report["positions"][0]["target"])
        cutoff = build_report(self.data, self.day, {**self.portfolio, "equity": 95_000, "month_start": 100_000})
        self.assertIn("monthly loss", cutoff["market"]["gate"])
        self.assertNotIn("BUY", [r["action"] for r in cutoff["positions"]])
        self.assertIn("EXIT", [r["action"] for r in cutoff["positions"]])

    def test_risk_and_gross_caps(self):
        self.assertEqual(suggested_shares(100000, .005, 50, 45, 20000), 100)
        self.assertEqual(suggested_shares(100000, .005, 50, 49, 1100), 22)
        self.assertEqual(suggested_shares(100000, .005, 50, 50, 1100), 0)
        self.assertEqual(suggested_shares(1000, .001, 10.3, 10.2, 103), 10)
        self.assertEqual(suggested_shares(1000, .002, 10.3, 10.2, 102.99), 9)
        self.assertIsNone(make_signal("test", "", 100, 91))
        portfolio = dict(self.portfolio, equity=4_500)
        report = build_report(self.data, self.day, portfolio)
        self.assertNotIn("BUY", [r["action"] for r in report["positions"]])
        self.assertLessEqual(sum(r["weight"] for r in report["positions"]), report["market"]["ceiling"])

    def test_buy_names_the_binding_limit_and_flags_oversized_holdings(self):
        portfolio = dict(self.portfolio, equity=60_000)
        portfolio["holdings"] = [dict(h, shares=80) if h["symbol"] == "NET" else h
                                 for h in self.portfolio["holdings"]]
        report = build_report(self.data, self.day, portfolio)
        positions = {r["symbol"]: r for r in report["positions"]}
        buy = positions["PLTR"]
        self.assertEqual((buy["action"], buy["change"]), ("BUY", 18))
        self.assertIn("limited by the per-trade risk budget", buy["reason"])
        self.assertLessEqual(buy["risk_dollars"], 105)
        self.assertEqual(positions["NET"]["action"], "HOLD")
        self.assertIn("20% name cap", positions["NET"]["cap_alert"])
        trim = positions["NVDA"]
        self.assertEqual((trim["change"], trim["active_stop"], trim["stop"]), (-7, 131.39, 134.35))

    def test_exposure_trim_keeps_strategy_trim_and_stop_instruction(self):
        holding = self.portfolio["holdings"][0]
        report = build_report(self.data, self.day, {"equity": 2500, "holdings": [holding]})
        trim = report["positions"][0]
        self.assertEqual((trim["action"], trim["change"], trim["stop"]), ("TRIM", -10, 134.35))
        self.assertIn("S9.freeroll", trim["reason"])
        self.assertIn("60% exposure ceiling", trim["reason"])

    def test_buy_allocation_uses_only_cash_before_proposed_sells(self):
        holding, history, market = self.management_fixture("S11-THEME-POSITION", [100]*51, 1)
        market.update(ceiling=1, new_limit=3, risk=.005, gate=None)
        holdings = {s: replace(holding, symbol=s, shares=200) for s in ("NVDA", "META", "AAPL", "JPM")}
        holdings["AMD"] = replace(holding, symbol="AMD", shares=190, stop=100)
        histories = dict.fromkeys((*holdings, "XOM", "LLY"), history)
        signal = make_signal("S1-SEPA", "Test", 100, 99)
        recs, held, _ = plan(holdings, histories, [("XOM", signal, 2), ("LLY", signal, 1)],
                             market, 100_000, {"drawdown": 0})
        self.assertEqual(held, 99_000)
        self.assertEqual(next(r for r in recs if r["symbol"] == "AMD")["change"], -190)
        buys = [r for r in recs if r["action"] == "BUY"]
        self.assertEqual([(r["symbol"], r["change"]) for r in buys], [("XOM", 10)])
        self.assertIn("limited by available cash", buys[0]["reason"])

    def test_group_cap_uses_existing_marked_value_and_flags_overages(self):
        holding, history, market = self.management_fixture("S11-THEME-POSITION", [100]*51, 1)
        market.update(ceiling=1, new_limit=3, risk=.005, gate=None)
        holdings = {"NET": replace(holding, symbol="NET", shares=200),
                    "MSFT": replace(holding, symbol="MSFT", shares=195)}
        histories = dict.fromkeys(("NET", "MSFT", "PLTR"), history)
        picks = [("PLTR", make_signal("S1-SEPA", "Test", 100, 99), 1)]
        recs, _, _ = plan(holdings, histories, picks, market, 100_000, {"drawdown": 0})
        self.assertEqual((recs[-1]["action"], recs[-1]["change"]), ("BUY", 5))
        self.assertIn("limited by the 40% group cap", recs[-1]["reason"])
        holdings["MSFT"] = replace(holdings["MSFT"], shares=201)
        recs, _, _ = plan(holdings, histories, picks, market, 100_000, {"drawdown": 0})
        self.assertEqual([r["action"] for r in recs], ["HOLD", "HOLD"])
        self.assertTrue(all("40% group cap" in r["cap_alert"] for r in recs))

    def test_buy_exactly_fits_remaining_drawdown_budget(self):
        _, history, market = self.management_fixture("S1-SEPA", [100]*51, 0)
        market.update(ceiling=1, new_limit=3, risk=.00125, gate=None)
        equity, holdings, risk = inputs({"equity": 10_000, "peak": 12_000, "risk_used": "4.98"})
        picks = [("PLTR", make_signal("S1-SEPA", "Test", 100, 98), 1)]
        recs, _, _ = plan(holdings, {"PLTR": history}, picks, market, equity, risk)
        self.assertEqual([(r["action"], r["change"], r["risk_dollars"]) for r in recs], [("BUY", 1, 2)])
        self.assertIn("limited by the remaining drawdown risk budget", recs[0]["reason"])
        exhausted = build_report(self.data, self.day, {"equity": 10_000, "peak": 12_000, "risk_used": "5"})
        self.assertIn("drawdown loss budget is exhausted", exhausted["market"]["gate"])

    def test_monthly_lockout_persists_after_recovery_only_for_breach_month(self):
        dates = sessions(self.data)
        breach = next(d for d in dates if d.startswith("2026-03"))
        before = dates[dates.index(breach) + 1]
        after = dates[dates.index(breach) - 1]
        previous = dates[dates.index(breach) + 2]
        first = build_report(self.data, before, {"equity": 95_000, "month_start": 100_000})
        self.assertEqual(first["market"]["month_lock_date"], before)
        recovered = {"equity": 110_000, "month_start": 100_000, "month_lock_date": before}
        still_locked = build_report(self.data, breach, recovered)
        self.assertEqual(still_locked["market"]["month_lock_date"], before)
        self.assertIn("monthly loss", still_locked["market"]["gate"])
        self.assertNotIn("BUY", [r["action"] for r in still_locked["positions"]])
        for day in (previous, after):
            with self.subTest(day=day):
                self.assertIsNone(build_report(self.data, day, recovered)["market"]["month_lock_date"])

    def test_review_positions_above_exposure_ceiling_are_flagged(self):
        holding = dict(self.portfolio["holdings"][0], shares=1000, strategy="S6-INTRADAY-SQUEEZE")
        result = build_report(self.data, self.day, {"holdings": [holding]})
        self.assertEqual([r["action"] for r in result["positions"]], ["REVIEW"])
        self.assertGreater(result["positions"][0]["weight"], result["market"]["ceiling"])
        self.assertIn("still exceed the 60% exposure ceiling", result["note"])

    def test_strategy_management_does_not_trim_twice_and_gap_hits_stop(self):
        _, holdings, _ = inputs(self.portfolio)
        nvda, amd = (history_as_of(self.data.bars[s], self.day, 253) for s in ("NVDA", "AMD"))
        state = {"regime": "Confirmed Uptrend"}
        trade = holding_action(holdings["NVDA"], nvda, state)
        self.assertEqual(trade[:3], ("TRIM", 13, holdings["NVDA"].entry))
        self.assertEqual(holding_action(replace(holdings["NVDA"], trimmed=True), nvda, state)[0], "HOLD")
        exit_ = holding_action(holdings["AMD"], amd, state)
        self.assertEqual(exit_[0], "EXIT")
        self.assertIn("Open gapped below", exit_[3])

    def test_entry_session_uses_stop_at_close_but_not_the_intraday_low(self):
        holding, history, market = self.management_fixture("S11-THEME-POSITION", [100]*51, 0)
        self.assertEqual(holding_action(replace(holding, stop=99), history, market)[0], "HOLD")
        self.assertEqual(holding_action(replace(holding, stop=100), history, market)[:3], ("EXIT", 0, 100))

    def test_momentum_and_episodic_trails_activate_after_partial(self):
        for strategy in ("S2-MOMO-BO", "S3-EP"):
            with self.subTest(strategy=strategy):
                holding, history, market = self.management_fixture(strategy, [100]*50 + [98], 1)
                self.assertEqual(holding_action(holding, history, market)[0], "HOLD")
                self.assertEqual(holding_action(replace(holding, trimmed=True), history, market)[0], "EXIT")
                self.assertEqual(holding_action(replace(holding, stop=98), history, market)[0], "EXIT")

    def test_timed_partials_apply_to_flat_and_losing_holdings(self):
        for strategy, age in (("S2-MOMO-BO", 3), ("S3-EP", 5)):
            for close in (98, 100):
                with self.subTest(strategy=strategy, close=close):
                    holding, history, market = self.management_fixture(strategy, [100]*50 + [close], age)
                    action, shares, stop, reason, _ = holding_action(holding, history, market)
                    self.assertEqual((action, shares, stop), ("TRIM", 20, holding.stop))
                    self.assertIn(f"day {age} partial", reason)
                    self.assertNotIn("breakeven", reason)

    def test_single_share_momentum_and_episodic_trails_activate_when_partial_is_due(self):
        for strategy, age, trail in (("S2-MOMO-BO", 3, "SMA10"), ("S3-EP", 5, "SMA20")):
            with self.subTest(strategy=strategy):
                holding, history, market = self.management_fixture(strategy, [100]*50 + [98], age)
                single = replace(holding, shares=1)
                earlier = replace(single, opened=history.bars[-age].date)
                self.assertEqual(holding_action(earlier, history, market)[0], "HOLD")
                action, shares, _, reason, _ = holding_action(single, history, market)
                self.assertEqual((action, shares), ("EXIT", 0))
                self.assertIn(trail, reason)

    def test_s2_exit_uses_day_three_not_an_early_3r_partial(self):
        holding, history, market = self.management_fixture("S2-MOMO-BO", [100]*50 + [115], 2)
        holding = replace(holding, initial_stop=95, stop=95)
        self.assertEqual(holding_action(holding, history, market)[0], "HOLD")
        ep = replace(holding, strategy="S3-EP")
        self.assertEqual(holding_action(ep, history, market)[0], "TRIM")

    def test_s2_base_prior_advance_includes_last_session_before_consolidation(self):
        _, history, _ = self.management_fixture("S2-MOMO-BO", [100]*52 + [131] + [127]*10 + [130], 1)
        history.momentum = {21: 100}
        with patch.object(history, "adr", return_value=.05), patch.object(history, "atr", side_effect=[1, 2]):
            signal = breakout(history)
        self.assertIsNotNone(signal)
        self.assertIn("31% before a 10-session base", signal.reason)
        self.assertTrue(signal.triggered)
        history.momentum = {21: 98}
        self.assertIsNone(breakout(history))

    def test_s4_crossback_only_uses_the_first_qualifying_pullback(self):
        _, history, _ = self.management_fixture("S4-KELL-CYCLE", [100]*240 + [102]*4, 1)
        with patch("strategies.wedge_pop", side_effect=lambda h, i: i == -4):
            with patch("strategies.crossback", side_effect=lambda h, i: i == -1):
                signal = kell(history)
                self.assertEqual((signal.strategy, signal.rule), ("S4-KELL-CYCLE", "S4.crossback"))
            with patch("strategies.crossback", side_effect=lambda h, i: i in (-2, -1)):
                self.assertIsNone(kell(history))

    def test_s5_sel_rank_and_stop_follow_the_strict_half_adr_limit(self):
        _, history, _ = self.management_fixture("S5-PULLBACK-RECLAIM", list(range(30, 101)) + [100]*8, 1)
        with patch.object(history, "adr", return_value=.05):
            history.momentum = {21: 95}
            self.assertIsNone(pullback(history))
            history.momentum[21] = 100
            self.assertEqual(pullback(history).stop, 99)
            history.last = replace(history.last, low=97)
            self.assertIsNone(pullback(history))

    def test_s7_target_exit_uses_intraday_high_and_time_exit_counts_sessions(self):
        holding, history, market = self.management_fixture("S7-LASTHOUR-ACCUM", [100]*50 + [114], 19)
        holding = replace(holding, initial_stop=95, stop=95)
        self.assertEqual(holding_action(holding, history, market)[-1], "S7.target")
        self.assertEqual(holding_action(replace(holding, opened=history.last.date), history, market)[0], "HOLD")
        holding, history, market = self.management_fixture("S7-LASTHOUR-ACCUM", [100]*51, 20)
        self.assertEqual(holding_action(holding, history, market)[-1], "S7.time")

    def test_s7_target_accepts_exact_3r_at_the_entry_session_close_or_a_later_high(self):
        holding, history, market = self.management_fixture("S7-LASTHOUR-ACCUM", [100]*50 + [101.4], 0)
        holding = replace(holding, entry=100.2, initial_stop=99.8, stop=99.8)
        result = holding_action(holding, history, market)
        self.assertEqual(result[-1], "S7.target")
        self.assertIn("entry-session close", result[3])
        bar = replace(history.last, open=100.2, high=101.4, low=100, close=100.2)
        history = History(history.bars[:-1] + [bar])
        self.assertEqual(holding_action(holding, history, market)[0], "HOLD")
        holding = replace(holding, opened=history.bars[-2].date)
        self.assertEqual(holding_action(holding, history, market)[-1], "S7.target")

    def test_s8_base_accepts_a_61_session_base_that_meets_measured_move(self):
        _, history, _ = self.management_fixture("S8-WEEKLY-BASE", [104]*131 + [105.5], 1)
        bars = [replace(b, high=b.close, low=103) for b in history.bars]
        bars[-62] = replace(bars[-62], high=105, low=90)
        bars[-1] = replace(bars[-1], volume=1_500_000)
        signal = weekly_base(History(bars))
        self.assertTrue(signal.triggered)
        self.assertIn("over 61 sessions", signal.reason)
        self.assertGreaterEqual(signal.rr, 5)

    def test_weekly_base_trim_uses_post_entry_peak(self):
        holding, history, market = self.management_fixture("S8-WEEKLY-BASE", [96]*40 + [111]*8 + [114.5, 105], 3)
        self.assertEqual(holding_action(holding, history, market)[:2], ("TRIM", 7))
        later_entry = replace(holding, opened=history.bars[-2].date)
        self.assertEqual(holding_action(later_entry, history, market)[0], "HOLD")

    def test_s9_exit_uses_two_closes_below_weekly_ma_even_on_light_volume(self):
        holding, history, market = self.management_fixture("S9-CANSLIM-LEADER", [110]*80 + [104, 103], 3)
        bars = history.bars[:-1] + [replace(history.last, volume=1)]
        result = holding_action(holding, History(bars), market)
        self.assertEqual((result[0], result[-1]), ("EXIT", "S9.exit"))
        self.assertIn("two closes below the 10-week SMA", result[3])
        bars[-2] = replace(bars[-2], close=110)
        self.assertEqual(holding_action(holding, History(bars), market)[0], "HOLD")

    def test_s10_exit_uses_weekly_closes_not_a_150_day_average(self):
        holding, history, market = self.management_fixture("S10-BEST-POSITION", [115]*160, 3)
        bars = [replace(b, close=95) if date.fromisoformat(b.date).weekday() == 4 else b for b in history.bars]
        bars[-1] = replace(bars[-1], low=99, close=100)
        h = History(bars)
        self.assertLess(h.c, h.sma(150))
        self.assertEqual(holding_action(holding, h, market)[0], "HOLD")
        bars[-1] = replace(bars[-1], low=89, close=90)
        self.assertEqual(holding_action(holding, History(bars), market)[-1], "S10.exit")

    def test_s11_theme_counts_recent_breakouts_and_rr_uses_nearest_resistance(self):
        _, history, _ = self.management_fixture("S11-THEME-POSITION", [100]*263 + [104], 1)
        bars = history.bars[:]
        bars[-120] = replace(bars[-120], high=139)
        bars[-60] = replace(bars[-60], high=106)
        histories = {s: History(bars) for s in ("NVDA", "AMD", "AVGO")}
        groups = theme_strength(histories, dict.fromkeys(histories, "Semiconductors"))
        self.assertEqual(groups["Semiconductors"][0], 3)
        h = histories["NVDA"]
        h.rs = 100
        self.assertIsNone(theme(h, "Semiconductors", groups))
        bars[-60] = replace(bars[-60], high=108)
        h = History(bars)
        h.rs = 100
        self.assertEqual(theme(h, "Semiconductors", groups).target, 108)

    def test_s11_rr_rejects_buy_if_swing_high_older_than_one_year_is_within_4r(self):
        _, history, _ = self.management_fixture("S11-THEME-POSITION", [100]*300 + [104], 1)
        history.rs = 100
        groups = {"Semiconductors": (3, .20)}
        self.assertEqual(theme(history, "Semiconductors", groups).target, 110)
        bars = history.bars[:]
        bars[-260] = replace(bars[-260], high=106)
        blocked = History(bars)
        blocked.rs = 100
        self.assertIsNone(theme(blocked, "Semiconductors", groups))

    def test_r3_filters_weak_rr_and_uses_s11_specific_drawdown_risk_ceiling(self):
        histories = {"NVDA": History(self.data.bars["NVDA"])}
        equity = 100_000
        weak = make_signal("S11-THEME-POSITION", "test", 50, 49, target=53)
        strong = replace(weak, target=54)
        for drawdown, expected in ((0, 300), (.08, 150), (.12, 75)):
            with self.subTest(drawdown=drawdown):
                _, _, risk = inputs({"equity": equity, "peak": equity / (1 - drawdown), "pilot": False})
                indexes = {s: History(self.data.bars[s]) for s in ("SPY", "QQQ")}
                bullish = {s: histories["NVDA"] for s in self.data.bars if s not in indexes}
                picks = [(s, strong, 1) for s in ("NVDA", "AMD", "AVGO")]
                market = outlook(indexes, bullish, picks, risk)
                self.assertEqual(market["base_risk"], .005)
                self.assertEqual(plan({}, histories, [("NVDA", weak, 1)], market, equity, risk)[0], [])
                rec, = plan({}, histories, [("NVDA", strong, 1)], market, equity, risk)[0]
                self.assertEqual(rec["risk_dollars"], expected)

    def test_invalid_portfolio_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "Account equity"):
            inputs({"equity": "nan"})
        holding = dict(self.portfolio["holdings"][0], initial_stop=100000)
        with self.assertRaisesRegex(ValueError, "initial stop"):
            inputs({"holdings": [holding]})

    def test_index_distribution_uses_last_25_and_higher_volume(self):
        bars = list(self.data.bars["SPY"])
        prior = bars[-2]
        bars[-1] = Bar(self.day, prior.close, prior.close, prior.close * .997, prior.close * .997, prior.volume + 1)
        state = index_state(History(bars))
        self.assertEqual(state["distribution"], [self.day])
        self.assertEqual(len(state["series"]), 32)

    def test_distribution_expires_at_25_sessions_or_after_five_percent_recovery(self):
        bars = [Bar((date(2023, 1, 1) + timedelta(days=i)).isoformat(), c, c, c, c, v)
                for i, (c, v) in enumerate([(100, 10)] * 253 + [(99, 11)] + [(99, 10)] * 25)]
        selling_day = bars[253].date
        self.assertEqual(index_state(History(bars[:-1]))["distribution"], [selling_day])
        self.assertEqual(index_state(History(bars))["distribution"], [])
        recovery_close = 99 * 1.05
        bars[254] = replace(bars[254], open=recovery_close, high=recovery_close,
                            low=recovery_close, close=recovery_close)
        self.assertEqual(index_state(History(bars[:255]))["distribution"], [])
        self.assertNotIn(selling_day, index_state(History(bars[:256]))["distribution"])

    def test_follow_through_clears_correction_on_day_four_and_rally_low_can_fail(self):
        prices = [(90 + i * .1, 89 + i * .1, 10) for i in range(253)]
        prices.extend([(90, 85, 10), (91, 90, 10), (92.5, 90, 20), (92, 90, 10),
                       (93.3, 90, 20), (88, 84, 10)])
        bars = [Bar((date(2023, 1, 1) + timedelta(days=i)).isoformat(), c, c, low, c, v)
                for i, (c, low, v) in enumerate(prices)]
        _, _, risk = inputs({})
        for offset, expected in ((-3, "Correction"), (-2, "Correction"),
                                 (-1, "Uptrend Under Pressure"), (None, "Correction")):
            prefix = bars[:offset]
            clipped = History(prefix)
            as_of = history_as_of(bars, prefix[-1].date, 253)
            actual = outlook(dict.fromkeys(("SPY", "QQQ"), as_of), {}, [], risk)
            self.assertEqual(actual, outlook(dict.fromkeys(("SPY", "QQQ"), clipped), {}, [], risk))
            self.assertEqual(actual["regime"], expected, prefix[-1].date)
            self.assertEqual(actual["indexes"]["SPY"]["follow_through"],
                             prefix[-1].date if offset == -1 else None)
            self.assertEqual(actual["indexes"]["QQQ"]["follow_through"],
                             prefix[-1].date if offset == -1 else None)
        for failed, active in (("SPY", "QQQ"), ("QQQ", "SPY")):
            indexes = {failed: History(bars), active: History([*bars[:-1], replace(bars[-1], low=86)])}
            actual = outlook({s: indexes[s] for s in ("SPY", "QQQ")}, {}, [], risk)
            self.assertEqual(actual["regime"], "Uptrend Under Pressure")
            self.assertIsNone(actual["indexes"][failed]["follow_through"])
            self.assertEqual(actual["indexes"][active]["follow_through"], bars[-2].date)
        premature = replace(bars[-3], low=84)
        unchanged_volume = replace(bars[-2], volume=bars[-3].volume)
        for before, candidate in ((premature, bars[-2]), (bars[-3], unchanged_volume)):
            history = History([*bars[:-3], before, candidate])
            actual = outlook(dict.fromkeys(("SPY", "QQQ"), history), {}, [], risk)
            self.assertEqual(actual["regime"], "Correction")
            self.assertIsNone(actual["indexes"]["SPY"]["follow_through"])
        indexes = {"SPY": History([*bars[:-3], unchanged_volume]),
                   "QQQ": History([*bars[:-3], premature, bars[-2]])}
        self.assertEqual(outlook(indexes, {}, [], risk)["regime"], "Correction")

    def test_follow_through_can_clear_into_confirmed_uptrend(self):
        prices = [(90 + i * .1, 10) for i in range(253)]
        price = prices[-1][0]
        for i in range(5):
            price *= .997
            prices.append((price, 11 + i))
        prices.extend([(price * 1.002, 10), (price * 1.005, 10), (price * 1.01, 10),
                       (price * 1.08, 20)])
        bars = [Bar((date(2023, 1, 1) + timedelta(days=i)).isoformat(), c, c, c - .5, c, v)
                for i, (c, v) in enumerate(prices)]
        _, _, risk = inputs({})
        before, after = (History(bars[:stop]) for stop in (-1, None))
        self.assertEqual(outlook(dict.fromkeys(("SPY", "QQQ"), before), {"NVDA": before}, [], risk)["regime"],
                         "Correction")
        recovered = outlook(dict.fromkeys(("SPY", "QQQ"), after), {"NVDA": after}, [], risk)
        self.assertEqual(recovered["regime"], "Confirmed Uptrend")
        self.assertEqual(recovered["indexes"]["SPY"]["follow_through"], bars[-1].date)

    def test_r1_outlook_explains_which_index_triggered_distribution_gate(self):
        indexes = {s: History(self.data.bars[s]) for s in ("SPY", "QQQ")}
        universe = {"NVDA": History(self.data.bars["NVDA"])}
        _, _, risk = inputs({})
        healthy = dict(index_state(indexes["SPY"]), below50=False, below200=False, trend=True, distribution=[])
        with patch("desk.index_state", side_effect=[healthy, dict(healthy, distribution=list(range(4)))]):
            result = outlook(indexes, universe, [], risk)
        self.assertEqual(result["regime"], "Uptrend Under Pressure")
        self.assertIn("QQQ had 4 selling days in the last 25 sessions.", result["drivers"])

    def test_r1_correction_allows_kell_reversal_but_not_wedge_pop_or_daily_ep_watch(self):
        histories = {"NVDA": History(self.data.bars["NVDA"])}
        equity, _, risk = inputs({})
        market = {"regime": "Correction", "ceiling": .20, "gate": None, "new_limit": 1, "risk": .0015}
        ep = make_signal("S3-EP", "daily EP", 100, 99, triggered=False, watch_only=True)
        wedge = make_signal("S4-KELL-CYCLE", "wedge pop", 100, 99, rule="S4.wedgepop")
        reversal = replace(wedge, reversal=True, rule="S4.revext")
        picks = [("NVDA", v, 3-i) for i, v in enumerate((ep, wedge, reversal))]
        rec, = plan({}, histories, picks, market, equity, risk)[0]
        self.assertEqual((rec["strategy"], rec["rule"]), ("S4-KELL-CYCLE", "S4.revext"))


class MarketFreshnessTest(unittest.TestCase):
    def test_cutoff_follows_eastern_market_closes(self):
        for now, expected in (
                ("2026-11-25T15:59", "2026-11-24"), ("2026-11-25T16:00", "2026-11-25"),
                ("2026-11-26T20:00", "2026-11-25"), ("2026-11-27T12:59", "2026-11-25"),
                ("2026-11-27T13:00", "2026-11-27"), ("2026-11-28T20:00", "2026-11-27"),
                ("2026-11-29T20:00", "2026-11-27"), ("2026-11-30T09:30", "2026-11-27"),
                ("2026-04-03T20:00", "2026-04-02"), ("2025-01-09T20:00", "2025-01-08"),
                ("2021-12-31T20:00", "2021-12-31"), ("2026-07-03T21:00", "2026-07-02"),
                ("2026-06-19T21:00", "2026-06-18"), ("2026-12-25T20:00", "2026-12-24")):
            with self.subTest(now=now):
                self.assertEqual(expected_session(datetime.fromisoformat(now).replace(tzinfo=ET)).isoformat(),
                                 expected)

    def test_cache_only_reused_when_current_and_rechecks_late_bars(self):
        complete = demo_market().bars
        lagging = {symbol: bars[:-1] for symbol, bars in complete.items()}
        close = datetime(2026, 4, 29, 16, 10, tzinfo=ET)
        with TemporaryDirectory() as tmp, patch("market_data.CACHE", Path(tmp) / "nasdaq.json"), (
                patch("market_data.datetime", wraps=datetime)) as clock, patch("market_data.fetch") as fetch:
            clock.now.return_value = close
            fetch.side_effect = lambda symbol, cutoff: lagging[symbol]
            first = load_market()
            self.assertEqual(sessions(first)[0], "2026-04-28")
            fetch.side_effect = lambda symbol, cutoff: complete[symbol]
            current = load_market()
            self.assertEqual(sessions(current)[0], "2026-04-29")
            self.assertEqual(fetch.call_args.args[1], close.date())
            fetch.reset_mock()
            self.assertEqual(load_market().source, "Nasdaq · cached")
            fetch.assert_not_called()

    def test_disjoint_indexes_fall_back_without_downloading_universe(self):
        bars = demo_market().bars
        qqq = [replace(b, date="2030" + b.date[4:]) for b in bars["QQQ"]]
        with TemporaryDirectory() as tmp, patch("market_data.CACHE", Path(tmp) / "nasdaq.json"), (
                patch("market_data.fetch", side_effect=lambda symbol, cutoff:
                      {"SPY": bars["SPY"], "QQQ": qqq}[symbol])) as fetch:
            self.assertTrue(load_market().sample)
            self.assertEqual(fetch.call_count, 2)


class DemoHTTPTest(unittest.TestCase):
    def test_market_report_rejects_demo_after_refresh_changes_data_source(self):
        fallback = demo_market("Nasdaq unavailable. Demo prices and signals are fictional.")
        nasdaq = MarketData(fallback.bars, "Nasdaq · daily", "Fetched just now.")
        with patch("app.load_market", side_effect=[nasdaq, fallback]), DeskServer(("127.0.0.1", 0), False) as server:
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            base = f"http://127.0.0.1:{server.server_port}"
            try:
                with urlopen(base + "/api/config", timeout=3) as response:
                    first_tab = json.load(response)
                self.assertFalse(first_tab["sample"])
                self.assertEqual(first_tab["source"], nasdaq.source)
                raw = json.dumps({"date": first_tab["dates"][0]}).encode()

                def post(mode=""):
                    req = Request(base + "/api/report" + mode, raw, {"Content-Type": "application/json"})
                    with urlopen(req, timeout=3) as response:
                        return json.load(response)

                live_report = post()
                self.assertEqual(live_report["source"], first_tab["source"])
                self.assertEqual(live_report["detail"], first_tab["detail"])
                self.assertFalse(live_report["sample"])
                server.loaded_at -= 900
                server.market(False, refresh=True)
                server.pending.result(timeout=3)
                with urlopen(base + "/api/config", timeout=3) as response:
                    self.assertTrue(json.load(response)["sample"])

                with self.assertRaises(HTTPError) as caught:
                    post()
                self.assertEqual(caught.exception.code, 409)
                self.assertIn("Market data is unavailable", json.load(caught.exception)["error"])

                report = post("?mode=demo")
                self.assertEqual(report["date"], first_tab["dates"][0])
                self.assertTrue(report["sample"])
                self.assertEqual(report["source"], fallback.source)
                self.assertIn("fictional", report["detail"])
            finally:
                server.shutdown()
                server.loader.shutdown()
                thread.join()

    def test_slow_start_falls_back_and_recovers_without_mixing_reports(self):
        provider_ready = Event()
        nasdaq = MarketData(demo_market().bars, "Nasdaq · daily", "Fetched just now.")

        def load():
            provider_ready.wait(timeout=8)
            return nasdaq

        with patch("app.load_market", side_effect=load) as loader, DeskServer(("127.0.0.1", 0), False) as server:
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            base = f"http://127.0.0.1:{server.server_port}"
            try:
                start = monotonic()
                with urlopen(base + "/api/config", timeout=4) as response:
                    preview = json.load(response)
                self.assertLess(monotonic() - start, 4)
                self.assertTrue(preview["sample"])
                self.assertIn("still loading", preview["detail"])
                provider_ready.set()
                server.pending.result(timeout=3)
                with urlopen(base + "/api/config", timeout=3) as response:
                    self.assertFalse(json.load(response)["sample"])
                raw = json.dumps({"date": preview["dates"][1]}).encode()
                headers = {"Content-Type": "application/json"}
                with urlopen(Request(base + "/api/report?mode=demo", raw, headers), timeout=3) as response:
                    report = json.load(response)
                self.assertTrue(report["sample"])
                self.assertIn(preview["dates"][1], report["detail"])
                loader.assert_called_once()
            finally:
                provider_ready.set()
                server.shutdown()
                server.loader.shutdown()
                thread.join()

    def test_incomplete_request_body_times_out(self):
        with patch.object(Handler, "timeout", .05), DeskServer(("127.0.0.1", 0), True) as server:
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                with socket.create_connection(server.server_address, timeout=2) as client:
                    client.sendall(b"POST /api/report HTTP/1.1\r\nHost: localhost\r\n"
                                   b"Content-Type: application/json\r\nContent-Length: 25\r\n\r\n{")
                    self.assertEqual(client.recv(1), b"")
            finally:
                server.shutdown()
                server.loader.shutdown()
                thread.join()

    def test_page_config_report_and_input_error(self):
        with DeskServer(("127.0.0.1", 0), True) as server:
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            base = f"http://127.0.0.1:{server.server_port}"
            try:
                with urlopen(base, timeout=3) as response:
                    self.assertIn(b"Daily trading desk", response.read())
                with urlopen(base + "/api/config", timeout=3) as response:
                    config = json.load(response)
                self.assertTrue(config["sample"])
                raw = {"date": config["dates"][0], "portfolio": config["example"]}

                def post():
                    req = Request(base + "/api/report", json.dumps(raw).encode(),
                                  {"Content-Type": "application/json"})
                    with urlopen(req, timeout=3) as response:
                        return json.load(response)

                self.assertEqual({r["action"] for r in post()["positions"]}, {"BUY", "HOLD", "TRIM", "EXIT"})
                raw["date"] = "2099-01-01"
                with self.assertRaises(HTTPError) as caught:
                    post()
                self.assertEqual(caught.exception.code, 400)
                self.assertIn("not available", json.load(caught.exception)["error"])
            finally:
                server.shutdown()
                server.loader.shutdown()
                thread.join()


class PortfolioUITest(unittest.TestCase):
    @unittest.skipUnless(which("node"), "Node.js is required to run the UI regression test")
    def test_automatic_demo_requires_opt_in_to_apply_portfolio(self):
        script = Path(__file__).with_name("test_ui.js")
        result = subprocess.run(["node", str(script)], capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()

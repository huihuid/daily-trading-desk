"""Replay close-confirmed desk rules on historical daily bars."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
import json
from pathlib import Path
from statistics import mean

from desk import Holding, entry_plan, outlook, plan, session_inputs
from market_data import ET, INDEXES, SECTOR, MarketData, expected_session, fetch
from strategies import RULES


INITIAL = 100_000
SLIPPAGE = .002
SPY_CORE_WEIGHT = .80
S5_WEIGHT = .20
S5_OVERLAY = "S5-PULLBACK-RECLAIM"
ARTIFACT = Path(__file__).with_name("backtest_results.json")
NOT_TESTED = {
    "S3-EP": "Daily gaps are watch-only; needs catalyst, early volume and opening-range data.",
    "S6-INTRADAY-SQUEEZE": "Needs intraday pattern, volume and execution data.",
    "S7-LASTHOUR-ACCUM": "Daily accumulation is watch-only; needs final-hour confirmation.",
    "S9-CANSLIM-LEADER": "Needs point-in-time quarterly EPS and sales growth.",
    "S9b-TQQQ-REGIME": "The optional leveraged overlay is disabled in the desk.",
    "S10-BEST-POSITION": "Needs point-in-time fundamentals and a qualitative thesis.",
    "S12-PARABOLIC-SHORT": "Needs intraday reversal execution and borrow data; shorts are disabled.",
}


def scoring_window(data, cutoff):
    sessions = [b.date for b in data.bars.get("SPY", ()) if b.date <= cutoff.isoformat()]
    if not sessions or (cutoff - date.fromisoformat(sessions[-1])).days > 4:
        raise ValueError("Nasdaq did not return recent SPY history.")
    last = date.fromisoformat(sessions[-1])
    anniversary = last.replace(year=last.year - 5, day=28 if last.month == 2 and last.day == 29 else last.day)
    first = next(i for i, day in enumerate(sessions) if day >= anniversary.isoformat())
    if (first < 253 or len(sessions) - first < 1200
            or (date.fromisoformat(sessions[first]) - anniversary).days > 4):
        raise ValueError("Nasdaq did not return five years of SPY bars plus scanner warm-up.")
    if not set(sessions[first - 253:]).issubset(b.date for b in data.bars.get("QQQ", ())):
        raise ValueError("Nasdaq QQQ history has missing index sessions in the replay or warm-up.")
    return sessions[first - 1], sessions[first:]


def fetch_history(cutoff):
    start = cutoff - timedelta(days=6 * 366 + 35)
    symbols = INDEXES + tuple(SECTOR)
    with ThreadPoolExecutor(max_workers=12) as pool:
        rows = pool.map(lambda s: fetch(s, cutoff, start=start, limit=1700), symbols)
        bars = {s: b for s, b in zip(symbols, rows) if b}
    if sum(s in bars for s in SECTOR) < len(SECTOR) // 2:
        raise ValueError("Nasdaq returned bars for fewer than half of the configured equities.")
    return MarketData(bars, "Nasdaq historical daily OHLCV", "Fixed desk watchlist.")


def summarize(curve, days, trades=None):
    peak = curve[0]
    drawdown = 0
    for equity in curve:
        peak = max(peak, equity)
        drawdown = max(drawdown, 1 - equity / peak)
    growth = curve[-1] / curve[0]
    years = (date.fromisoformat(days[-1]) - date.fromisoformat(days[0])).days / 365.2425
    return {
        "total_return": growth - 1, "annualized_return": growth ** (1 / years) - 1,
        "max_drawdown": drawdown,
        "trades": len(trades) if trades is not None else None,
        "win_rate": sum(pnl > 0 for pnl, _ in trades) / len(trades) if trades else None,
        "expectancy": mean(pnl / cost for pnl, cost in trades) if trades else None,
    }


@dataclass
class Trade:
    holding: Holding
    cost: float
    proceeds: float = 0


class Replay:
    def __init__(self, capital=INITIAL):
        self.cash = self.peak = self.month_start = capital
        self.curve = [capital]
        self.positions = {}
        self.trades = []
        self.marks = {}
        self.pending = None
        self.month = self.month_lock_date = self.fifth_loss = None
        self.losses = self.deep_count = 0
        self.deep_loss = 0
        self.deep_drawdown = False
        self.pilot = True
        self.cycle_start = capital

    def sell(self, symbol, step, shares, price, stop, *, trimmed=False):
        trade = self.positions[symbol]
        proceeds = shares * price * (1 - SLIPPAGE)
        trade.proceeds += proceeds
        self.cash += proceeds
        holding = trade.holding
        remaining = holding.shares - shares
        if remaining:
            trade.holding = replace(holding, shares=remaining, stop=stop,
                                    trimmed=holding.trimmed or trimmed)
            return
        del self.positions[symbol]
        pnl = trade.proceeds - trade.cost
        self.trades.append((pnl, trade.cost))
        self.losses = self.losses + 1 if pnl < 0 else 0
        if self.losses == 5:
            self.fifth_loss = step
        if self.deep_drawdown:
            self.deep_count += 1
            self.deep_loss += max(0, -pnl)

    def execute(self, day, step, bars):
        if day[:7] != self.month:
            self.month, self.month_start = day[:7], self.curve[-1]
            self.month_lock_date = None
        reductions = self.pending[-1] if self.pending else {}
        available_cash = self.cash
        for symbol, trade in list(self.positions.items()):
            bar = bars.get(symbol)
            if bar is None:
                continue
            h = trade.holding
            if bar.open <= h.stop:
                self.sell(symbol, step, h.shares, bar.open, h.stop)
            elif symbol in reductions:
                row = reductions[symbol]
                # If the replacement stop is already breached, exit at the open.
                shares = h.shares if bar.open <= row["stop"] else -row["change"]
                self.sell(symbol, step, shares, bar.open, row["stop"], trimmed=row["strategy_trim"])
        buys = []
        if self.pending:
            histories, picks, market, risk, _ = self.pending
            if not self.positions and not self.pilot:
                self.pilot = True
                market = {**market, "risk": market["risk"] * .5,
                          "multiplier": market["multiplier"] * .5}
            holdings = {s: t.holding for s, t in self.positions.items()}
            prices = {s: bars[s].open for s in holdings if s in bars}
            equity = self.cash + sum(h.shares * prices[s] for s, h in holdings.items() if s in prices)
            repriced = []
            for symbol, signal, score in picks:
                if symbol not in bars:
                    continue
                opening = bars[symbol].open
                entry = opening * (1 + SLIPPAGE)
                if not signal.stop < opening <= entry < signal.target:
                    continue
                repriced.append((symbol, replace(signal, entry=entry), score))
            buys = entry_plan(holdings, histories, repriced, market, equity, risk,
                              prices=prices, cash=available_cash)
        for row in buys:
            s, price, shares = row["symbol"], row["price"], row["target"]
            if not self.positions:
                self.cycle_start = self.cash
                self.pilot = True
            cost = price * shares
            self.cash -= cost
            holding = Holding(s, shares, price, row["stop"], row["stop"], row["strategy"], day, False)
            self.positions[s] = Trade(holding, cost)
        for symbol, trade in list(self.positions.items()):
            h = trade.holding
            if symbol in bars and bars[symbol].low <= h.stop:
                self.sell(symbol, step, h.shares, h.stop, h.stop)
        self.marks.update({s: b.close for s, b in bars.items()})

    def close(self, day, step, inputs, strategy, *, final=False, warmup=False):
        if final:
            for symbol, trade in list(self.positions.items()):
                h = trade.holding
                self.sell(symbol, step, h.shares, self.marks[symbol], h.stop)
        equity = self.cash + sum(t.holding.shares * self.marks[s] for s, t in self.positions.items())
        if not warmup:
            self.curve.append(equity)
        self.peak = max(self.peak, equity)
        drawdown = 1 - equity / self.peak
        if drawdown >= .12 - 1e-10:
            if not self.deep_drawdown or self.deep_count >= 5:
                self.deep_drawdown = True
                self.deep_count = self.deep_loss = 0
        else:
            self.deep_drawdown = False
            self.deep_count = self.deep_loss = 0
        month_loss = 1 - equity / self.month_start
        if not self.month_lock_date and month_loss >= .05 - 1e-10:
            self.month_lock_date = day
        if final or inputs is None:
            self.pending = None
            return
        indexes, histories, universe, picks = inputs
        risk = {"pilot": self.pilot, "drawdown": drawdown,
                "month_loss": month_loss, "losses": self.losses,
                "cooldown": step - self.fifth_loss if self.fifth_loss is not None else 0,
                "risk_used": self.deep_loss / equity, "month_lock_date": self.month_lock_date}
        market = outlook(indexes, universe, picks, risk)
        if self.positions and self.pilot and equity - self.cycle_start >= equity * market["base_risk"]:
            self.pilot = risk["pilot"] = False
            market = outlook(indexes, universe, picks, risk)
        elif not self.positions and not self.pilot:
            self.pilot = risk["pilot"] = True
            market = outlook(indexes, universe, picks, risk)
        self.month_lock_date = market["month_lock_date"]
        candidates = [p for p in picks if p[1].strategy == strategy]
        holdings = {s: t.holding for s, t in self.positions.items()}
        rows, _, _ = plan(holdings, histories, candidates, market, equity, risk)
        selected = {row["symbol"] for row in rows if row["action"] == "BUY"}
        reductions = {row["symbol"]: row for row in rows if row["change"] < 0}
        self.pending = histories, [p for p in candidates if p[0] in selected], market, risk, reductions


def run(data, cutoff):
    warmup, spy_days = scoring_window(data, cutoff)
    books = {s: Replay() for s in RULES if s not in NOT_TESTED}
    overlay = Replay(INITIAL * S5_WEIGHT)
    by_date = {s: {b.date: b for b in rows} for s, rows in data.bars.items()}
    days = sorted({day for symbol, bars in by_date.items() if symbol in INDEXES or symbol in SECTOR
                   for day in bars if spy_days[0] <= day <= spy_days[-1]})
    missing_index_sessions = [day for day in days if any(day not in by_date[s] for s in INDEXES)]
    missing = set(missing_index_sessions)
    minimum_eligible = len(SECTOR)
    eligible_days = 0
    correction_sessions = 0
    for i, day in enumerate([warmup, *days]):
        bars = {s: b[day] for s, b in by_date.items() if day in b}
        inputs = None if day in missing else session_inputs(data, day)
        if i and inputs is not None:
            minimum_eligible = min(minimum_eligible, len(inputs[2]))
            eligible_days += len(inputs[2]) >= len(SECTOR) // 2
        if i and overlay.pending and overlay.pending[2]["regime"] == "Correction":
            correction_sessions += 1
        for strategy, book in (*books.items(), (S5_OVERLAY, overlay)):
            if i:
                book.execute(day, i, bars)
            book.close(day, i, inputs, strategy, final=day == days[-1], warmup=not i)
    if not eligible_days:
        raise ValueError("No replay sessions had enough eligible symbols to open trades.")
    spy = by_date["SPY"]
    shares = INITIAL / (spy[days[0]].open * (1 + SLIPPAGE))
    curve = [INITIAL]
    for day in days:
        curve.append(shares * spy[day].close if day in spy else curve[-1])
    curve[-1] *= 1 - SLIPPAGE
    benchmark = summarize(curve, days)
    core_overlay = summarize([spy * SPY_CORE_WEIGHT + sleeve for spy, sleeve in zip(curve, overlay.curve)],
                             days, overlay.trades)
    core_overlay.update({"vs_spy": core_overlay["total_return"] - benchmark["total_return"],
                         "spy_weight": SPY_CORE_WEIGHT, "s5_weight": S5_WEIGHT})
    rows = []
    for strategy, (name, *_rest) in RULES.items():
        row = {"id": strategy, "name": name}
        if strategy in NOT_TESTED:
            row["reason"] = NOT_TESTED[strategy]
        else:
            book = books[strategy]
            row.update(summarize(book.curve, days, book.trades))
            row["vs_spy"] = row["total_return"] - benchmark["total_return"]
        rows.append(row)
    return {"start": days[0], "end": days[-1], "sessions": len(days), "source": data.source,
            "configured": len(SECTOR), "missing_symbols": sorted(set(SECTOR) - set(data.bars)),
            "missing_index_sessions": missing_index_sessions,
            "minimum_eligible": minimum_eligible, "eligible_days": eligible_days,
            "correction_sessions": correction_sessions,
            "initial_equity": INITIAL, "slippage": SLIPPAGE, "benchmark": benchmark,
            "core_overlay": core_overlay, "strategies": rows}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--through", type=date.fromisoformat,
                        default=expected_session(datetime.now(ET)))
    options = parser.parse_args()
    try:
        result = run(fetch_history(options.through), options.through)
    except ValueError as exc:
        parser.exit(1, f"Backtest not generated: {exc}\n")
    ARTIFACT.write_text(json.dumps(result, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    print(f"Wrote {ARTIFACT.name}: {result['start']} to {result['end']} ({result['sessions']} sessions)")


if __name__ == "__main__":
    main()

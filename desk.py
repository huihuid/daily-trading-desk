"""As-of market reports and a cash-constrained research portfolio plan."""

from bisect import bisect_right
from dataclasses import dataclass, asdict
from datetime import date
from decimal import Decimal
from functools import lru_cache
from math import ceil, isfinite

from market_data import INDEXES, SECTOR
from strategies import History, RULES, scan


@dataclass(frozen=True)
class Holding:
    symbol: str
    shares: int
    entry: float
    initial_stop: float
    stop: float
    strategy: str
    opened: str
    trimmed: bool


def valid_number(value, low, high, name):
    if isinstance(value, bool):
        raise ValueError(f"{name} must be a number.")
    try:
        n = float(value)
    except (TypeError, ValueError):
        raise ValueError(f"{name} must be a number.") from None
    if not isfinite(n) or not low <= n <= high:
        raise ValueError(f"{name} must be between {low:g} and {high:g}.")
    return n


def inputs(raw):
    if not isinstance(raw, dict):
        raise ValueError("Portfolio must be an object.")
    equity = valid_number(raw.get("equity", 100_000), 1, 1e10, "Account equity")
    peak = valid_number(raw.get("peak") or equity, equity, 1e10, "Peak equity")
    month_start = valid_number(raw.get("month_start") or equity, 1, 1e10, "Month-start equity")
    losses = valid_number(raw.get("losses") or 0, 0, 1000, "Consecutive losses")
    cooldown = valid_number(raw.get("cooldown") or 0, 0, 1000, "Sessions since fifth loss")
    risk_used = decimal(valid_number(raw.get("risk_used") or 0, 0, 100, "Five-trade loss used (%)")) / 100
    month_lock_date = raw.get("month_lock_date")
    if month_lock_date is not None:
        try:
            month_lock_date = date.fromisoformat(month_lock_date).isoformat()
        except (TypeError, ValueError):
            raise ValueError("Monthly loss lock requires a valid date.") from None
    portfolio = raw.get("holdings", [])
    if not isinstance(portfolio, list) or len(portfolio) > 25:
        raise ValueError("Enter at most 25 holdings.")
    result = {}
    for row in portfolio:
        if not isinstance(row, dict):
            raise ValueError("Invalid holding.")
        symbol = str(row.get("symbol", "")).strip().upper()
        if symbol not in SECTOR or symbol in result:
            raise ValueError(f"{symbol or 'Blank ticker'}: use a unique ticker from the desk universe.")
        shares = valid_number(row.get("shares"), 1, 1e8, f"{symbol} shares")
        if not shares.is_integer():
            raise ValueError(f"{symbol}: enter whole shares.")
        entry = valid_number(row.get("entry"), .01, 1e6, f"{symbol} entry")
        initial = valid_number(row.get("initial_stop"), .001, entry, f"{symbol} initial stop")
        if initial >= entry:
            raise ValueError(f"{symbol}: initial stop must be below entry.")
        stop = valid_number(row.get("stop") or initial, initial, 1e6, f"{symbol} active stop")
        strategy = row.get("strategy")
        if not isinstance(strategy, str) or strategy not in RULES:
            raise ValueError(f"{symbol}: choose an entry strategy.")
        try:
            opened = date.fromisoformat(row.get("opened", "")).isoformat()
        except (TypeError, ValueError):
            raise ValueError(f"{symbol}: enter a valid entry date.") from None
        result[symbol] = Holding(symbol, int(shares), entry, initial, stop, strategy, opened,
                                 bool(row.get("trimmed")))
    return equity, result, {
        "pilot": bool(raw.get("pilot", True)), "drawdown": 1 - equity / peak,
        "month_loss": 1 - equity / month_start, "losses": losses, "cooldown": cooldown,
        "risk_used": risk_used, "month_lock_date": month_lock_date,
    }


@lru_cache(maxsize=len(INDEXES))
def index_timeline(h):
    active = []
    timeline = {}
    for i, (prev, bar) in enumerate(zip(h.bars, h.bars[1:]), 1):
        active = [(j, day, close) for j, day, close in active
                  if i - j < 25 and bar.close < close * 1.05]
        if bar.close <= prev.close * .998 and bar.volume > prev.volume:
            active.append((i, bar.date, bar.close))
        if i >= 199:
            timeline[bar.date] = (
                i, prev, bar, tuple(day for _, day, _ in active),
                bar.close < sum(h.closes[i-49:i+1]) / 50,
                bar.close < sum(h.closes[i-199:i+1]) / 200,
            )
    return timeline


def correction_flags(rows):
    flags = {s for s, (_, _, _, _, _, below200) in rows.items() if below200}
    if all(row[4] for row in rows.values()):
        flags.add("below50")
    flags.update((s, "distribution") for s, row in rows.items() if len(row[3]) >= 5)
    return flags


@lru_cache(maxsize=1)
def correction_cycle(histories):
    timelines = {s: index_timeline(h) for s, h in histories}
    previous = set()
    lows, starts = {}, {}
    correction, recoveries = False, {}
    for day in sorted({day for timeline in timelines.values() for day in timeline}):
        rows = {s: timeline[day] for s, timeline in timelines.items() if day in timeline}
        for s, (_, _, bar, _, _, _) in rows.items():
            if s in recoveries and bar.low < recoveries[s][1]:
                del recoveries[s]
        if len(rows) != len(timelines):
            if correction:
                for s, (_, _, bar, _, _, _) in rows.items():
                    if bar.low < lows[s]:
                        lows[s] = bar.low
                        starts.pop(s, None)
            continue
        flags = correction_flags(rows)
        new_selling = any((s, "distribution") in flags and row[3][-1] == day for s, row in rows.items())
        if not correction and flags and (not recoveries or flags - previous or new_selling):
            correction = True
            recoveries.clear()
            lows = {s: row[2].low for s, row in rows.items()}
            starts = {}
        elif correction:
            for s, (i, prev, bar, _, _, _) in rows.items():
                if bar.low < lows[s]:
                    lows[s] = bar.low
                    starts.pop(s, None)
                elif s not in starts and bar.close > prev.close:
                    starts[s] = i
                elif (s in starts and i - starts[s] >= 3
                      and bar.close >= prev.close * 1.0125 and bar.volume > prev.volume):
                    recoveries[s] = day, lows[s]
        if recoveries or not flags:
            correction = False
        previous = flags
    return recoveries


def index_state(h):
    distribution = list(index_timeline(h)[h.last.date][3])
    return {
        "close": h.c, "sma21": h.sma(21), "sma50": h.sma(50), "sma200": h.sma(200),
        "slope50": h.sma(50) > h.sma(50, -5), "distribution": distribution,
        "follow_through": None,
        "trend": all(h.c > h.sma(n) for n in (21, 50, 200)) and h.sma(50) > h.sma(50, -5),
        "below50": h.c < h.sma(50), "below200": h.c < h.sma(200),
        "series": h.closes[-32:], "date": h.last.date,
    }


def outlook(indexes, universe, picks, risk):
    states = {s: index_state(h) for s, h in indexes.items()}
    recoveries = correction_cycle(tuple(indexes.items()))
    width = len(universe)
    breadth = sum(h.c > h.sma(50) for h in universe.values()) / width if width else 0
    highs = sum(h.last.high >= h.interval(252)[0] for h in universe.values())
    lows = sum(h.last.low <= h.interval(252)[1] for h in universe.values())
    setups = len({symbol for symbol, signal, _ in picks if signal.triggered and not signal.watch_only})
    distribution_index = max(states, key=lambda s: len(states[s]["distribution"]))
    maximum_distribution = len(states[distribution_index]["distribution"])
    correction = []
    below_200 = [symbol for symbol, state in states.items() if state["below200"]]
    if all(s["below50"] for s in states.values()):
        correction.append("Both indexes closed below their 50-session average.")
    if below_200:
        correction.append(f'{", ".join(below_200)} closed below the 200-session average.')
    if maximum_distribution >= 5:
        correction.append(f"{distribution_index} had {maximum_distribution} selling days in the last 25 sessions (5 or more flags a correction).")
    pressure = []
    if maximum_distribution >= 4:
        pressure.append(f"{distribution_index} had {maximum_distribution} selling days in the last 25 sessions.")
    if breadth < .50:
        pressure.append("Fewer than half of eligible stocks closed above their 50-session average.")
    if not all(s["trend"] for s in states.values()):
        pressure.append("At least one index did not pass the trend check.")
    for symbol, (day, _) in recoveries.items():
        states[symbol]["follow_through"] = day
    if recoveries:
        correction = []
    if correction:
        regime, ceiling, count, budget = "Correction", .20, 1, .0015
        drivers = correction
        summary = "Protect capital: only qualified Kell reversals can become new buy plans."
    elif pressure:
        regime, ceiling, count, budget = "Uptrend Under Pressure", .40, 1, .0025
        drivers = pressure
        summary = "Stay selective: the desk lowers the exposure ceiling and allows at most one new buy plan."
    else:
        regime = "Confirmed Uptrend"
        drivers = ["Both indexes passed the trend check with fewer than 4 selling days each.",
                   "At least half of eligible stocks closed above their 50-session average."]
        if setups < 3:
            ceiling, count, budget = .60, 2, .0035
            drivers.append(f"Only {setups} stocks triggered; fewer than 3 keeps the exposure ceiling lower.")
            summary = "The trend is supportive, but relatively few stocks offered an entry signal."
        else:
            ceiling, count, budget = 1, 3, .005
            drivers.append(f"{setups} stocks triggered, meeting the threshold of 3.")
            summary = "The trend and number of entry signals support the desk’s highest exposure ceiling."
    drivers[:0] = [f"{symbol} confirmed a rally on {day}, ending the prior correction."
                   for symbol, (day, _) in recoveries.items()]
    multiplier, gate, notes = 1, None, []
    if len(universe) < len(SECTOR) // 2:
        gate = "R1: fewer than half of the configured symbols meet the history and liquidity filters."
    if risk["pilot"]:
        multiplier *= .5
        notes.append("Pilot mode halves per-trade risk.")
    if risk["drawdown"] >= .12 - 1e-10:
        multiplier *= .25
        notes.append("≥12% drawdown: quarter risk and cap the next five trades at 5% combined loss.")
        if risk["risk_used"] >= Decimal(".05"):
            gate = "R2: the five-trade drawdown loss budget is exhausted."
    elif risk["drawdown"] >= .08 - 1e-10:
        multiplier *= .5
        notes.append("≥8% drawdown: halve per-trade risk.")
    if risk["losses"] >= 5 and risk["cooldown"] < 2:
        gate = "R2: pause new entries for two sessions after five consecutive losses."
    day = indexes["SPY"].last.date
    month_lock_date = risk["month_lock_date"]
    if not month_lock_date or month_lock_date[:7] != day[:7] or month_lock_date > day:
        month_lock_date = day if risk["month_loss"] >= .05 - 1e-10 else None
    if month_lock_date:
        gate = f"R2: monthly loss reached 5% on {month_lock_date}; pause new entries for the rest of the month."
    return {"regime": regime, "ceiling": ceiling, "new_limit": count, "base_risk": budget,
            "risk": budget * multiplier, "multiplier": multiplier, "summary": summary, "drivers": drivers,
            "indexes": states, "breadth": breadth, "highs": highs, "lows": lows, "setups": setups,
            "coverage": width, "configured": len(SECTOR), "gate": gate, "notes": notes,
            "month_lock_date": month_lock_date}


def holding_action(holding, h, market):
    s = holding.strategy
    if h is None:
        return ("REVIEW", holding.shares, holding.stop,
                "Quote or history missing for this session. No action inferred.", None)
    day, entry, stop = h.last, holding.entry, holding.stop
    r = entry - holding.initial_stop
    gain = (h.c - entry) / r
    age = sum(b.date > holding.opened for b in h.bars)
    prefix = s.split("-")[0]
    partial_day = {"S2": 3, "S3": 5}.get(prefix)
    partial_due = (partial_day is not None and age >= partial_day) or (prefix == "S3" and gain >= 3)
    if day.date > holding.opened and day.low <= stop:
        reason = f"Low {day.low:.2f} reached active stop {stop:.2f}."
        if day.open < stop:
            reason += f" Open gapped below the stop to {day.open:.2f}; stop price was not assured."
        return "EXIT", 0, stop, reason, "R4.stop"
    if day.date == holding.opened and day.close <= stop:
        return ("EXIT", 0, stop, f"Entry-session close {day.close:.2f} reached or fell below active stop {stop:.2f}.",
                "R4.stop")
    trail = {
        "S1": (h.sma(50), "SMA50", True), "S2": (h.sma(10), "SMA10", True),
        "S3": (h.sma(20), "SMA20", True), "S4": (h.ema(20), "EMA20", day.low < h.bars[-2].low),
        "S5": (h.ema(21), "EMA21", True), "S7": (0, "", False),
        "S8": (h.sma(50), "SMA50", True),
        "S9": (h.sma(50), "SMA50", day.volume >= h.adv(50)),
        "S11": (0, "", False),
    }.get(prefix)
    if prefix == "S10" and (sma30w := h.weekly_sma(30)) is not None:
        trail = sma30w, "30-week SMA", True
    if partial_day is not None and not (holding.trimmed or (partial_due and holding.shares < 2)):
        trail = None
    if prefix == "S7":
        exact_entry = decimal(entry)
        target_price = exact_entry + 3 * (exact_entry - decimal(holding.initial_stop))
        observed_price = decimal(day.high if age else day.close)
        if observed_price >= target_price:
            observation = "session high" if age else "entry-session close"
            return "EXIT", 0, stop, f"S7.target: {observation} reached the 3R target.", "S7.target"
        if age >= 20:
            return "EXIT", 0, stop, "S7.time: 20-session time stop reached.", "S7.time"
    if prefix == "S9b" and market["regime"] != "Confirmed Uptrend":
        return "EXIT", 0, stop, "S9b: exit on a market regime downgrade.", "S9b.exit"
    if prefix == "S9":
        current_week = h.weekly_sma(10)
        prior_week = h.weekly_sma(10, -1)
        if current_week and prior_week and h.c < current_week and h.closes[-2] < prior_week:
            return "EXIT", 0, stop, "S9.exit: two closes below the 10-week SMA.", "S9.exit"
    if trail and h.c < trail[0] and trail[2]:
        return ("EXIT", 0, stop, f"{prefix}.exit: close {h.c:.2f} below {trail[1]} {trail[0]:.2f}; exit condition met.",
                f"{prefix}.exit")
    if market["regime"] == "Correction" and gain < 1:
        return "EXIT", 0, stop, f"R4: correction and position below +1R ({gain:+.1f}R).", "R4.correction"
    if prefix in {"S6", "S12"}:
        return ("REVIEW", holding.shares, stop,
                "Intraday management is unavailable; review the position manually.", None)
    fraction, reason, rule = 0, "", f"{prefix}.exit"
    if not holding.trimmed:
        if prefix == "S1" and gain >= 3:
            fraction, reason = .5, "S1.exit: scale out half at 3R."
        if partial_due:
            trigger = "3R" if prefix == "S3" and gain >= 3 else f"day {partial_day}"
            fraction, reason = 1/3, f"{prefix}.exit: {trigger} partial."
            if gain > 0 and stop < entry:
                reason += " Move remaining stop to breakeven."
        if prefix == "S4" and (sma10w := h.weekly_sma(10)) and h.c / h.sma(10) - 1 >= 2 * h.adr() and h.c >= 1.2 * sma10w:
            fraction, reason, rule = 1/3, "S4.trim: extended above both SMA10 and the 10-week SMA.", "S4.trim"
        if prefix == "S5" and gain >= 3:
            fraction, reason = 1/3, "S5.exit: take a partial at 3R."
        if prefix == "S8":
            threshold = entry * 1.15
            if h.c >= entry * 1.2 or (h.c < h.sma(10) and (h.c >= threshold or any(
                    b.high >= threshold for b in h.bars[:-1] if b.date > holding.opened))):
                fraction, reason = .75, "S8.exit: reduce to a runner after the gain/MA threshold."
        if prefix == "S9" and gain >= 2:
            fraction, reason = 1/3, "S9.freeroll: take one third at 2R."
            if stop < entry:
                reason += " Move remaining stop to breakeven."
            rule = "S9.freeroll"
        elif prefix == "S9" and gain > 0 and h.c > h.interval(252)[0] and day.volume < h.adv(50):
            fraction, reason = 1/3, "S9: new high on below-average volume; reduce exposure."
    if fraction and holding.shares > 1:
        stop = max(stop, entry) if gain > 0 and prefix in {"S1", "S2", "S3", "S9"} else stop
        return "TRIM", max(1, holding.shares - ceil(holding.shares * fraction)), stop, reason, rule
    detail = f"{trail[1]} exit has not triggered; " if trail and trail[1] else ""
    return "HOLD", holding.shares, stop, f"{detail}active stop intact ({gain:+.1f}R).", "R4.hold"


def decimal(value):
    return Decimal(str(value))


def suggested_shares(equity, risk, entry, stop, room):
    if not 0 < stop < entry or not 0 < risk or room <= 0:
        return 0
    entry, stop, room = map(decimal, (entry, stop, room))
    return int(min(decimal(equity) * decimal(risk) // (entry - stop), room // entry))


def recommendation(symbol, strategy, action, held, target, price, stop, equity, reason, rule):
    return {"symbol": symbol, "strategy": strategy, "rule": rule, "action": action, "held": held, "target": target,
            "change": target - held, "price": price, "stop": stop,
            "weight": target * price / equity if price else None,
            "risk_dollars": float(target * max(0, decimal(price) - decimal(stop))) if price else None,
            "reason": reason}


def plan(holdings, histories, picks, market, equity, risk):
    recommendations, holdings_value, remaining = [], 0, 0
    account = decimal(equity)
    name_cap, group_cap = account * Decimal(".20"), account * Decimal(".40")
    missing = False
    for symbol, holding in holdings.items():
        h = histories.get(symbol)
        action, target, stop, why, rule = holding_action(holding, h, market)
        price = h.c if h else 0
        missing |= h is None
        value = decimal(price) * holding.shares
        holdings_value += value
        remaining += decimal(price) * target
        row = recommendation(symbol, holding.strategy, action, holding.shares, target,
                             price, stop, equity, why, rule)
        row["active_stop"] = holding.stop
        row["strategy_trim"] = action == "TRIM"
        recommendations.append(row)
    ceiling_value = account * decimal(market["ceiling"])
    if remaining > ceiling_value:
        weakest = sorted((r for r in recommendations if r["action"] in ("HOLD", "TRIM")),
                         key=lambda r: (histories[r["symbol"]].rs, r["symbol"]))
        for r in weakest:
            excess = remaining - ceiling_value
            if excess <= 0:
                break
            price = decimal(r["price"])
            keep = max(0, r["target"] - ceil(excess / price))
            remaining -= (r["target"] - keep) * price
            market_reason = f'R4: reduce weaker holdings to the {market["ceiling"]:.0%} exposure ceiling.'
            if keep and r["action"] == "TRIM":
                market_reason = f'{r["reason"]} {market_reason}'
            r.update(recommendation(r["symbol"], r["strategy"], "TRIM" if keep else "EXIT", r["held"],
                                    keep, r["price"], r["stop"] if keep else r["active_stop"], equity,
                                    market_reason, "R4.exposure"))
    holdings_value_out = float(holdings_value)
    projected_groups = {}
    for r in recommendations:
        group = SECTOR[r["symbol"]]
        projected_groups[group] = projected_groups.get(group, 0) + decimal(r["price"]) * r["target"]
    for r in recommendations:
        if not r["target"] or not r["price"]:
            continue
        alerts = []
        if decimal(r["price"]) * r["target"] > name_cap:
            alerts.append("This holding remains above the 20% name cap.")
        group = SECTOR[r["symbol"]]
        if projected_groups[group] > group_cap:
            alerts.append(f"The priced {group} holdings remain above the 40% group cap.")
        if alerts:
            r["cap_alert"] = " ".join(alerts) + " Review size manually."
    if remaining > ceiling_value:
        note = (f'R4: priced holdings still exceed the {market["ceiling"]:.0%} exposure ceiling '
                "after proposed actions. Review remaining positions manually; no new exposure is proposed.")
        if missing:
            note += " Unpriced holdings are not included in exposure."
        return recommendations, holdings_value_out, note
    if missing:
        return recommendations, holdings_value_out, "A holding is missing a same-session quote; no new exposure is proposed."
    if market["gate"]:
        return recommendations, holdings_value_out, market["gate"]
    buys = entry_plan(holdings, histories, picks, market, equity, risk)
    recommendations.extend(buys)
    note = "Buy plans do not reuse proceeds from proposed sells."
    if not buys:
        note = "No new buy passed the strategy, regime, stop and portfolio constraints today."
    return recommendations, holdings_value_out, note


def entry_plan(holdings, histories, picks, market, equity, risk, *, prices=None, cash=None):
    prices = prices if prices is not None else {s: h.c for s, h in histories.items()}
    account = decimal(equity)
    name_cap, group_cap = account * Decimal(".20"), account * Decimal(".40")
    ceiling_value = account * decimal(market["ceiling"])
    if cash is not None:
        cash = decimal(cash)
    sector_value = {}
    gross = 0
    for symbol, holding in holdings.items():
        if symbol not in prices:
            return []
        value = holding.shares * decimal(prices[symbol])
        gross += value
        sector = SECTOR[symbol]
        sector_value[sector] = sector_value.get(sector, 0) + value
    recommendations = []
    count, chosen = 0, set()
    budget_left = (max(0, Decimal(".05") - decimal(risk["risk_used"])) * account
                   if risk["drawdown"] >= .12 - 1e-10 else Decimal("Infinity"))
    for symbol, signal, _ in picks:
        if count >= market["new_limit"] or len(holdings) + count >= 8:
            break
        allowed_in_correction = signal.strategy == "S3-EP" or (
            signal.strategy == "S4-KELL-CYCLE" and signal.reversal)
        if (not signal.triggered or signal.watch_only or symbol in holdings or symbol in chosen
                or market["regime"] == "Correction" and not allowed_in_correction):
            continue
        sector = SECTOR[symbol]
        minimum_rr = {"S7-LASTHOUR-ACCUM": 3, "S8-WEEKLY-BASE": 5, "S11-THEME-POSITION": 4}.get(signal.strategy, 0)
        adr_cap = histories[symbol].adr()
        if signal.strategy == "S5-PULLBACK-RECLAIM":
            adr_cap *= .5
        elif signal.strategy == "S7-LASTHOUR-ACCUM":
            adr_cap = min(adr_cap, .05)
        if signal.rr < minimum_rr - 1e-9 or 1 - signal.stop / signal.entry > min(.08, adr_cap) + 1e-9:
            continue
        rooms = {"the 20% name cap": name_cap, "the 40% group cap": group_cap - sector_value.get(sector, 0),
                 ("available cash" if market["ceiling"] == 1 else "the regime exposure ceiling"): ceiling_value - gross}
        if cash is not None:
            rooms["available cash"] = min(cash, rooms.get("available cash", cash))
        bound = min(rooms, key=rooms.get)
        risk_fraction = decimal(market["risk"])
        if signal.strategy == "S11-THEME-POSITION":
            risk_fraction = min(risk_fraction, Decimal(".003") * decimal(market["multiplier"]))
        risk_cap = risk_fraction * account
        entry, stop = map(decimal, (signal.entry, signal.stop))
        shares = suggested_shares(account, risk_fraction, entry, stop, rooms[bound])
        if budget_left < risk_cap:
            shares = min(shares, int(budget_left // (entry - stop)))
        if not shares:
            continue
        limit = bound
        if min(risk_cap, budget_left) * entry <= rooms[bound] * (entry - stop):
            limit = "the remaining drawdown risk budget" if budget_left < risk_cap else "the per-trade risk budget"
        r = recommendation(symbol, signal.strategy, "BUY", 0, shares, signal.entry, signal.stop, equity,
                           f"{signal.reason} R3: size limited by {limit}. Recheck size at the actual entry price.",
                           signal.rule or f"{signal.strategy.split('-')[0]}.entry")
        recommendations.append(r)
        gross += shares * entry
        if cash is not None:
            cash -= shares * entry
        sector_value[sector] = sector_value.get(sector, 0) + shares * entry
        budget_left -= shares * (entry - stop)
        count += 1
        chosen.add(symbol)
    return recommendations


def history_as_of(bars, day, minimum):
    end = bisect_right(bars, day, key=lambda b: b.date)
    if end >= minimum and bars[end-1].date == day:
        return History(bars[:end])


def session_inputs(data, day):
    indexes = {s: history_as_of(data.bars[s], day, 253) for s in INDEXES}
    if not all(indexes.values()):
        raise ValueError("Choose a completed session listed by the data source.")
    all_histories = {s: h for s in SECTOR if (h := history_as_of(data.bars.get(s, []), day, 253))}
    # As-of liquidity and price floor; positions can still be managed outside the eligible scan.
    universe = {s: h for s, h in all_histories.items() if h.c >= 5 and
                sum(b.close * b.volume for b in h.bars[-20:]) / 20 >= 20_000_000}
    picks = scan(universe, SECTOR)
    return indexes, all_histories, universe, picks


def build_report(data, day, raw):
    equity, holdings, risk = inputs(raw)
    indexes, all_histories, universe, picks = session_inputs(data, day)
    market = outlook(indexes, universe, picks, risk)
    active = {s: h for s, h in holdings.items() if h.opened <= day}
    recs, held, note = plan(active, all_histories, picks, market, equity, risk)
    watch = [{"symbol": s, "group": SECTOR[s], "rs": round(universe[s].rs), "score": score,
              "rr": signal.rr, **asdict(signal)} for s, signal, score in picks]
    return {"date": day, "market": market, "watch": watch, "positions": recs, "held": held,
            "equity": equity, "note": note, "excluded": sorted(set(holdings) - set(active))}

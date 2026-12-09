"""Version 1 daily translations of the competition research."""

from dataclasses import dataclass
from datetime import date
from statistics import mean, median


# Each description is the desk's rule, not a claim about a trader's exact process.
RULES = {
    "S1-SEPA": ("Minervini · Trend Template + VCP", "Daily rules",
                "All eight Trend Template checks, weighted RS ≥70, two shrinking prior ranges (≤60% of the prior depth), final range ≤10% and dry volume. Close above the final pivot at ≥1.4× ADV50 triggers. Stop at contraction low (8% maximum); trim half at 3R; trail SMA50. Two adjacent 10-session windows approximate VCP; no growth confirmation."),
    "S2-MOMO-BO": ("Momentum breakout", "Daily rules",
                   "Top 2% by 21-, 63-, or 126-session return; ADR20 ≥4%, price ≥$5, ADV$20 ≥$20M. Prior advance ≥30%, 10–40-session base, ATR10/ATR50 ≤0.70, and prior close near SMA10 or SMA20. Prior base high is the trigger; daily close confirmation does not imply an intraday fill. Day-low stop capped at ADR/8%; trim a third at day 3, then trail SMA10."),
    "S3-EP": ("Episodic pivot", "Watch only",
              "Gap ≥10%, completed-day volume ≥1× ADV50 and prior 63-session return ≤20%. News catalyst, opening-range trigger and early volume are unverified; never emits a buy. Existing positions: trim a third at 3R or day 5, then SMA20 trail."),
    "S4-KELL-CYCLE": ("Kell · Price action cycle", "Daily proxies",
                      "Wedge pop: close above EMA10 and EMA20 after ten below both, with ≥1.5× ADV50. Crossback: first EMA20 touch within 1% in the next 15 sessions with close above EMA10. Reversal: prior extension ≥2.5 ATR below EMA20 near SMA50/200 or the 10-week MA, then a high-volume bullish outside day. Exit below EMA20 with lower low; trim when ≥2 ADR above SMA10 and ≥20% above the 10-week MA."),
    "S5-PULLBACK-RECLAIM": ("Luk · Pullback reclaim", "Daily proxy",
                           "EMA9 > EMA21 > EMA50, ADR20 ≥5%, top 5% 21-day return. Daily low touches EMA21 (+1% tolerance) or EMA9 and close reclaims EMA9. Stop below the setup low; reject if wider than half ADR. Trim at 3R and trail EMA21."),
    "S6-INTRADAY-SQUEEZE": ("Gajjala · Intraday squeeze", "Not scanned",
                            "Requires premarket ≥20% move and ≥1M shares, price $0.50–$100, float ≤50M and 5/15-minute confirmation. Daily bars cannot verify this."),
    "S7-LASTHOUR-ACCUM": ("Lokhandwala · Late accumulation", "Watch only",
                          "Daily proxy: ≥1.5× ADV50, close in top quarter of range, up/down volume ratio ≥1.2 and RS ≥80. Daily data cannot verify the 15:00 ET screen. Stop within 5%, target 3R; existing positions exit at target or 20 sessions."),
    "S8-WEEKLY-BASE": ("Pierpont · Long base", "Daily proxy",
                       "Price >$10, 60–130-session base depth ≤35%, rightmost 10 sessions ≤8%, breakout above base on ≥1.5× ADV50. Measured move must offer ≥5R. Trim ¾ at +20%, or below SMA10 after +15%; trail SMA50. Growth and support shakeouts not verified."),
    "S9-CANSLIM-LEADER": ("CAN SLIM · Growth leaders", "Not scanned",
                           "Needs point-in-time EPS and sales growth ≥25%, stock/index ratio at a 52-week high, 25–130-day base and ≥1.4× ADV50 break. Price-only data is insufficient. Holdings get a 2R trim and high-volume SMA50 exit, or two closes below the 10-week MA."),
    "S9b-TQQQ-REGIME": ("Jha · TQQQ overlay", "Off",
                        "Research overlay: ≤20% only within ten sessions of follow-through in a Confirmed Uptrend; exit on downgrade. No leveraged buys in v1."),
    "S10-BEST-POSITION": ("Khandelwal · B.E.S.T.", "Not scanned",
                          "Needs four quarters of ≥20% sales growth, positive accelerating EPS, RS ≥80, rising SMA200 and qualitative thesis. Holdings have a 30-week SMA; fundamental exits require manual review."),
    "S11-THEME-POSITION": ("J Law · Theme leadership", "Daily proxy",
                           "Three group members at 52-week highs or 20-day breakouts in the past five sessions. Rank groups by median 63-session return. Buy only a leader (RS ≥80) with ≥4R to the nearest prior swing high or $5/$10 round number; risk up to 0.3%, capped at 0.15% in drawdown mode. Groups are hand-mapped and not thematic news."),
    "S12-PARABOLIC-SHORT": ("Parabolic short", "Off",
                             "Needs consecutive strong up days and an intraday red bar or failed VWAP retest. No short orders or recommendations in v1."),
}


@dataclass(frozen=True)
class Signal:
    strategy: str
    reason: str
    entry: float
    stop: float
    target: float
    triggered: bool = False
    watch_only: bool = False
    reversal: bool = False
    rule: str | None = None

    @property
    def rr(self):
        return (self.target - self.entry) / (self.entry - self.stop)


class History:
    def __init__(self, bars):
        self.bars = bars
        self.last = bars[-1]
        self.c = self.last.close
        self.closes = [b.close for b in bars]
        self.volumes = [b.volume for b in bars]
        self.ema_series = {}
        self.rs = 0.0
        self.momentum = {}

    def sma(self, n, end=None):
        return mean(self.closes[:end][-n:])

    def weekly_sma(self, n, end=None):
        weeks = {}
        for bar in self.bars[:end]:
            week = date.fromisoformat(bar.date).isocalendar()[:2]
            weeks[week] = bar.close
        if len(weeks) >= n:
            return mean(list(weeks.values())[-n:])

    def ema(self, n, index=-1):
        if n not in self.ema_series:
            values = self.closes[:1]
            for c in self.closes[1:]:
                values.append(values[-1] + 2 * (c - values[-1]) / (n + 1))
            self.ema_series[n] = values
        return self.ema_series[n][index]

    def ret(self, n, end=None):
        series = self.closes[:end]
        return series[-1] / series[-n-1] - 1

    def adv(self, n, end=-1):
        return mean(self.volumes[:end][-n:])

    def adr(self, n=20, end=-1):
        return mean(b.high / b.low - 1 for b in self.bars[:end][-n:])

    def atr(self, n, end=-1):
        series = self.bars[:end][-n-1:]
        return mean(max(b.high - b.low, abs(b.high-p.close), abs(b.low-p.close))
                    for p, b in zip(series, series[1:]))

    def interval(self, n, end=-1):
        bars = self.bars[:end][-n:]
        return max(x.high for x in bars), min(x.low for x in bars)


def percentile(scores):
    ordered = sorted(scores.values())
    from bisect import bisect_right
    return {s: 100 * bisect_right(ordered, score) / len(ordered) for s, score in scores.items()}


def rank(histories):
    scores = {s: sum(w * h.ret(n) for n, w in ((63, .4), (126, .2), (189, .2), (252, .2)))
              for s, h in histories.items()}
    for s, value in percentile(scores).items():
        histories[s].rs = value
    for n in (21, 63, 126):
        for s, value in percentile({s: h.ret(n, -1) for s, h in histories.items()}).items():
            histories[s].momentum[n] = value


def make_signal(key, reason, entry, stop, *, target=None, triggered=True,
                watch_only=False, reversal=False, cap=.08, multiple=3, rule=None):
    if not 0 < stop < entry or (cap is not None and 1 - stop / entry > cap + 1e-9):
        return None
    if target is None:
        target = entry + multiple * (entry - stop)
    if target <= entry:
        return None
    return Signal(key, reason, entry, stop, target, triggered, watch_only, reversal, rule)


def sepa(h):
    hi, lo = h.interval(252, None)
    ma50, ma150, ma200 = (h.sma(n) for n in (50, 150, 200))
    if not (h.c > ma150 > ma200 and ma200 > h.sma(200, -21)
            and h.c > ma50 > ma150 and h.c >= 1.30 * lo and h.c >= .75 * hi and h.rs >= 70):
        return
    prior_hi, prior_lo = h.interval(10, -11)
    pivot, low = h.interval(10)
    depth = 1 - low / pivot
    if depth > min(.10, .60 * (1 - prior_lo / prior_hi)) or h.adv(10) >= h.adv(50):
        return
    rv = h.last.volume / h.adv(50)
    active = h.c > pivot and rv >= 1.4
    trigger = ("Closed above the pivot on enough volume." if active else
               f"Needs a close above ${pivot:.2f} with at least 1.4× average volume.")
    return make_signal("S1-SEPA", f"Passed the uptrend checks; the price range narrowed to {depth:.1%} "
                       f"on lighter trading. Today's volume: {rv:.2f}× its 50-day average. {trigger}",
                       h.c if active else pivot, low, triggered=active)


def breakout(h):
    adr = h.adr()
    if (max(h.momentum.values()) <= 98 or adr < .04 or h.closes[-2] < 5
            or mean(b.close * b.volume for b in h.bars[-21:-1]) < 20_000_000):
        return
    compression = h.atr(10) / h.atr(50)
    if compression > .7 or min(abs(h.closes[-2] / h.sma(n, -1) - 1) for n in (10, 20)) > .03:
        return
    for n in range(10, 41):
        run = h.closes[-64:-n-1]
        floor = run[0]
        advance = 0
        for c in run:
            floor = min(floor, c)
            advance = max(advance, c / floor - 1)
        if advance < .30:
            continue
        pivot, _ = h.interval(n)
        active = h.c > pivot
        trigger = ("Closed above the base high." if active else f"Needs a close above ${pivot:.2f}.")
        signal = make_signal("S2-MOMO-BO", f"Top 2% by recent return on at least one of the desk's lookbacks; "
                             f"rose {advance:.0%} before a {n}-session base. Recent price swings were "
                             f"{compression:.0%} of the longer-term range measure. {trigger}",
                             h.c if active else pivot, h.last.low, triggered=active, cap=min(adr, .08))
        if signal:
            return signal


def episodic(h):
    gap = h.last.open / h.closes[-2] - 1
    rv = h.last.volume / h.adv(50)
    if gap >= .10 and rv >= 1 and h.ret(63, -1) <= .20:
        return make_signal("S3-EP", f"Opened {gap:+.1%} above the prior close and traded {rv:.2f}× its usual "
                           f"50-day volume after a prior 63-session return of {h.ret(63, -1):+.1%}. "
                           "News and early trading still need confirmation.",
                           h.c, h.last.low, triggered=False, watch_only=True, cap=None)


def wedge_pop(h, i):
    if all(h.closes[i] > h.ema(n, i) for n in (10, 20)) and all(
            h.closes[j] < h.ema(n, j) for j in range(i-10, i) for n in (10, 20)):
        return h.volumes[i] >= 1.5 * h.adv(50, i)
    return False


def crossback(h, i):
    e20 = h.ema(20, i)
    return .99 * e20 <= h.bars[i].low <= 1.01 * e20 and h.closes[i] > h.ema(10, i)


def kell(h):
    e20 = h.ema(20)
    if wedge_pop(h, -1):
        return make_signal("S4-KELL-CYCLE", "Wedge pop: closed above the 10- and 20-day exponential averages "
                           "after ten closes below both, on at least 1.5× average volume.",
                           h.c, h.last.low, rule="S4.wedgepop")
    if crossback(h, -1):
        wedge = next((i for i in range(-2, -17, -1) if wedge_pop(h, i)), None)
        if wedge is not None and not any(crossback(h, i) for i in range(wedge + 1, -1)):
            return make_signal("S4-KELL-CYCLE", "First crossback: price returned to within 1% of the 20-day exponential "
                               "average within 15 sessions of a wedge pop, then closed above the 10-day average.",
                               h.c, h.last.low, rule="S4.crossback")
    prior = h.bars[-2]
    support = (h.sma(50, -1), h.sma(200, -1), h.weekly_sma(10, -1))
    if (h.ema(20, -2) - prior.close >= 2.5 * h.atr(20)
            and any(ma and abs(prior.close / ma - 1) <= .02 for ma in support)
            and h.last.low < prior.low and h.last.high > prior.high
            and h.c > prior.high and h.last.volume >= 1.5 * h.adv(50)):
        return make_signal("S4-KELL-CYCLE", "Outside reversal: after an unusually large drop toward a long-term average, "
                           "price fell below the prior day's low but closed above its high on at least 1.5× average volume.",
                           h.c, h.last.low, target=e20, reversal=True, rule="S4.revext")


def pullback(h):
    adr = h.adr()
    if (h.ema(9) > h.ema(21) > h.ema(50) and adr >= .05 and h.momentum[21] > 95
            and h.last.low <= max(h.ema(9), 1.01 * h.ema(21)) and h.c > h.ema(9)):
        return make_signal("S5-PULLBACK-RECLAIM", f"Top 5% by 21-session return, with a {adr:.1%} average daily range "
                           "and short-term averages above longer ones. Price pulled back toward those averages "
                           "but finished above the 9-day exponential average.",
                           h.c, h.last.low, cap=.5 * adr)


def accumulation(h):
    day = h.last
    up = down = 0
    for prev, b in zip(h.bars[-52:-2], h.bars[-51:-1]):
        up += b.volume if b.close > prev.close else 0
        down += b.volume if b.close < prev.close else 0
    if (h.rs >= 80 and day.high > day.low and day.close >= day.low + .75 * (day.high - day.low)
            and day.volume >= 1.5 * h.adv(50) and down and up >= 1.2 * down):
        return make_signal("S7-LASTHOUR-ACCUM", f"Closed in the top quarter of its daily range on heavy volume; "
                           f"volume on up days was {up / down:.2f}× volume on down days over 50 sessions. "
                           "The desk cannot verify final-hour buying.",
                           h.c, day.low, triggered=False, watch_only=True, cap=.05)


def weekly_base(h):
    if h.c <= 10:
        return
    tight_hi, tight_lo = h.interval(10)
    if 1 - tight_lo / tight_hi > .08:
        return
    for n in range(60, 131):
        pivot, low = h.interval(n)
        if 1 - low / pivot > .35:
            continue
        active = h.c > pivot and h.last.volume >= 1.5 * h.adv(50)
        trigger = ("Closed above the base on enough volume." if active else
                   f"Needs a close above ${pivot:.2f} with at least 1.5× average volume.")
        signal = make_signal("S8-WEEKLY-BASE", f"Price stayed within a {(1-low/pivot):.1%} range over {n} sessions "
                             f"and tightened to {(1-tight_lo/tight_hi):.1%} over the prior 10. "
                             f"The estimated target offers at least 5× the risk to the stop. {trigger}",
                             h.c if active else pivot, tight_lo, triggered=active, target=2*pivot-low)
        if signal and signal.rr >= 5 - 1e-9:
            return signal


def theme_strength(histories, sectors):
    groups = {}
    for symbol, h in histories.items():
        recent_break = any(h.bars[i].high >= h.interval(252, i)[0]
                           or h.closes[i] > h.interval(20, i)[0] for i in range(-5, 0))
        groups.setdefault(sectors[symbol], []).append((h.ret(63), recent_break))
    return {g: (sum(hit for _, hit in rows), median(r for r, _ in rows)) for g, rows in groups.items()}


def theme(h, group, stats):
    hits, gain = stats[group]
    if hits < 3 or h.rs < 80 or h.c <= h.interval(20)[0]:
        return
    step = 10 if h.c >= 100 else 5
    round_number = (int(h.c / step) + 1) * step
    swing_highs = [b.high for prior, b, after in zip(h.bars[-253:-3], h.bars[-252:-2], h.bars[-251:-1])
                   if b.high > h.c and b.high > prior.high and b.high >= after.high]
    target = min([round_number, *swing_highs])
    signal = make_signal("S11-THEME-POSITION",
                         f"{group} had {hits} stocks hit 52-week highs or break out recently (median 63-day return {gain:+.1%}). "
                         f"This stock scored {h.rs:.0f} on the relative-strength percentile scale and closed above "
                         "its prior 20-session high.",
                         h.c, h.last.low, target=target)
    if signal and signal.rr >= 4 - 1e-9:
        return signal


def scan(histories, sectors):
    rank(histories)
    groups = theme_strength(histories, sectors)
    picks = []
    for symbol, h in histories.items():
        for signal in (sepa(h), breakout(h), episodic(h), kell(h), pullback(h),
                       accumulation(h), weekly_base(h), theme(h, sectors[symbol], groups)):
            if signal:
                score = h.rs * .55 + min(signal.rr, 6) * 4 + (15 if signal.triggered else 0)
                score += max(-10, min(10, groups[sectors[symbol]][1] * 30))
                picks.append((symbol, signal, round(score, 1)))
    return sorted(picks, key=lambda x: (-x[2], x[0], x[1].strategy))

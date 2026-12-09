"""Daily bars, cached as a unit and never mixed with synthetic data."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from functools import lru_cache
import json
import math
import os
from pathlib import Path
import random
import subprocess
import tempfile
from urllib.parse import urlencode
from zoneinfo import ZoneInfo


GROUPS = {
    "Semiconductors": "NVDA AMD AVGO MU ARM INTC AMAT LRCX KLAC TSM ASML QCOM MRVL SMCI",
    "Software": "MSFT ORCL CRM NOW PLTR CRWD PANW SNOW APP NET DDOG ADBE MDB IONQ",
    "Internet": "META GOOGL AMZN NFLX UBER DASH RDDT SHOP PINS SNAP",
    "Consumer": "AAPL TSLA RIVN HIMS CELH LULU NKE COST WMT",
    "Financials": "JPM BAC GS MS V MA HOOD COIN SOFI IBKR",
    "Energy": "XOM CVX OXY FSLR ENPH CEG VST CCJ OKLO BE",
    "Industrial": "GE CAT DE ETN BA RTX RKLB ASTS",
    "Health care": "LLY UNH NVO HCA ISRG MRNA ABBV",
    "Materials": "FCX NUE AA NEM",
}
SECTOR = {s: group for group, names in GROUPS.items() for s in names.split()}
INDEXES = ("SPY", "QQQ")
DEMO_LEADERS = {"NVDA", "AMD", "PLTR", "NET"}
CACHE = Path(os.environ.get("DESK_CACHE", "~/.cache/daily-trading-desk")).expanduser() / "nasdaq.json"
ET = ZoneInfo("America/New_York")


@dataclass(frozen=True)
class Bar:
    date: str
    open: float
    high: float
    low: float
    close: float
    volume: int


@dataclass(frozen=True)
class MarketData:
    bars: dict[str, list[Bar]]
    source: str
    detail: str
    sample: bool = False


def weekday_in_month(year, month, weekday, occurrence):
    first = date(year, month, 1)
    return first + timedelta(days=(weekday - first.weekday()) % 7 + 7 * (occurrence - 1))


def observed(day):
    return day + timedelta(days={5: -1, 6: 1}.get(day.weekday(), 0))


def good_friday(year):
    # Gregorian computus (Meeus/Jones/Butcher).
    a, (b, c) = year % 19, divmod(year, 100)
    d, e = divmod(b, 4)
    g = (b - (b + 8) // 25 + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = divmod(c, 4)
    l = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l) // 451
    month, day = divmod(h + l - 7 * m + 114, 31)
    return date(year, month, day + 1) - timedelta(days=2)


@lru_cache(maxsize=8)
def holidays(year):
    new_year = date(year, 1, 1)
    memorial_day = date(year, 5, 31)
    closed = {
        new_year + timedelta(days=new_year.weekday() == 6),
        weekday_in_month(year, 1, 0, 3), weekday_in_month(year, 2, 0, 3),
        good_friday(year), memorial_day - timedelta(days=memorial_day.weekday()),
        observed(date(year, 7, 4)), weekday_in_month(year, 9, 0, 1),
        weekday_in_month(year, 11, 3, 4), observed(date(year, 12, 25)),
    }
    if year >= 2022:
        closed.add(observed(date(year, 6, 19)))
    if year == 2025:
        closed.add(date(2025, 1, 9))  # National day of mourning.
    return closed


def expected_session(now):
    local = now.astimezone(ET)
    day = local.date()
    while True:
        if day.weekday() < 5 and day not in holidays(day.year):
            early_close = (day.month, day.day) in {(7, 3), (12, 24)} or (
                day == weekday_in_month(day.year, 11, 3, 4) + timedelta(days=1))
            if day != local.date() or local.time() >= time(13 if early_close else 16):
                return day
        day -= timedelta(days=1)


def decode(rows, cutoff):
    bars = {}
    for row in rows:
        try:
            day = datetime.strptime(row["date"], "%m/%d/%Y").date()
            o, h, l, c, v = (float(row[k].replace(",", "").replace("$", ""))
                              for k in ("open", "high", "low", "close", "volume"))
            if (day <= cutoff and all(math.isfinite(x) for x in (o, h, l, c, v))
                    and 0 < l <= min(o, c) <= max(o, c) <= h and v > 0):
                bars[day] = Bar(day.isoformat(), o, h, l, c, int(v))
        except (KeyError, TypeError, ValueError, AttributeError):
            continue
    return [bars[day] for day in sorted(bars)]


def fetch(symbol, cutoff, *, start=None, limit=610):
    params = urlencode({"assetclass": "etf" if symbol in INDEXES else "stocks",
                        "fromdate": start or cutoff - timedelta(days=850), "todate": cutoff,
                        "limit": limit})
    url = f"https://api.nasdaq.com/api/quote/{symbol}/historical?{params}"
    try:
        response = subprocess.run(
            ["curl", "-fsSL", "--max-time", "7", "--user-agent",
             "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/131.0.0.0 Safari/537.36", url],
            capture_output=True, timeout=9, check=True)
        data = json.loads(response.stdout)["data"]["tradesTable"]["rows"]
        return decode(data, cutoff)
    except (OSError, ValueError, TypeError, KeyError, AttributeError, subprocess.SubprocessError):
        return []


def covered(bars):
    return bool(session_dates(bars)) and sum(
        len(bars.get(s, ())) >= 253 for s in SECTOR) >= len(SECTOR) // 2


def load_market():
    now = datetime.now(ET)
    cutoff = expected_session(now)
    day = cutoff.isoformat()
    try:
        with CACHE.open() as f:
            raw = json.load(f)
        bars = {s: [Bar(*row) for row in rows] for s, rows in raw["bars"].items()}
        if covered(bars):
            fetched = datetime.fromisoformat(raw["fetched"])
            if (fetched.tzinfo and timedelta(0) <= now - fetched < timedelta(hours=4)
                    and session_dates(bars)[0] == day
                    and all(not rows or rows[-1].date <= day for rows in bars.values())):
                return MarketData(bars, "Nasdaq · cached", f"Fetched {fetched:%b %d, %Y %H:%M %Z}.")
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        pass
    with ThreadPoolExecutor(max_workers=12) as pool:
        indexes = dict(zip(INDEXES, pool.map(lambda s: fetch(s, cutoff), INDEXES)))
        if not session_dates(indexes):
            return demo_market("Nasdaq unavailable or incomplete. All demo prices and signals are fictional.")
        bars = {**indexes, **{s: b for s, b in zip(SECTOR, pool.map(lambda s: fetch(s, cutoff), SECTOR)) if b}}
    if not covered(bars):
        return demo_market("Nasdaq unavailable or incomplete. All demo prices and signals are fictional.")
    payload = {"fetched": now.isoformat(), "bars": {s: [list(vars(b).values()) for b in rows]
                                                  for s, rows in bars.items()}}
    try:
        CACHE.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(mode="w", dir=CACHE.parent, delete=False) as f:
            json.dump(payload, f)
        os.replace(f.name, CACHE)
    except OSError:
        pass
    return MarketData(bars, "Nasdaq · daily", f"Fetched {now:%b %d, %Y %H:%M %Z}.")


@lru_cache(maxsize=2)
def demo_market(detail="Offline examples only. All prices and signals are fictional."):
    days, day = [], date(2024, 9, 3)
    closed = {"2024-11-28", "2024-12-25", "2025-01-01", "2025-01-09", "2025-01-20",
              "2025-02-17", "2025-04-18", "2025-05-26", "2025-06-19", "2025-07-04",
              "2025-09-01", "2025-11-27", "2025-12-25", "2026-01-01", "2026-01-19",
              "2026-02-16", "2026-04-03", "2026-05-25"}
    while len(days) < 415:
        if day.weekday() < 5 and day.isoformat() not in closed:
            days.append(day.isoformat())
        day += timedelta(days=1)
    result = {}
    for j, symbol in enumerate(INDEXES + tuple(SECTOR)):
        rng = random.Random(j + 126)
        prices, price = [], (420 if j < 2 else 35 + j)
        for i in range(len(days)):
            old = price
            drift = .0012 if j < 2 else .0002 + j * .000024
            price *= 1 + (.0039 if symbol in DEMO_LEADERS else drift)
            price *= 1 + (rng.uniform(.001, .004) if j < 2 and i >= 385 else rng.uniform(-.008, .008))
            if 320 <= i < 350:
                price *= 0.995 if j < 2 else 0.994
            high, low = max(old, price) * 1.006, min(old, price) * 0.994
            volume = int(3_000_000 * rng.uniform(0.85, 1.25))
            prices.append(Bar(days[i], old, high, low, price, volume))
        if symbol in DEMO_LEADERS:
            base = prices[-30].close
            for k in range(29, 0, -1):
                d = days[-k]
                if k > 11:
                    center = base * (1 + 0.083 * math.sin((29-k) * math.pi / 9))
                    spread = 0.04
                else:
                    center = base * (1.04 + 0.006 * math.sin((11-k) * math.pi / 5))
                    spread = 0.003
                o, h, l, c, v = center, center * (1+spread), center * (1-spread), center, 1_600_000
                if k == 1 and symbol in {"NVDA", "PLTR"}:
                    o, h, l, c, v = base * 1.051, base * 1.068, base * 1.049, base * 1.061, 8_000_000
                prices[-k] = Bar(d, o, h, l, c, v)
        if symbol == "COIN":
            p = prices[-2].close
            prices[-1] = Bar(days[-1], p * 1.13, p * 1.17, p * 1.11, p * 1.16, 18_000_000)
        result[symbol] = prices
    return MarketData(result, "Synthetic demo", detail, True)


def session_dates(bars):
    dates = set(b.date for b in bars.get("SPY", ())[252:]) & set(b.date for b in bars.get("QQQ", ())[252:])
    return sorted(dates, reverse=True)


def sessions(data):
    return session_dates(data.bars)

"""Daily bars, cached as a unit and never mixed with synthetic data."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import date, datetime, timedelta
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


def fetch(symbol, cutoff):
    params = urlencode({"assetclass": "etf" if symbol in INDEXES else "stocks",
                        "fromdate": cutoff - timedelta(days=850), "todate": cutoff,
                        "limit": 610})
    url = f"https://api.nasdaq.com/api/quote/{symbol}/historical?{params}"
    try:
        response = subprocess.run(
            ["curl", "-fsSL", "--max-time", "7", "--user-agent",
             "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/131.0.0.0 Safari/537.36", url],
            capture_output=True, timeout=9, check=True)
        data = json.loads(response.stdout)["data"]["tradesTable"]["rows"]
        return decode(data, cutoff)
    except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError):
        return []


def covered(bars):
    return all(len(bars.get(s, ())) >= 253 for s in INDEXES) and sum(
        len(bars.get(s, ())) >= 253 for s in SECTOR) >= len(SECTOR) // 2


def load_market():
    now = datetime.now(ET)
    cutoff = now.date() - timedelta(days=now.hour < 20)
    saved = None
    try:
        with CACHE.open() as f:
            raw = json.load(f)
        bars = {s: [Bar(*row) for row in rows] for s, rows in raw["bars"].items()}
        if covered(bars):
            saved = (datetime.fromisoformat(raw["fetched"]), bars)
    except (OSError, ValueError, TypeError, KeyError):
        pass
    if saved and now - saved[0] < timedelta(hours=4) and (
            saved[0].date() - timedelta(days=saved[0].hour < 20) == cutoff):
        return MarketData(saved[1], "Nasdaq · cached", f"Fetched {saved[0]:%b %d, %Y %H:%M %Z}.")
    symbols = INDEXES + tuple(SECTOR)
    with ThreadPoolExecutor(max_workers=12) as pool:
        bars = {s: b for s, b in zip(symbols, pool.map(lambda s: fetch(s, cutoff), symbols)) if b}
    if not covered(bars):
        if saved:
            return MarketData(saved[1], "Nasdaq · stale cache",
                              f"Refresh unavailable; using the snapshot fetched {saved[0]:%b %d, %Y %H:%M %Z}.")
        return demo_market("Nasdaq unavailable or incomplete; using offline examples.")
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


def sessions(data):
    dates = set(b.date for b in data.bars["SPY"][252:]) & set(b.date for b in data.bars["QQQ"][252:])
    return sorted(dates, reverse=True)

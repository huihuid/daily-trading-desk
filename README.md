# Daily Trading Desk

A local research dashboard inspired by published methods of U.S. Investing Championship finishers. It turns completed daily bars into a market outlook, a ranked watchlist, and a risk-sized plan. Every candidate and position action links to its strategy rules.

## Run locally

Requires **Python 3.10+** and a web browser. For market data, also install **curl** and allow outbound HTTPS to `api.nasdaq.com`. There are no Python packages or API keys to install.

```sh
python3 app.py
```

Open **http://127.0.0.1:8000**. Pick a completed session using the date selector. Open **Portfolio settings** to set total account equity (including cash) and add or edit holdings: enter whole shares, actual entry price and date, initial and active stops, entry strategy and whether the strategy partial has already executed. Click **Apply portfolio**. Inputs are stored in the browser for this origin, not sent to the data provider. For an older report, enter the holdings and equity that applied at that date.

**Try offline demo** switches to a separate fictional data set and sample portfolio. The default sample session shows all four trade actions. Start directly in demo mode with `python3 app.py --demo`. Use `--port 8001` if port 8000 is busy.

## What the desk does

- **Outlook (R1/R2):** SPY/QQQ trend and 25-session distribution, a follow-through detector (reported as evidence), breadth, highs/lows, and count of triggered setups. The regime controls aggregate exposure and count/risk of new plans. Optional peak, monthly and loss-streak inputs activate circuit breakers; pilot size is on by default. Apply portfolio settings on the session when equity is down at least 5% from month-start equity to record the breach in this browser; it blocks new entries from that session through month-end even if equity recovers. The app does not infer unrealized historical equity or automatically advance progressive exposure.
- **Watchlist:** universe-relative strength, setup/trigger status, reason, reference, stop, target and R multiple. Scores use RS, capped R multiple, trigger status and median group strength. A qualified but untriggered setup remains a watch, not a buy. Competing strategies remain visible; only the highest-ranked **eligible** signal for a ticker gets a buy plan.
- **Portfolio (R3/R4):** whole shares from equity risk ÷ stop distance, constrained by gross exposure, available uncommitted equity, 20% per name, 40% per group and eight positions. Already-held exposure is retained for sizing until a proposed sale actually occurs. Each recommendation identifies the applied rule separately from the entry strategy, so a shared stop or exposure trim is not attributed to the entry strategy. Missing quotes prevent new buys; the desk does not place orders, add to positions, short or use margin.

### Strategy coverage

| Strategy | V1 behavior |
| --- | --- |
| S1-SEPA | Eight-point Trend Template and two-window VCP proxy; volume-confirmed close and SMA50 management. Fundamentals and trader-specific average-gain breakeven not available. |
| S2-MOMO-BO | Prior run, momentum rank, ATR compression and daily breakout confirmation; partial plus SMA10 trail. No opening-range fill claim. |
| S3-EP | Daily gap/volume watch only; no assertions about early volume, catalyst, or opening-range fills. |
| S4-KELL-CYCLE | Daily wedge pop, crossback, reversal-extension and exhaustion proxies; no intraday scale-ins. |
| S5-PULLBACK-RECLAIM | Daily EMA touch/reclaim proxy and a strict half-ADR structural stop limit. |
| S6-INTRADAY-SQUEEZE | Documented, not scanned without premarket and float data. |
| S7-LASTHOUR-ACCUM | Daily accumulation watch only; no final-hour timing claim. |
| S8-WEEKLY-BASE | Post-close base/volume/5R proxy; no point-in-time growth data. |
| S9-CANSLIM-LEADER | Entry disabled without point-in-time fundamentals; technical holding management available. |
| S9b-TQQQ-REGIME | Documented optional overlay; leveraged entries are off. |
| S10-BEST-POSITION | Entry disabled without growth and qualitative inputs; 30-week moving-average holding review available. |
| S11-THEME-POSITION | Hand-mapped group/relative-strength and swing-high or round-number resistance proxy; no thematic news feed. |
| S12-PARABOLIC-SHORT | Documented; no short plans. |

See the [strategy research](https://app.devin.ai/attachments/107fa258-dc66-478f-8455-3626d8923e60/top-trader-strategies-rules.md) for the evidence and proposed thresholds, and the [reference-repo review](https://app.devin.ai/attachments/b41a9963-b1ed-4cd4-b038-57d3dde18baf/github_trading_repos.md) for related open-source designs. The implementation is independent; no reference-repo code was copied.

## Data, timing and limitations

**Nasdaq historical daily bars** supply a curated universe of 86 liquid U.S.-listed names and two ETF proxies. The server looks for a session only after the scheduled New York close (normally 16:00 ET, 13:00 ET on scheduled early closes). Weekends and scheduled U.S. equity holidays do not advance the cutoff. The page shows the latest common SPY/QQQ session and warns if the expected bars haven't arrived; unscheduled closures may appear as missing bars. The server reuses a current batch for up to four hours at `~/.cache/daily-trading-desk/nasdaq.json`; set `DESK_CACHE` to override the directory. On a slow first load or a failed fetch, the desk offers labeled fictional demo data rather than waiting for the full download. Use **Retry market data** to check again; when waiting for a batch, retries share the existing download or start a new one after a short cooldown. The page also shows eligible coverage because individual names can lag or be absent. Check provider terms before redistributing data.

Each report uses only bars dated at or before the selected session. A triggered plan uses the close as a reference for the next session, not as an executable fill. Verify prices, stops and splits independently; vendor corporate-action adjustments are not audited. The fixed universe is not point-in-time, daily stops cannot determine intraday ordering, and transaction costs, slippage and gap fills are not modeled. The date selector is **not** a backtest or a result validation. A realistic replay needs point-in-time membership, splits, fundamentals, fills, and explicit costs.

**Educational research only; not financial advice.** Competition returns are not typical or a forecast. A stop is not a guarantee of execution or maximum loss.

## Tests

```sh
python3 -m unittest -v
```

To include the optional phone layout and keyboard checks, install Playwright
and Chromium before running the same command:

```sh
python3 -m pip install playwright
python3 -m playwright install chromium
```

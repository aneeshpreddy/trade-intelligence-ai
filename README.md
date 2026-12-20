# Trade Intelligence AI — v1.0

A local macOS desktop app for F&O market analysis and **paper** trading signals on Indian (NSE) and US
(NYSE/NASDAQ) instruments.

> **No real orders are ever placed.** V1 has no broker integration. Every trade is a paper trade
> against a simulated or imported price history. The signals come from fixed rules, not from AI
> predictions, and none of the shipped strategies has passed the research tests on real data
> (see [Research results](#research-results)).

- **Desktop:** Tauri 2 + React 19 + TypeScript, charts by TradingView Lightweight Charts, native
  notifications, and a menu-bar icon (closing the window keeps it running in the background).
- **Backend:** Python 3.12 + FastAPI on `127.0.0.1:8000` (loopback only, no auth), SQLite through
  SQLAlchemy 2 + Alembic, NumPy/Pandas analytics.
- **Data:** a deterministic simulated market that follows real NSE and US session hours and holidays,
  plus real market data from Yahoo Finance (free, no account) and your own CSV files.

See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) for how the pieces fit together, the purpose of every
table and service, and the design decisions.

---

## Requirements

| Tool | Version | Install |
|---|---|---|
| macOS | 11+ (built and tested on Apple Silicon) | |
| [uv](https://docs.astral.sh/uv/) | any recent | `curl -LsSf https://astral.sh/uv/install.sh \| sh` |
| Node.js | 20+ | `brew install node` |
| Rust | stable (only to build the desktop app) | `curl https://sh.rustup.rs -sSf \| sh` |

uv downloads Python 3.12 by itself; the system `python3` is not used.

## Run it

### Desktop app (development)

```bash
cd desktop
npm install
npm run tauri dev
```

On startup the app runs `backend/run.sh` unless something is already listening on port 8000. The
backend is stopped when you quit the app (⌘Q, or **Quit and stop monitoring** in the menu-bar menu). The first start creates
`backend/.venv`, migrates the database and generates about 120 trading days of simulated 5-minute history
for the watchlist. This takes a few seconds, and an overlay shows progress.

### Backend and UI separately (handiest while developing)

```bash
cd backend && ./run.sh                 # API at http://127.0.0.1:8000  (docs at /docs)
cd desktop && npm run dev              # UI at http://localhost:1420 in any browser
```

In a browser, alerts use Web Notifications instead of the native ones.

### Build the app

```bash
cd desktop
npm run tauri build
# → src-tauri/target/release/bundle/macos/Trade Intelligence AI.app
# → src-tauri/target/release/bundle/dmg/Trade Intelligence AI_1.0.0_aarch64.dmg
```

The bundle contains the UI only. At launch it runs the backend from this repository's `backend/` folder,
whose path is fixed when the app is built. If you move the repository, rebuild the app or start it with
`TIA_BACKEND_DIR=/path/to/backend`. The build is not code-signed, so the first time you open it, right-click
the app and choose **Open**.

### Command line

```bash
cd backend
uv run tia migrate                                   # apply migrations
uv run tia serve --port 8000                         # same as run.sh
uv run tia sync                                      # fetch/update real data for the watchlist (Yahoo)
uv run tia sync NSE:NIFTY --full                     # re-fetch whole windows to repair gaps
uv run tia quality                                   # coverage, gaps and staleness of the real data
uv run tia research trend_following --timeframe 1d   # test a strategy on all real data (gates, verdict)
uv run tia backtest trend_breakout NSE:NIFTY --feed LIVE --timeframe 1h   # backtest on real data
uv run tia backtest pattern_reversal NASDAQ:AAPL --timeframe 15m          # on the simulated market
uv run tia backtest trend_breakout NSE:NIFTY --feed HISTORICAL           # on an imported CSV
```

## Test and check

```bash
cd backend
uv run pytest                 # 96 tests: indicators, patterns, market state, Black-Scholes, calendars,
                              # risk/execution, providers (Yahoo offline), ingestion, data quality,
                              # migrations on populated databases, strategies/backtest, research engine
                              # (exit rules, no look-ahead, statistics, end-to-end study), API
uv run ruff check .
uv run mypy tia

cd ../desktop
npx tsc --noEmit
npm run build
```

The tests use a throw-away data directory and never touch `backend/data/`.

## Using the app

| Tab | What it shows |
|---|---|
| **Dashboard** | Watchlist with trend state; candlestick chart (5m/15m/1h/1d) with EMA, VWAP, Bollinger Bands, RSI, confirmed patterns, signals and paper trades; market-state and indicator panel. |
| **Signals** | Active and past signals with score, entry/stop/target, position size, a written explanation (including estimated costs), score breakdown and an options idea. Paper-trade, cancel or acknowledge a signal. Links look like `#signals/<id>`. |
| **Options chain** | Simulated chain per expiry with IV, OI and Greeks, plus put/call ratio and max pain. |
| **Paper trades** | Open positions with unrealized P&L, closed trades, the event log of each trade, manual close. |
| **Performance** | Paper results per strategy (equity curve, win rate, profit factor, average R, drawdown, results by score bucket) and a backtest runner. |
| **Research** | Test a strategy on all real data: in-sample / out-of-sample split, six pass/fail gates and a verdict, equity against buy & hold, results per instrument and per parameter set, and the assumptions. |
| **Strategies** | Turn strategies on/off and change their parameters. Each parameter change creates a new strategy version. Shows each strategy's latest research verdict. |
| **Settings & data** | Watchlist, risk limits, paper-trading options, alerts, simulation speed, real market data (fetch, update, quality report) and CSV import. |

The sidebar shows the simulated NSE and NYSE clocks. **Pause**, **Resume** and **Step bar** control the
simulation. By default one simulated 5-minute bar passes every 3 seconds, and closed-market hours are
skipped. A yellow banner is always visible while data is simulated.

### Real market data

**Settings & data → Real market data → Fetch real history** (or `uv run tia sync`) downloads the watchlist
from Yahoo Finance: free and unofficial, no account or key. The first fetch takes about 15 seconds:

| | India (NSE) | US |
|---|---|---|
| Daily bars | since 2007 for NIFTY/BANKNIFTY, 1996 for RELIANCE | since 1993 for SPY |
| Hourly bars | last 2 years | last 2 years |
| 5-minute bars | last 60 days | last 60 days |

- **Update** fetches only what is new. Every bar is kept, so the 5-minute archive grows past Yahoo's
  60-day window. Update at least once every ~2 months to avoid holes. **Full refresh** re-downloads the
  whole windows, which repairs gaps if Yahoo has filled them since.
- Real data is stored as separate **LIVE** instruments and never mixes with the simulated market.
  Backtests on it are not marked *tentative*. Pick a LIVE instrument in Performance → Backtest.
- The **quality report** under the table flags recent gaps, sessions with missing bars, bars on days the
  exchange was closed, and instruments without volume. NSE indices have no intraday volume on Yahoo, so
  volume filters are skipped for them and volume counts as neutral in the score.
- Each sync also **learns past exchange closures** from the data: weekdays on which most instruments have
  no bar. They are written to `data/holidays_observed.json`, so past NSE holidays need no manual entry.
- Indian option chains are not available from Yahoo; the options tab stays simulated.

### Research

**Research → Run a study** (or `uv run tia research <strategy> --timeframe 1d|1h`) asks one question: does
this strategy have an edge on real data, after costs, on data it was not tuned on? It needs real data for
the instruments first (fetch all 12 catalog instruments with
`uv run tia sync NSE:NIFTY NSE:BANKNIFTY NSE:RELIANCE NSE:HDFCBANK NSE:INFY NSE:TCS NYSE:SPY NASDAQ:QQQ NASDAQ:AAPL NASDAQ:NVDA NASDAQ:MSFT NASDAQ:TSLA`).

1. Every parameter set in the strategy's research grid (9–10 sets) runs on every instrument with real data,
   with next-open fills, slippage, fees and one position per instrument at a time.
2. History is split once by date: daily data before 2019 is in-sample, hourly data's first half. The set
   with the best in-sample Sharpe ratio is chosen, then checked once on the out-of-sample data.
3. Six gates, all required for **APPROVED**:

| Gate | Passes when |
|---|---|
| Sample size | ≥ 100 out-of-sample trades (fewer than 30: verdict *too few trades*) |
| Profit after costs | out-of-sample profit factor ≥ 1.2 and average R > 0 |
| Better than luck | random entries with the same stops and exits do as well in ≤ 5% of 1,000 draws |
| Better than holding | out-of-sample Sharpe ratio ≥ equal-weight buy & hold of the same instruments |
| Not fragile | ≥ 2/3 of all parameter sets are profitable out of sample |
| Multiple testing | in-sample deflated Sharpe ratio ≥ 0.95, which allows for the number of sets tried |

Results are in R (profit ÷ planned risk), pooled across markets and currencies; portfolio figures assume 1%
of equity risked per trade. The report also shows results at twice the costs and the correlation with buy &
hold. Prices are cash and index prices, not futures or options, so real F&O costs are higher than modelled.
**APPROVED means the strategy survived honest tests on the past, not that it will make money.**

The two daily strategies added in V2, **Trend Following** and **Pullback in Uptrend**, are *research only*:
their trailing-stop and exit-condition rules need the paper engine of Stage C, so they cannot be switched on
for live signals yet.

#### Research results

Run on 2026-12-20 on 12 instruments (6 NSE, 6 US). Daily: 2000 → 2026-12-18, out of sample from 2019.
Hourly: 2024-01 → 2026-12, out of sample from 2025-07.

| Strategy | TF | OOS trades | OOS avg R | OOS PF | OOS Sharpe | Buy & hold Sharpe | Random-entry p | Gates | Verdict |
|---|---|---|---|---|---|---|---|---|---|
| Trend Following | 1d | 256 | +0.35 | 2.20 | 0.96 | 1.28 | 0.011 | 4/6 | not approved |
| Pullback in Uptrend | 1d | 404 | +0.07 | 1.60 | 0.82 | 1.28 | 0.003 | 5/6 | not approved |
| Trend Breakout (V1) | 1d | 258 | +0.08 | 1.14 | 0.30 | 1.28 | 0.22 | 2/6 | not approved |
| Pattern Reversal (V1) | 1d | 61 | −0.15 | 0.82 | −0.22 | 1.28 | 0.75 | 0/6 | not approved |
| Trend Breakout (V1) | 1h | 372 | −0.08 | 0.85 | −0.96 | 0.37 | 0.13 | 1/6 | not approved |
| Pattern Reversal (V1) | 1h | 32 | −0.17 | 0.42 | −1.30 | 0.37 | 0.90 | 0/6 | not approved |

What this says:
- **The two V1 strategies have no edge.** Both lose money out of sample on hourly data and do no better than
  random entries. They stay available on the simulated market for learning the mechanics only.
- **Trend Following and Pullback in Uptrend have a real, modest edge over random timing.** It held up
  out of sample, after costs and at twice the costs. But over 2019–2026 they returned less per unit of risk
  than simply holding the same 12 instruments, so they are not approved. Trend Following also narrowly
  missed the deflated-Sharpe gate (0.949). Their returns are only partly correlated with buy & hold
  (0.51 and 0.26), so they might still be useful *alongside* holding. That is a different question,
  and these gates do not test it.

**CSV import** (Settings → Import a CSV file), for data from other sources: columns `date`/`datetime`/
`timestamp`, `open`, `high`, `low`, `close`, and optionally `volume`. Timestamps without a timezone are read
in the exchange's timezone. Stored as a separate **HISTORICAL** instrument.

## Configuration and data files

All state lives in `backend/data/` (git-ignored). Set `TIA_DATA_DIR` to use another folder.

| File | Purpose |
|---|---|
| `tia.db` (+ `-wal`, `-shm`) | SQLite database. `TIA_DATABASE_URL` overrides it. |
| `settings.json` | Settings saved from the UI. Delete it to restore the defaults. |
| `holidays.json` | *Optional.* Upcoming NSE holidays (lunar-calendar ones change every year), e.g. `{"IN": ["2027-03-22"]}`. US holidays and early closes are computed. |
| `holidays_observed.json` | Past closures learned from real data by each sync. Written by the app; do not edit. |
| `backend.log` | Backend log when the desktop app starts the backend. |

**Start over:** quit the app, then `rm backend/data/tia.db*`. The next start recreates the schema and the
simulated history; real data comes back with the next fetch (except 5-minute bars older than 60 days, which
only your archive had).

No API keys or secrets are needed or stored. If a paid data provider is added later, its credentials go
in the macOS Keychain, not in files or code.

## Limitations

See [docs/V2_PLAN.md](docs/V2_PLAN.md) for what is being built next (tested strategies, live mode).

- **The live screens still run on the simulated market.** Real data can be fetched, checked, backtested and
  researched; live signals on real data come in V2 Stage C.
- **Simulated market.** The price generator is a regime-switching random walk. Strategies cannot have a
  real edge on it, and win rates of 30–40% at 2:1 reward/risk are what you should expect. Use it to check
  the mechanics, not to judge a strategy.
- **No strategy has passed the research gates** (see [Research results](#research-results)). Treat every
  signal as an illustration, not advice.
- **Options are synthetic.** Chains are priced with Black-Scholes from a volatility smile, and the OI is
  made up. Use them for learning the structure only.
- **Contract details are approximate.** Lot sizes (NIFTY 75, BANKNIFTY 35, …), expiry weekdays and cost
  models (₹20 per order + 2 bps of turnover in India; 0.5 bps in the US; 2 bps slippage) are simplified
  defaults. Check them against the current exchange circulars before relying on any number.
- **Upcoming NSE holidays** must be added to `holidays.json` by hand (past ones are learned from data).
- **Yahoo is unofficial**: it can be delayed, rate-limited or changed without notice, and it occasionally
  skips bars (the quality report shows where).
- **Explanations are templates.** No LLM is called. An optional LLM could later rewrite the same facts;
  it would never pick the trades.
- **No live data feed and no broker.** Live providers (Stage 6) are not implemented. The provider
  interface is ready for them.

# Trade Intelligence AI — v1.0

A local macOS desktop app for F&O market analysis and **paper** trading signals on Indian (NSE) and US
(NYSE/NASDAQ) instruments.

> **No real orders are ever placed.** V1 has no broker integration. Every trade is a paper trade
> against a simulated or imported price history. The signals come from fixed rules, not from AI
> predictions, and none of the shipped strategies has shown an edge.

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
uv run tia backtest trend_breakout NSE:NIFTY --feed LIVE --timeframe 1h   # backtest on real data
uv run tia backtest pattern_reversal NASDAQ:AAPL --timeframe 15m          # on the simulated market
uv run tia backtest trend_breakout NSE:NIFTY --feed HISTORICAL           # on an imported CSV
```

## Test and check

```bash
cd backend
uv run pytest                 # 74 tests: indicators, patterns, market state, Black-Scholes, calendars,
                              # risk/execution, providers (Yahoo offline), ingestion, data quality,
                              # migrations on populated databases, strategies/backtest, API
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
| **Strategies** | Turn strategies on/off and change their parameters. Each parameter change creates a new strategy version. |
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

- **The live screens still run on the simulated market.** Real data can be fetched, checked and backtested;
  live signals on real data come in V2 Stage C.
- **Simulated market.** The price generator is a regime-switching random walk. Strategies cannot have a
  real edge on it, and win rates of 30–40% at 2:1 reward/risk are what you should expect. Use it to check
  the mechanics, not to judge a strategy.
- **No strategy has passed a real-data test yet.** A first hourly backtest of Trend Breakout on real data
  lost money (profit factor below 1 on NIFTY and SPY). V2 Stage B tests candidates properly.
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

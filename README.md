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
  plus your own history imported from CSV or the free Yahoo Finance download.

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
uv run tia backtest trend_breakout NSE:NIFTY         # quick backtest, prints the summary
uv run tia backtest pattern_reversal NASDAQ:AAPL --timeframe 15m
uv run tia backtest trend_breakout NSE:NIFTY --feed HISTORICAL   # after importing data
```

## Test and check

```bash
cd backend
uv run pytest                 # 59 tests: indicators, patterns, market state, Black-Scholes,
                              # calendars, risk/execution, provider, ingestion, strategies/backtest, API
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
| **Settings & data** | Watchlist, risk limits, paper-trading options, alerts, simulation speed, and data import (CSV / Yahoo). |

The sidebar shows the simulated NSE and NYSE clocks. **Pause**, **Resume** and **Step bar** control the
simulation. By default one simulated 5-minute bar passes every 3 seconds, and closed-market hours are
skipped. A yellow banner is always visible while data is simulated.

### Importing real history

- **CSV** (Settings → Data import): columns `date`/`datetime`/`timestamp`, `open`, `high`, `low`, `close`,
  and optionally `volume`. Timestamps without a timezone are read in the exchange's timezone.
- **Yahoo Finance** (free, unofficial): `cd backend && uv sync --extra yahoo`, then use the Yahoo form.
  NSE symbols get `.NS`; NIFTY and BANKNIFTY map to `^NSEI` and `^NSEBANK`.

Imported data is stored as a separate **HISTORICAL** instrument and never mixed with simulated bars.
Backtests on HISTORICAL data are the only ones not marked *tentative*.

## Configuration and data files

All state lives in `backend/data/` (git-ignored). Set `TIA_DATA_DIR` to use another folder.

| File | Purpose |
|---|---|
| `tia.db` (+ `-wal`, `-shm`) | SQLite database. `TIA_DATABASE_URL` overrides it. |
| `settings.json` | Settings saved from the UI. Delete it to restore the defaults. |
| `holidays.json` | *Optional.* NSE lunar-calendar holidays, which change every year, e.g. `{"IN": ["2027-03-22"], "US": []}`. US holidays are computed. |
| `backend.log` | Backend log when the desktop app starts the backend. |

**Start over:** quit the app, then `rm backend/data/tia.db*`. The next start recreates the schema and the
simulated history. The database in this repository currently contains demo data from a fast-forwarded
run (about 22 signals and 16 closed paper trades).

No API keys or secrets are needed or stored. If a paid data provider is added later, its credentials go
in the macOS Keychain, not in files or code.

## Limitations (V1)

- **Simulated data by default.** The price generator is a regime-switching random walk. Strategies cannot
  have a real edge on it, and win rates of 30–40% at 2:1 reward/risk are what you should expect. Use it to
  check the mechanics, not to judge a strategy.
- **Options are synthetic.** Chains are priced with Black-Scholes from a volatility smile, and the OI is
  made up. Use them for learning the structure only.
- **Contract details are approximate.** Lot sizes (NIFTY 75, BANKNIFTY 35, …), expiry weekdays and cost
  models (₹20 per order + 2 bps of turnover in India; 0.5 bps in the US; 2 bps slippage) are simplified
  defaults. Check them against the current exchange circulars before relying on any number.
- **NSE lunar holidays** must be added to `holidays.json` by hand.
- **Explanations are templates.** No LLM is called. An optional LLM could later rewrite the same facts;
  it would never pick the trades.
- **No live data feed and no broker.** Live providers (Stage 6) are not implemented. The provider
  interface is ready for them.

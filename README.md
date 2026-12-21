# Trade Intelligence AI

A local macOS desktop app for F&O market analysis and **paper** trading signals on Indian (NSE) and US
(NYSE/NASDAQ) instruments.

> **No real orders are ever placed.** There is no broker integration. Every trade is a paper trade,
> against the simulated market or against real, delayed market data. The signals come from fixed rules, not from AI
> predictions, and none of the shipped strategies has passed the research tests on real data
> (see [Research results](#research-results)).

- **Desktop:** Tauri 2 + React 19 + TypeScript, charts by TradingView Lightweight Charts, native
  notifications, and a menu-bar icon (closing the window keeps it running in the background). **Start at
  login** (Settings → Running in the background) opens it hidden in the menu bar when you log in.
- **Backend:** Python 3.12 + FastAPI on `127.0.0.1:8000` (loopback only, no auth), SQLite through
  SQLAlchemy 2 + Alembic, NumPy/Pandas analytics.
- **Data:** two modes. A deterministic simulated market that follows real NSE and US session hours and
  holidays, or real, delayed market data from Yahoo Finance (free, no account), polled as the markets trade.
  Your own CSV files can be imported for research.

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
uv run tia portfolio-test                            # pre-registered test: Trend Following mixed with buy & hold
uv run tia backtest trend_breakout NSE:NIFTY --feed LIVE --timeframe 1h   # backtest on real data
uv run tia backtest pattern_reversal NASDAQ:AAPL --timeframe 15m          # on the simulated market
uv run tia backtest trend_breakout NSE:NIFTY --feed HISTORICAL           # on an imported CSV
```

## Test and check

```bash
cd backend
uv run pytest                 # 113 tests: indicators, patterns, market state, Black-Scholes, calendars,
                              # risk/execution and India charges, providers (Yahoo offline), ingestion,
                              # data quality, migrations on populated databases, strategies/backtest,
                              # research engine (exit rules, no look-ahead, statistics, end-to-end study),
                              # live mode (poll loop, late bars, catch-up, exit rules in the paper engine,
                              # real option chains, simulated/real separation), Zerodha against a fake
                              # Kite (Keychain-only credentials, login, fallback, NSE chains), API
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
| **Signals** | Active and past signals with score, entry/stop/target (or the exit rules when there is no fixed target), sizing per instrument (futures, shares), a written explanation (including estimated costs), score breakdown and an options idea. Real-data signals are marked *proven* or *unproven*, and *missed* when the data came in too late. Paper-trade, cancel or acknowledge a signal. Links look like `#signals/<id>`. |
| **Options chain** | Option chain per expiry with IV, OI and Greeks, plus put/call ratio and max pain. Real (Yahoo, delayed) for US instruments in real-data mode; modelled for NSE and in the simulated market. |
| **Paper trades** | Open positions with unrealized P&L, exit rules, bars held and any exit scheduled for the next open; closed trades, the event log of each trade, manual close. |
| **Performance** | Separate paper accounts for simulated and real data; paper results per strategy (equity curve, win rate, profit factor, average R, drawdown, results by score bucket) and a backtest runner. |
| **Research** | Test a strategy on all real data: in-sample / out-of-sample split, six pass/fail gates and a verdict, equity against buy & hold, results per instrument and per parameter set, and the assumptions. |
| **Strategies** | Turn strategies on/off and change their parameters. Each parameter change creates a new strategy version. Shows each strategy's latest research verdict. |
| **Settings & data** | Data mode (simulated or real), watchlist, risk limits, paper-trading options, alerts, simulation and polling options, costs, real market data (fetch, update, quality report) and CSV import. |

Signals, Paper trades and the Dashboard show the current mode's data by default; a *Simulated / Real data /
Both* switch shows the other. In the simulated market the sidebar shows the simulated NSE and NYSE clocks,
and **Pause**, **Resume** and **Step bar** control the simulation: by default one simulated 5-minute bar
passes every 3 seconds, and closed-market hours are skipped. A yellow banner is always visible while data is
simulated; a blue one in real-data mode.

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

### Real-data mode

**Settings & data → Data mode → Real market data** switches the whole app to real, delayed data. Switching
back and forth is safe: simulated and real-data signals, paper trades, accounts and results are stored
apart and never mixed (including the daily loss limit and the open-position limit).

- **Polling.** While NSE or NYSE is open, the app asks Yahoo for new 5-minute bars every 60 seconds (every
  10 minutes while both are closed). Only completed bars are used. Each new bar goes through the same
  steps as in the simulated market: paper fills and exits, analysis, signal lifecycle, strategies.
  **Poll now** fetches immediately; **Pause** stops polling.
- **Late data.** Yahoo's data is delayed and sometimes arrives late. A bar that arrives more than two bars
  after it ended is still processed, but its signals are stored as **missed**, without alerts: acting on
  them would mean entering at a stale price. The banner shows, per market, whether data is up to date,
  catching up, or late. After a long gap (the app was closed), more than 100 bars are filled in bulk
  without signals.
- **Daily strategies** run once per market, 10 minutes after the close, on the completed daily bar. Their
  signals are for the next session's open, and their paper trades are held overnight (no intraday
  square-off).
- **Proven / unproven.** A strategy is *proven* only when its latest study on that timeframe is APPROVED
  (all six gates) and it runs with the same parameters. Signals of unproven strategies are still recorded
  and can be paper-traded, but they do not raise desktop notifications unless you turn on *On real data,
  also notify for unproven strategies*. Today no strategy is proven (see [Research results](#research-results)).
- **Exit rules.** The paper engine follows each strategy's own rules: fixed stop and target, a trailing
  stop moved at each bar close (k × ATR), an exit condition checked at the close (filled at the next
  open), and a maximum holding time.
- **Sizing by instrument.** For NSE stocks the app sizes the trade as futures and falls back to shares
  (intraday for 5-minute signals, delivery for daily ones) when one lot would risk more than the cap. The
  signal shows each choice with its size, risk and estimated costs.
- **Option chains.** US chains are real Yahoo quotes (bid, ask, last, volume, OI, implied volatility;
  Greeks computed here), refreshed every 15 minutes in session: the 2 nearest expiries plus the first ones
  at least a week and a month out, strikes within ±15% of spot. No free source exists for NSE chains, so
  they stay modelled (Black-Scholes) around the real spot price.

### Zerodha (Kite Connect) for NSE data

Yahoo's NSE data is delayed and has no option chains. With a Zerodha account, the app can read NSE prices and
option chains through Kite Connect instead. Read-only: no order is ever sent.

- **Cost.** Market data needs the paid **Kite Connect** plan, ₹500 a month per API key; the free Personal
  plan has no live or historical market data ([Zerodha's Kite Connect FAQ](https://support.zerodha.com/category/trading-and-markets/general-kite/kite-api/articles/kite-connect-api-faqs),
  checked 2026-12-20).
- **Set-up** (Settings & data → Zerodha): create a Kite Connect app at developers.kite.trade, set its
  redirect URL to `http://127.0.0.1:8000/api/broker/zerodha/callback`, paste the API key and secret, and
  choose *Zerodha* as the NSE data source. The key, the secret and the day's access token are stored in the
  **macOS Keychain** (service "Trade Intelligence AI"), never in files, settings or logs, and no endpoint
  returns them. **Remove** deletes all three.
- **Daily login.** Zerodha ends every session at 6 AM IST. **Log in to Zerodha** opens Zerodha's own login
  page in your browser; after you log in, Zerodha sends the app a one-time code on 127.0.0.1, which it
  exchanges for the day's token. The app only accepts a login it started in the last 10 minutes.
  **Test connection** checks the session and that the key has market data.
- **What changes.** NSE 5-minute, hourly and daily bars come from Zerodha's historical candles; NSE option
  chains are real (bid/ask from market depth, OI, volume; implied volatility solved from the price; the
  two nearest expiries plus the first a week and a month out, strikes within ±7% of spot), and the lot size
  is taken from Zerodha's contract list. US data still comes from Yahoo.
- **Fallback.** Without a valid session (not logged in, expired, revoked), NSE data comes from Yahoo, the
  banner says so, and one alert a day asks you to log in.

### Costs

| | Applied to |
|---|---|
| India futures | ₹20 brokerage per order; STT 0.05% of the sell value; NSE transaction charge 0.00173%; SEBI fee 0.0001%; stamp duty 0.002% of the buy value; GST 18% on brokerage, transaction and SEBI charges |
| India intraday shares | same, with STT 0.025% of the sell value, transaction charge 0.00297%, stamp duty 0.003% |
| India delivery shares | same, with STT 0.1% of buy and sell value, transaction charge 0.00297%, stamp duty 0.015% (₹20 brokerage kept, although many brokers charge none) |
| US | commission-free broker, 0.5 bp of turnover for regulatory fees |
| Everywhere | 2 bps slippage on market fills and stops |

Checked on 2026-12-20. The 2026 Union Budget raised STT on futures sales from 0.02% to 0.05% (and on option
premium sales from 0.1% to 0.15%), from 1 April 2026 according to most sources:
[ICICI Direct](https://www.icicidirect.com/ilearn/futures-and-options/articles/stt-changes-in-budget-2026-what-f-o-traders-should-know),
[Upstox](https://upstox.com/news/personal-finance/tax/explained-how-the-stt-hike-on-equity-futures-and-options-affects-traders-and-investors/article-189260/),
[1 Finance](https://1finance.co.in/blog/stt-futures-options-increased-budget-2026-for-fno-investors/),
[Dhanarthi](https://dhanarthi.com/blog/what-is-stt-securities-transaction-tax). These are secondary
sources; check your broker's contract note. All rates are editable in `settings.json` (`fees.india`).

Research and backtests still use the older bundled rate of 2 bps per side for India. With the new STT,
futures cost about 2.8 bps per side, so research slightly understates futures costs; the research report's
*twice the costs* line covers the difference.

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

The daily strategies added in V2, **Trend Following**, **Pullback in Uptrend** and **Index Trend**, can be
switched on in **Strategies** (they are off by default). Their signals on real data are marked *unproven*.
Index Trend runs only on broad indices and index funds: NIFTY, BANKNIFTY, NIFTY Next 50, NIFTY Financial
Services, SPY, QQQ, IWM and DIA. The last four are in the catalog for it; add them to the watchlist to follow
them live.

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
| Index Trend (8 indices) | 1d | 253 | +0.11 | 1.33 | 0.33 | 0.99 | 0.032 | 5/6 | not approved |

What this says:
- **The two V1 strategies have no edge.** Both lose money out of sample on hourly data and do no better than
  random entries. They stay available on the simulated market for learning the mechanics only.
- **Trend Following and Pullback in Uptrend have a real, modest edge over random timing.** It held up
  out of sample, after costs and at twice the costs. But over 2019–2026 they returned less per unit of risk
  than simply holding the same 12 instruments, so they are not approved. Trend Following also narrowly
  missed the deflated-Sharpe gate (0.949). Their returns are only partly correlated with buy & hold
  (0.51 and 0.26), so they might still be useful *alongside* holding. That is a different question,
  and these gates do not test it.
- **Two pre-registered follow-ups also failed** (rules fixed in advance and each test run once; see
  [docs/PREREGISTRATION.md](docs/PREREGISTRATION.md)):
  - *Index Trend* (trend following on 8 broad indices, with a volatility filter) passed 5 of 6 gates.
    It beats random timing, but its Sharpe was 0.33 vs 0.99 for holding the indices.
  - *Trend Following mixed 50/50 with buy & hold* cut the worst fall from 39% to 24% (2019–2026). Its
    small Sharpe gain (1.31 vs 1.28) was not reliable: it won in only 60% of bootstrap draws (95% was
    needed). It also did worse than holding in 2000–2018. Holding returned +549% over 2019–2026; the
    mix returned +278%.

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

See [docs/V2_PLAN.md](docs/V2_PLAN.md) for what is planned next.

- **Real-data mode is delayed** unless Zerodha is connected for NSE. Yahoo's free data arrives late and is
  sometimes incomplete. Signals are for paper trading and learning, not for placing orders at the quoted
  prices.
- **Zerodha data is polled, not streamed.** The app reads Kite's 5-minute candles each minute, which is
  enough for 5-minute strategies; a WebSocket stream is not used.
- **Simulated market.** The price generator is a regime-switching random walk. Strategies cannot have a
  real edge on it, and win rates of 30–40% at 2:1 reward/risk are what you should expect. Use it to check
  the mechanics, not to judge a strategy.
- **No strategy has passed the research gates** (see [Research results](#research-results)). Treat every
  signal as an illustration, not advice.
- **NSE options are modelled without Zerodha.** Then NSE chains (and all chains in the simulated market) are
  priced with Black-Scholes from a volatility smile, and the OI is made up.
- **Contract details are approximate.** Lot sizes (NIFTY 75, BANKNIFTY 35, …), expiry weekdays and the cost
  model (see [Costs](#costs)) are simplified. Check them against the current exchange circulars before
  relying on any number.
- **Upcoming NSE holidays** must be added to `holidays.json` by hand (past ones are learned from data).
- **Yahoo is unofficial**: it can be delayed, rate-limited or changed without notice, and it occasionally
  skips bars (the quality report shows where).
- **Explanations are templates.** No LLM is called. An optional LLM could later rewrite the same facts;
  it would never pick the trades.
- **No orders.** The Zerodha connection is read-only; no module places, modifies or cancels orders.

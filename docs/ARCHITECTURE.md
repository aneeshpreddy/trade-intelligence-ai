# Architecture notes — Trade Intelligence AI

These notes explain how the app is built and why. Read them before you change the data flow, the schema
or a strategy. The [README](../README.md) covers how to run, test and build the app.

## 1. Overview

```
┌──────────────────────── Tauri app (desktop/) ────────────────────────┐
│  Rust shell (src-tauri/src/lib.rs)                                   │
│   · starts backend/run.sh if :8000 is free, stops it on quit         │
│   · menu-bar icon, close-to-tray, native notifications               │
│  React UI (src/)  ── polls JSON over HTTP ──┐                        │
└─────────────────────────────────────────────┼────────────────────────┘
                                              ▼
┌──────────────── FastAPI on 127.0.0.1:8000 (backend/tia/) ────────────┐
│  api/routes.py  →  services/*  →  models.py (SQLAlchemy)  →  SQLite  │
│                         ▲                                            │
│  FeedEngine (services/feed.py): background task. SIMULATED: one      │
│  simulated 5m bar per tick; LIVE: poll Yahoo (services/live.py).     │
│  Each bar → services/bar_pipeline.py: store → paper → analyze →      │
│  lifecycle → exit rules → strategies                                 │
└──────────────────────────────────────────────────────────────────────┘
```

- **One process owns the data.** The backend is the only writer. The UI is a stateless client: it polls
  `/api/status` every 1.5 s, and the views refetch whenever the simulation clock moves (with 8–15 s
  fallback timers). Alerts are picked up incrementally through `GET /api/alerts?after_id=`.
- **Loopback only, no auth.** uvicorn binds to `127.0.0.1`. CORS allows only the Tauri and Vite origins,
  and the Tauri CSP allows only `connect-src http://127.0.0.1:8000`.
- **Never a real order.** No module talks to a broker. `paper_orders` are filled by the code in
  `execution.py` against stored bars.

## 2. Data flow per bar

`FeedEngine.tick()` advances the global **simulation clock** by 5 minutes, skipping closed sessions,
weekends and holidays per market. Then, for each watched instrument whose session is open, it runs
`_process_instrument`:

1. **Ingest:** `provider.bars_since()` returns the new bar(s), and `upsert_bars` writes them to
   `market_prices` (`ON CONFLICT DO UPDATE`, so re-running is idempotent).
2. **Paper fills:** `paper.process_bar` fills orders that were pending at this bar's open, then checks
   stops and targets of open trades on this bar. On the last bar of a session it squares off intraday
   trades at the close, if that setting is on.
3. **Analyze:** `pipeline.analyze_and_store` recomputes indicators over the last 1000 bars and upserts
   rows from the last stored timestamp onward. It also writes the market state and new candlestick
   patterns, and marks patterns from the previous bar as confirmed or not.
4. **Lifecycle:** `signals.update_lifecycle` cancels or expires ACTIVE signals (see §5).
5. **Strategies:** `signals.run_strategies` evaluates each enabled strategy on the latest closed bar.
   Candidates are scored, sized, explained and stored, and an alert is raised.
6. **Auto paper-trade (opt-in):** when enabled, new ACTIVE signals get a paper order.
7. **After the bar:** `_after_bar` updates the 15m, 1h and 1d aggregates. At session end it analyzes the
   daily timeframe and prunes old option snapshots. Every N bars it stores an
   options-chain snapshot.

Steps 1–7 run in one write transaction per instrument, under a process-wide `write_lock`, so the API
never sees a half-processed bar. If the provider raises an error, the loop retries with exponential
backoff and shows *"Data feed unavailable – retrying in Ns…"*.

**No lookahead.** A signal on bar *t* uses data up to and including the close of *t*. Its entry is
filled at the open of *t+1*. Backtests and research replay history through `research/engine.py`, with the
same strategy code and the same `execution.py` rules, so live paper results and backtests can be compared
directly.

### Real market data (V2 Stage A)

`services/market_data.py` fetches real bars through `providers/yahoo.py`, separately from the per-bar loop:

1. **Sync** (button in Settings, `POST /api/data/sync`, or `tia sync`) runs in a background thread. Per
   instrument and timeframe (1d, 1h, 5m) it fetches only the gap since the last stored bar (the first sync,
   or a *full refresh*, takes Yahoo's whole window). The network call happens outside the write lock;
   storing is one short transaction per timeframe, recorded in `ingestion_runs`.
2. **Normalize:** timestamps become UTC bar-open times (daily bars at the session open); bars outside the
   regular session are dropped; inconsistent high/low are widened; bars whose period has not ended are
   never stored.
3. **Store:** upsert on (instrument, timeframe, ts), never delete, so the 5-minute archive outgrows Yahoo's
   60-day window. 15m is aggregated from 5m; 1h and 1d are Yahoo's own (much longer history).
4. **Analyze:** indicators, patterns and market state for 1d, 1h and 5m.
5. **Learn closures:** weekdays on which most instruments of a market have no daily bar are written to
   `data/holidays_observed.json` and used by the calendar.
6. **Report:** `GET /api/data/quality` (or `tia quality`) lists coverage per timeframe with *warn* issues
   (recent gaps, a session missing most bars, bars on closed days) and *info* notes (old holiday-rule
   differences, single skipped bars, no volume).

### Research (V2 Stage B)

`research/` answers "does this strategy have an edge on real data?" without touching the live loop:

1. **`engine.prepare`** loads an instrument's real bars for one timeframe and analyses them once: the
   indicator frame, patterns, the daily trend known before each session, bars left in each session (rounded
   up, because the session's last bar can be short), and each bar's exchange-local date.
2. **`engine.entries`** collects the strategy's entry signals over the whole history. A per-bar strategy is
   called on a frame truncated at each bar. A `VectorStrategy` computes causal arrays for the whole series in
   one pass, and its live `evaluate` reads the last row of the same arrays. `tests/test_research.py` checks
   that both give the same answer at every bar.
3. **`engine.simulate`** holds one position per instrument. It fills at the next open and voids the entry if
   the open gaps through the stop. Each bar, in order: a pending exit fills at the open, then the stop or
   target (`execution.check_exit`), then the session-end square-off. The trade is marked at the close and the
   trailing stop updated; an exit condition or the time limit then sets an exit for the next open. Results
   are in R (profit ÷ planned risk) net of fees, with a mark-to-market path for daily equity.
4. **`study.run_study`** runs every parameter set of the strategy's `research_grid` on every LIVE
   instrument, splits by date (daily: 2019-01-01; hourly: the middle date) and picks the set with the best
   in-sample Sharpe ratio. It then computes the out-of-sample statistics, the buy-and-hold baseline, the
   random-entry test (`engine.outcome_table`: the R of an entry at every eligible bar with the same stops and
   exits) and the deflated Sharpe ratio (`metrics.py`), and applies the gates.
5. The report is stored in `research_runs` (`POST /api/research` runs it in a background thread; `tia research`
   runs it in the terminal), and the Research tab displays it.

`services/backtest.py` is a thin layer over the same engine: currency sizing, fees in money, the score of
each trade, and the existing output format.

### Real-data mode (V2 Stage C)

`settings.data_mode` picks the feed. `FeedEngine.tick()` calls `sim_tick` (the simulation clock above) or
`live_tick`, and both hand each new 5-minute bar to `bar_pipeline.process_5m_bar`, so the two modes share
every step after ingestion. The run loop polls every `live.poll_seconds` while a market is open (or opened
in the last 30 minutes) and every `live.idle_poll_seconds` otherwise; a mode switch wakes it early and
re-runs `prepare_mode`.

`LiveFeed.poll(now)` (`services/live.py`), per active LIVE instrument:

1. **Progress.** The state key `live_5m_done:<id>` holds the last processed bar. If the newest bar that should
   exist (`market_calendar.latest_complete_bar`, with the provider's grace period) is not newer, nothing is
   fetched.
2. **Fetch** the bars since the marker (network outside the write lock).
3. **Process.** Up to `live.catchup_max_bars` new bars go one by one through `process_5m_bar`. A bar whose
   end is more than `live.stale_bars` bars (plus the grace period) in the past is *late*: it is processed in
   full, but its signals are stored EXPIRED with `status_reason = "missed: …"` and raise no alert. Longer
   gaps go through `_catch_up`: bars stored, paper fills and lifecycle applied, analysis once, no strategies.
4. **Daily step.** After the session's intraday bars are in and `live.daily_delay_min` minutes after the
   close, the 1d and 1h windows are synced and `bar_pipeline.daily_step` runs: daily analysis, exit rules of
   daily trades at each new daily close, then the daily strategies on the latest bar (`daily_done:<id>`).
5. **Options.** US: the real chain from `providers/yahoo_options.py` every 15 minutes in session (or once if
   none is stored), Greeks from Yahoo's implied volatility; NSE: a modelled chain around the real spot.
6. **Freshness** per market (session open, newest expected bar, oldest newest-bar across instruments,
   missing bars, stale) goes into `/api/status` → `feed.live`; the feed state becomes STALE while any market
   is late.

**NSE provider.** Each poll asks `broker.active_provider` for a Kite provider: Zerodha chosen in settings and
a valid session in the Keychain. Otherwise NSE uses Yahoo. A `KiteSessionExpired` during the poll deletes the
session and retries that instrument on Yahoo in the same poll; `feed.live.sources` and `notes` tell the UI.

An error on one instrument is logged and recorded; the poll fails (and the loop backs off) only when every
instrument fails.

**Exit rules in the paper engine.** A signal stores its strategy's `ExitPolicy` and parameters; the paper
trade copies the policy, the timeframe, the initial stop and the sizing vehicle. `paper.process_bar` fills a
`pending_exit` at the open, then checks the stop and the target (none when the policy has no target), then
squares off intraday trades at session end (never trades of the 1d timeframe). `paper.on_bar_close`, called
when a bar of the trade's timeframe closes, counts `bars_held`, moves a trailing stop (`STOP_MOVED`),
evaluates the strategy's exit condition with the signal's own parameters and the time limit, and schedules
an exit for the next open (`EXIT_SCHEDULED`).

**Separate accounts.** `PaperTrade.source` and `Signal.source` say which data they came from. The daily loss
limit, the open-position limit, `/api/performance` paper cards, the paper rows of `strategy_performance`
(`is_tentative` = simulated) and the `data=simulated|real` filter of `/api/signals` and `/api/trades` all
keep the two apart.

## 3. Database tables

All timestamps are stored in **UTC**. A bar's `ts` is its **start** time. Prices use the `Money`
column type (see §6).

| Table | Purpose |
|---|---|
| `instruments` | Tradable symbols: market (IN/US), exchange, type (INDEX/STOCK/ETF), lot size, tick size, `data_feed` (SIMULATED = the simulated market, HISTORICAL = a CSV import, LIVE = real data from a provider) and `has_intraday_volume` (false for NSE indices on Yahoo). Unique on (symbol, exchange, data_feed), so the three kinds of data never mix. |
| `market_prices` | OHLCV bars per (instrument, timeframe, ts). 5m bars come from the provider; 15m/1h/1d are aggregated from 5m, anchored at session open. `source` marks SIMULATED or HISTORICAL. |
| `technical_indicators` | EMA 9/20/50/200, RSI 14, MACD 12/26/9, ATR 14, ADX 14 (+DI/−DI), Bollinger 20/2, session VWAP, 20-bar volume SMA. `calc_version` records which formula produced each row. |
| `candlestick_patterns` | 17 patterns (engulfing, hammer, shooting star, morning/evening star, …) with direction, strength 0–100, and `confirmed`, which is set from the next bar. |
| `market_state` | Per-bar trend state (BULLISH / BEARISH / SIDEWAYS) with a trend score, momentum state and score, and volatility regime, used by the strategies, the scoring and the UI. |
| `option_contracts` | Option contracts per underlying, expiry, strike and type; `is_simulated` is false for real (Yahoo) contracts. |
| `options_snapshot` | Time series of price, IV, OI, volume and Greeks per contract. Snapshots are pruned at session end so the database stays small. |
| `strategies` | Registered strategies with their current parameters, version and enabled flag. |
| `signals` | One trade idea: direction, entry/stop/target, score with a per-factor breakdown, suggested quantity, risk amount, explanation, options idea, status and reason, `valid_until`, and the strategy version that produced it. Since Stage C also the parameters, the `exit_policy`, `proven`, the chosen sizing `vehicle` and all `vehicles` considered; `target_price` is null when the exit rules manage the exit. |
| `paper_orders` | Simulated orders created from a signal (PENDING → FILLED / CANCELED / REJECTED). |
| `paper_trades` | Simulated positions: entry/exit price and time, quantity, fees, gross and net P&L, exit reason (STOP / TARGET / SESSION_END / SIGNAL / TIME / MANUAL, or END_OF_DATA in backtests). Since Stage C also `initial_stop` (R is measured against it while `stop_loss` trails), `timeframe`, `exit_policy`, `bars_held`, `pending_exit` and `vehicle`; `target` may be null. |
| `trade_events` | Audit log for signals and trades: created, filled, canceled, expired, exited, with a message. |
| `strategy_performance` | Metrics per strategy version, currency and run type (PAPER or BACKTEST): trades, wins/losses, win rate, net P&L, profit factor, average R, max drawdown, and in `details` the equity curve and results by score bucket. Each backtest is one row, with `is_tentative` set unless the data was HISTORICAL. P&L is never summed across currencies. |
| `research_runs` | One strategy study: strategy and version, timeframe, verdict (APPROVED / NOT_APPROVED / INSUFFICIENT), the chosen parameters, a `summary` of gates and headline numbers for lists, and the full `report` (per-instrument and per-parameter tables, equity curves, assumptions). |
| `ingestion_runs` | One row per ingestion or import job: provider, kind, rows inserted/updated, status and error. |
| `alerts` | UI notifications (new signal, fill, exit, feed problems). The UI reads them incrementally. |
| `app_state` | Key/value state that has to survive restarts: the simulation clock, the pause flag, and in real-data mode the progress markers `live_5m_done:<id>` and `daily_done:<id>`. |

The schema is defined in `tia/models.py` and versioned with Alembic (`backend/alembic/versions/`). The
backend applies pending migrations at startup. To change the schema, edit the models, then run
`uv run alembic revision --autogenerate -m "..."` and review the generated file. SQLite needs batch mode
for most `ALTER`s, which `env.py` turns on. Batch mode rebuilds the table, which fails on a populated
database while foreign keys are enforced, so `env.py` runs migrations with foreign keys off and checks them
afterwards (`PRAGMA foreign_key_check`). Prefer a plain `op.add_column` when it suffices: SQLite does it in
place. `tests/test_migrations.py` upgrades and downgrades a database that already holds linked rows.

## 4. Backend modules

| Module | Responsibility |
|---|---|
| `config.py` | Settings (Pydantic) stored as JSON in the data directory: data mode, watchlist, risk, fees (with the itemised India charges), alerts, simulation, live polling. |
| `types.py`, `db.py` | `Money` / `UTCDateTime` column types; engine set-up (WAL, `busy_timeout`, foreign keys); `session_scope(write=True)` which takes the write lock. |
| `market_calendar.py` | NSE 09:15–15:30 IST and US 09:30–16:00 ET sessions, holiday rules per year (incl. US 13:00 early closes), user-entered and learned closures, bar start times, next and previous session. |
| `catalog.py` | The instruments you can add to the watchlist, with lot sizes and simulation parameters. |
| `providers/` | `MarketDataProvider` interface (`instruments`, `history`, `bars_since`), `SimulatedProvider`, and `YahooProvider` (ticker mapping, normalization, completed bars only; the download function is injectable, so tests run offline), `yahoo_options.py` (real US option chains: expiry and strike selection, mid or last price), and `kite.py` (Zerodha Kite Connect, read-only: candles through the same normalizer, NSE option chains from quotes). |
| `analytics/` | Pure functions on DataFrames: `indicators.py`, `patterns.py`, `market_state.py`, and `analyze.py`, which runs all three. They have no database access, so they are easy to test and the backtester reuses them. |
| `options/` | Black-Scholes price, Greeks and implied volatility; expiry calendars; synthetic chains with a volatility smile. |
| `strategies/` | `Strategy` base class (timeframes it runs on, research timeframes and grid, `ExitPolicy`), `VectorStrategy` for whole-series rules, the rule sets, and `registry.py`, which syncs them into the `strategies` table. `ExitPolicy` is stored on signals and trades (`to_dict` / `from_dict`). A strategy with `paper_ready = False` would be research-only; all current ones can paper-trade. `universe` (instrument keys) limits where a strategy is researched and run live; Index Trend uses it for its 8 indices. |
| `scoring.py` | The 0–100 score (§5). |
| `risk.py` | Position sizing, sizing per vehicle (`size_vehicles`: futures, intraday or delivery shares, US shares), round-trip costs (`trade_costs`, itemised for India). |
| `execution.py` | Fill and exit rules shared by paper trading and backtests. |
| `explain.py` | The written explanation, built from templates. |
| `services/ingestion.py` | Upserts, aggregation, history seeding, CSV import. |
| `services/market_data.py` | Real-data sync (incremental or full), closure learning, data-quality report. |
| `services/pipeline.py` | Runs the analytics and stores the results incrementally. |
| `services/signals.py` | Signal generation (proven check, vehicles, missed signals), lifecycle and portfolio checks per data kind. |
| `services/paper.py` | Paper orders and trades; exit rules at bar close (`on_bar_close`). |
| `services/bar_pipeline.py` | The per-bar steps both data modes share, and the daily step. |
| `services/live.py` | `LiveFeed`: real-data bootstrap, the wall-clock poll, late bars, catch-up, daily step timing, option chains, freshness. |
| `services/options_service.py` | Option snapshots, latest chain with PCR and max pain, spread idea for a signal. |
| `services/performance.py`, `services/backtest.py` | Metrics, and the single-instrument backtester (on the research engine). |
| `research/engine.py`, `research/metrics.py`, `research/study.py` | Shared simulation engine; Sharpe, drawdown, random-entry test, deflated Sharpe, buy & hold; the study runner, gates and background job. |
| `research/portfolio.py` | The pre-registered portfolio test (Trend Following mixed with buy & hold, `tia portfolio-test`). Its report goes to `docs/results/`, not `research_runs`, so it never changes whether a strategy is proven. |
| `secrets.py`, `services/broker.py` | Keychain storage (`keyring`); the Zerodha login, session expiry and the choice of NSE provider. |
| `services/feed.py` | `FeedEngine`: the run loop, the data-mode switch, the simulation clock and the simulated per-bar loop. |
| `api/` | FastAPI routes under `/api` and request schemas. Interactive docs at `/docs`. |

## 5. Signals

**Strategies are deterministic rules.** Given the same bars and parameters they give the same signals.
V1 ships two:

- **Trend Breakout** (`trend_breakout`): the close breaks the 20-bar high (or low) for the first time; the
  market-state trend agrees; ADX ≥ 20; volume ≥ 1.3× its average; RSI not stretched (< 75 for longs,
  > 25 for shorts). Stop = 1.5 × ATR; target at 2R.
- **Confirmed Pattern Reversal** (`pattern_reversal`): a bullish (bearish) pattern on the previous bar,
  RSI oversold (overbought), price at the lower (upper) Bollinger Band, *and* the current bar confirms
  by closing beyond the pattern. It does not trade against a strong trend.

Neither strategy signals when fewer than 4 bars are left in the session.

**Score (0–100)** is a weighted sum: trend 25, momentum 20, volume 20, volatility 15, pattern 10,
higher-timeframe agreement 10. The weights depend on the strategy's style (trend or reversal). The score
ranks signals; it is **not a probability**. The Performance tab shows results by score bucket so you can
check whether higher scores actually did better.

**Sizing.** Risk per trade is a percentage of the paper equity in that market's currency. Quantity =
risk ÷ |entry − stop|, rounded down to whole lots for NSE (lot size) or whole shares for the US. If
even one lot would risk more than the maximum risk %, the signal is stored as **REJECTED** with the
reason. The portfolio checks (maximum open positions, daily loss limit) block new paper orders.

**Lifecycle.**

```
            ┌─ price hits the stop before entry / trend flips ─→ CANCELED
ACTIVE ─────┼─ valid_until passed / session ended ─────────────→ EXPIRED
            ├─ user cancels ───────────────────────────────────→ CANCELED
            └─ paper order filled ─────────────────────────────→ FILLED  → paper_trade OPEN → CLOSED
REJECTED  (created this way when the risk checks fail)
```

**Explanations** are filled-in templates from `explain.py`. They state the facts the rule used, the
levels, the size, the estimated round-trip cost as a percentage of the risk, and the main risks. No LLM
is called, so they cannot invent reasons. An LLM could be added later to rephrase the same facts, but
never to choose trades.

## 6. Design decisions

- **Money as scaled integers.** `Money` stores `Decimal × 10 000` in an INTEGER column, which avoids
  float rounding in stored prices and P&L and sorts correctly in SQLite. Analytics convert to float64
  arrays when they load data (`load_bars`), because pandas and NumPy are float-based.
- **Aware UTC datetimes everywhere.** `UTCDateTime` refuses naive datetimes. Exchange-local time is only
  used for display and calendar logic.
- **Simulated time, not wall-clock time.** Real markets are closed half the day and on weekends, which
  would leave a demo idle. A persistent simulation clock lets both markets "trade" on demand, with
  Pause/Step controls, while the session rules stay realistic. The generator is seeded per
  (seed, symbol, timestamp), so a bar comes out the same no matter how it is reached.
- **Simulated and real data are separate instruments.** This keeps synthetic and real data out of each
  other's indicators and backtests. Anything computed on SIMULATED data is labelled *tentative*
  (`enums.is_real` decides), and the UI shows a permanent banner while the simulated market runs.
- **Data without volume is handled, not hidden.** When an instrument reports no volume, volume filters
  are skipped (and the signal's reasons say so) and the score's volume factor is neutral.
- **SQLite with WAL + one write lock.** One user and one writer process: WAL gives concurrent reads, and
  a single `RLock` turns writer contention into simple queuing. If this outgrows SQLite, the models are
  plain SQLAlchemy and can move to Postgres.
- **Polling instead of WebSockets.** At one bar every few seconds, a 1.5 s status poll that triggers
  refetches is simple and robust, and it recovers on its own after the backend restarts.
- **Versioned calculations.** Indicator, pattern and market-state rows carry a version string, and a
  strategy's version increases when its parameters change, so every stored signal can be traced to the
  exact rules that produced it.
- **Research measures in R and pools instruments.** R makes NSE and US results comparable without
  currency conversion, and pooling 12 instruments gives enough trades for the statistics. The split is a
  single date, chosen once; the out-of-sample period is read once, for the chosen parameter set only.
  Hourly history is too short (2 years) for walk-forward windows.
- **Gates before alerts.** A strategy has to beat random entries with its own exits (so the exits and the
  market's drift get no credit) and buy & hold on a risk-adjusted basis, and its in-sample Sharpe ratio is
  deflated for the number of parameter sets tried. Results, including failures, are stored and shown.
- **Same execution rules for paper and backtest.** Entry at the next bar's open plus slippage. If the bar
  gaps through the stop, the exit is at the open. If one bar touches both the stop and the target, the
  stop is assumed (conservative).

## 7. Adding things

- **A strategy:** subclass `Strategy` (bar by bar) or `VectorStrategy` (whole series, faster for research)
  in `tia/strategies/`. Define `id`, `name`, `description`, `style`, `default_params`, `timeframes`,
  `research_timeframes`, `research_grid`, and `evaluate(ctx)` or `signals(frame, params)`. Override
  `exit_policy` if it needs more than a fixed stop and target. Register it in `registry.py`, add a test that
  builds bars by hand (see `tests/test_strategies_backtest.py`, `tests/test_research.py`), then run
  `tia research`.
- **A data provider:** implement `MarketDataProvider`. Store its credentials in the macOS Keychain (for
  example with the `keyring` package), never in `settings.json`. Respect its rate limits with
  `RateLimiter`, and give its instruments `data_feed = LIVE`.
- **A live broker:** out of scope until the regulatory requirements (SEBI algo-trading rules in India;
  broker and FINRA rules in the US) have been reviewed. Keep it behind a separate, explicit switch.

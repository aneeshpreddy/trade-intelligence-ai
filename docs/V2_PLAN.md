# V2 plan — real data, tested strategies, live signals

Status (2026-12-20): **Stages A and B done**: real data, then the research module, with every candidate
tested. **No strategy passed the gates** (§4.1). **Stage C built**: real-data mode, tested offline and
against Yahoo on a closed-market day; its first full trading day is still to come (§5). Covers what V1 cannot do: real market data, strategies with evidence
behind them, and live alerts. Orders stay manual: the app tells you about a setup; you decide and place
it in your broker's app.

## 1. Goal and how we judge success

The app should only alert you on strategies that have earned it on real data. A strategy is
**approved for live alerts** only if, on data it was *not* tuned on (out-of-sample), after costs:

| Gate | Threshold |
|---|---|
| Sample size | ≥ 100 trades pooled across instruments (daily strategies), ≥ 30 per instrument shown |
| Profit after costs | profit factor ≥ 1.2 and positive average R |
| Better than luck | beats random entries with the same exits and sizing in ≥ 95% of 1,000 shuffles |
| Better than doing nothing clever | higher risk-adjusted return (Sharpe ratio) than equal-weight buy-and-hold of the same instruments |
| Not fragile | at least 2/3 of the parameter sets tried are profitable out of sample (results per instrument are shown) |
| Multiple testing | every variant tried is counted; the reported Sharpe is deflated for it |

If nothing passes, the app says so and keeps those strategies in paper mode. This is a real
possibility, and it is the honest outcome when it happens.

## 2. What the free data gives us (measured 2026-12-20)

Yahoo Finance via `yfinance`, no account or key:

| | India: NIFTY, BANKNIFTY, NSE stocks | US: SPY, QQQ, stocks |
|---|---|---|
| Daily bars | since 2007 (indices), 1996 (RELIANCE) | since 1993 (SPY) |
| 1-hour bars | last 730 days | last 730 days |
| 5-minute bars | last 60 days | last 60 days |
| 1-minute bars | last 7 days | last 7 days |
| Volume | daily yes; **index intraday volume is always 0** | yes |
| Option chains | **none** | real: all expiries, bid/ask, IV, open interest |
| Freshness during market hours | to be measured on the next trading day | to be measured |

Consequences for the plan:

- **Daily and hourly strategies can be tested properly** (19 years / 2 years). Intraday 5-minute
  strategies cannot: 60 days is too few. The app will **keep every bar it fetches**, so a 5-minute
  archive builds up from now on, and intraday research becomes possible in a few months.
- Volume-based rules need a fallback for NSE indices (use NIFTYBEES / BANKBEES ETF volume as a proxy,
  or skip the volume factor and say so in the explanation).
- **India option chains stay synthetic** (clearly labelled) until a broker is connected (Stage D).
  US chains become real now.
- Yahoo is unofficial and can change or rate-limit. It sits behind the existing provider interface, so
  replacing it with a broker feed later changes one module.

## 3. Architecture changes

```
                     ┌───────────── Settings: data mode ─────────────┐
                     │  SIMULATED (practice, as V1)  │  LIVE (Yahoo)  │
                     └───────────────┬───────────────┴───────┬────────┘
             SimulatedProvider ◄─────┘                       └────► YahooProvider
                    │ sim clock                         wall clock │ poll every ~30–60 s
                    ▼                                             ▼
            ┌──────────────── same per-bar pipeline as V1 ─────────────────┐
            │ store bar → paper fills/exits → analyze → lifecycle →        │
            │ strategies (5m, 1h, 1d) → alerts                             │
            └──────────────────────────────────────────────────────────────┘
                                         ▲
      Research (new, offline) ───────────┘ approves which strategies may alert live
```

**3.1 Data mode.** A setting switches the whole app between SIMULATED and LIVE. Live instruments are
separate database rows (`data_feed = LIVE`), so simulated, imported and live data never mix. The
banner shows which mode is on, and in LIVE mode how old the latest bar is.

**3.2 YahooProvider** (implements the existing `MarketDataProvider`):
- One batched request per market per poll (all watchlist tickers together), rate-limited, with the
  existing exponential backoff.
- **Only completed bars are used**: a 5-minute bar is processed once its end time plus a grace period
  (default 30 s) has passed and it has stopped changing. Signals never fire on a forming bar.
- Today's daily bar is stored only after the session closes.

**3.3 History and archive.**
- On first live start: backfill daily (full history), 1-hour (730 days) and 5-minute (60 days).
- On every later start, and nightly: fetch whatever is missing. As long as the app runs at least once
  every 60 days, the 5-minute archive has no gaps.
- **Mac asleep or app closed:** on wake, missed bars are fetched and analyzed, but signals from bars
  older than the signal's validity window are recorded as *missed*, not alerted.

**3.4 Data quality.**
- Freshness monitor: delay = now − end of the last completed bar, shown in the UI. More than 2 bars
  late marks the feed STALE and suppresses new alerts.
- Gap detection against the trading calendar; bad bars rejected (as in V1). NSE holidays for the
  coming year are checked against the data (a session with no bars is flagged).
- Instrument flag `has_intraday_volume`; volume rules and the score's volume factor adapt.

**3.5 Strategies across timeframes and exit policies.**
- Strategies declare which timeframes they run on (5m, 1h, 1d); the live loop runs each on its bars.
- New **exit policies**, shared by paper trading and the backtester: fixed stop/target (V1), ATR
  trailing stop, exit on a strategy condition (e.g. close below a moving average), and maximum holding
  time. Positions on daily strategies are held across days.

**3.6 Position sizing by vehicle.** A daily stop on one NIFTY futures lot can exceed a ₹10 lakh
account's 1–2% risk limit. Each signal will show sizing for the vehicles that fit: ETF or cash shares
(any quantity), futures (whole lots), or a defined-risk option spread. Costs are modelled per vehicle
(brokerage, STT, exchange charges, stamp duty, GST), checked against current rates when built.

**3.7 Options.**
- US: real chains from Yahoo for watchlist underlyings (nearest expiries), snapshotted every 15 min in
  session. Greeks computed by the existing Black-Scholes code from Yahoo's IV. Snapshots also build a
  history for later option-strategy research.
- India: synthetic, labelled "synthetic" everywhere, until Stage D.

**3.8 Research module** (`tia/research/`, new table `research_runs`, new **Research** tab):
a single-split runner over many instruments, costs included, baselines (buy-and-hold, random entries),
deflated Sharpe, parameter-stability grid, and a report card with pass/fail for each gate in §1.
Only approved strategy versions send live alerts by default; others can be switched on but are labelled
*unproven*.

**3.9 Secrets.** None needed for Yahoo. The broker stage stores keys in the macOS Keychain.

## 4. Strategy development

Candidates with published or long-standing evidence, to be **tested, not assumed**:

| # | Candidate | Timeframe | Why it might work | Notes |
|---|---|---|---|---|
| 1 | Trend following (time-series momentum): long when price is above its long-term average and trending; exit on a trailing stop or trend break | daily | Documented across markets for decades (Moskowitz, Ooi & Pedersen 2012; Faber 2007) | Long/flat for indices first; shorts tested separately |
| 2 | Pullback in an uptrend: short-term oversold (e.g. 2-day RSI) while above the 200-day average; exit on a bounce or after N days | daily | Short-term reversal in equity indices; popular, may have decayed | Many trades, so the statistics are reliable |
| 3 | V1 Trend Breakout and Pattern Reversal, re-tested | 1h (2 yrs), 5m (60 days) | Baseline: shows whether the V1 rules had anything | 5m result is weak evidence only |
| 4 | Opening-range breakout | 5m | Mixed practitioner evidence | Test once ≥ 6 months of 5m archive exists |
| 5 | Defined-risk option selling (volatility risk premium) | daily, US first | Well documented, but with tail risk | Needs the option snapshot history from 3.7 |

**Protocol:** tune only on the in-sample period (daily: up to 2018), test once on out-of-sample
(2019 onward). For hourly data: a single split at the middle date (two years of history is too short for
walk-forward windows). Instruments: NIFTY, BANKNIFTY, RELIANCE, HDFCBANK, INFY, TCS, SPY, QQQ, AAPL,
NVDA, MSFT, TSLA. Every run is stored with its parameters, data range and version, so results can be
reproduced.

### 4.1 Results (Stage B, 2026-12-20)

| Strategy | TF | OOS trades | OOS avg R | OOS PF | OOS Sharpe | B&H Sharpe | Random-entry p | Deflated Sharpe | Gates |
|---|---|---|---|---|---|---|---|---|---|
| 1. Trend Following | 1d | 256 | +0.35 | 2.20 | 0.96 | 1.28 | 0.011 | 0.949 | 4/6 |
| 2. Pullback in Uptrend | 1d | 404 | +0.07 | 1.60 | 0.82 | 1.28 | 0.003 | 0.999 | 5/6 |
| 3. Trend Breakout (V1) | 1d | 258 | +0.08 | 1.14 | 0.30 | 1.28 | 0.22 | 0.05 | 2/6 |
| 3. Pattern Reversal (V1) | 1d | 61 | −0.15 | 0.82 | −0.22 | 1.28 | 0.75 | 0.54 | 0/6 |
| 3. Trend Breakout (V1) | 1h | 372 | −0.08 | 0.85 | −0.96 | 0.37 | 0.13 | 0.00 | 1/6 |
| 3. Pattern Reversal (V1) | 1h | 32 | −0.17 | 0.42 | −1.30 | 0.37 | 0.90 | 0.22 | 0/6 |

- The V1 rules have no edge: they lose out of sample on hourly data and are indistinguishable from random
  entries.
- Candidates 1 and 2 time their entries better than chance (p ≤ 0.011) and stay profitable out of sample,
  even at twice the modelled costs. But they earn less per unit of risk than holding the same instruments,
  which is the gate they fail. Their correlation with buy & hold is 0.51 and 0.26, so a later question
  is whether they improve a portfolio that also holds the index. That needs its own pre-registered test,
  not a relaxed gate.
- The portfolio question was then pre-registered and tested; see §4.2.
- Consequence for Stage C: no strategy is approved for live alerts. Live mode will still run, with every
  signal labelled *unproven*, so the paper record on live data can begin.

### 4.2 Pre-registered follow-ups (2026-12-20)

The rules and pass tests were written in [PREREGISTRATION.md](PREREGISTRATION.md) before any code ran. Each
test was run once.

| Idea | What was tested | Result |
|---|---|---|
| A. Index Trend (`index_trend`) | Trend following on 8 broad indices (4 added: NIFTY Next 50, NIFTY Financial Services, IWM, DIA), with a volatility filter; the standard six gates | Not approved, 5/6. 253 OOS trades, PF 1.33, p = 0.032, deflated Sharpe 0.997, but Sharpe 0.33 vs 0.99 for holding. The filter did not help out of sample. |
| B. Trend Following + buy & hold (`tia portfolio-test`) | 50/50 mix, monthly rebalance, no leverage; four portfolio tests | Failed, 2/4. OOS Sharpe 1.31 vs 1.28 and worst fall 23.7% vs 38.6% passed. Bootstrap 60% (needed 95%) and in-sample Sharpe 0.87 vs 0.94 failed. |

Neither beats holding broad indices on return per unit of risk. Index Trend is in the strategy list (off by
default, *unproven*), and its universe is enforced in research and live signals. The portfolio test is
written to `docs/results/`, not `research_runs`, so it cannot mark a strategy as proven.

## 5. Stages

| Stage | Builds | Done when |
|---|---|---|
| **A. Real data** ✅ | YahooProvider, backfill and archive, data-quality checks, LIVE instruments, volume fallback, learned exchange closures, US early closes. Tests run offline against a fake Yahoo. | Done: 102k real bars for the watchlist; quality report in Settings and `tia quality`. |
| **B. Research and strategies** ✅ | Shared simulation engine with exit policies (trailing stop, exit condition, time limit), strategies declare their timeframes, candidates 1–3, research module, `research_runs`, Research tab and `tia research`. | Done: report cards for all six strategy/timeframe pairs; none passes (§4.1). |
| **C. Live mode** (built) | Data-mode switch, wall-clock live loop, freshness monitor, live alerts for approved strategies, exit policies in the paper engine (so candidates 1–2 can paper-trade), sizing and cost model by vehicle, real US option chains, sleep/wake catch-up. | Built and tested (109 tests; real Yahoo poll, real SPY chain). Still to check: a full trading day on live data. Since no strategy is approved, live signals are all *unproven* and notify only if you opt in. |
| **D. Broker data** (built for Zerodha) | Prices from your broker (the user chose Zerodha Kite Connect), real NSE option chains, keys in the Keychain. | Built and tested against a fake Kite (113 tests). Still to check: a real login and a trading day with your Kite Connect key (paid plan, ₹500/month). |

Out of scope: automatic real-order placement (needs SEBI's retail algo framework via a broker, and a long
clean paper record first).

After Stage C, run it in paper mode on live data for 2–3 months and compare with the backtests before
putting money behind any signal.

### Stage C as built

- `data_mode` in settings: `SIMULATED` or `LIVE`. The feed engine prepares the mode on switch (LIVE:
  activates the watchlist's LIVE instruments and fetches missing history) and wakes early when it changes.
- `services/bar_pipeline.py`: the per-bar steps shared by both modes (store, paper fills/exits, analysis,
  lifecycle, exit rules at the close, strategies, auto paper-trade) and the daily step.
- `services/live.py`: the wall-clock poll. Per instrument a progress marker (`live_5m_done:<id>`) records the
  last processed 5-minute bar; late bars (more than `live.stale_bars` bars after they ended) are processed
  but their signals are stored as missed; gaps above `live.catchup_max_bars` are filled in bulk. The daily
  step runs `live.daily_delay_min` after each close (`daily_done:<id>`). Freshness per market feeds the banner.
- Paper engine: trailing stops, exit conditions and time limits from the strategy's `ExitPolicy`, stored on
  the signal and the trade (migration `0004_live_exits`); exits decided at a close fill at the next open;
  daily trades are not squared off.
- Sizing by vehicle (futures, intraday or delivery shares, US shares) with itemised India charges, checked
  2026-12-20 (STT on futures sales 0.05% after the 2026 budget). Research keeps the bundled 2 bps per side.
- Simulated and real data have separate paper accounts, limits, performance rows and list filters.
- Real US option chains from Yahoo (`providers/yahoo_options.py`) every 15 minutes in session; NSE chains
  stay modelled around the real spot.

### Stage D as built

- `providers/kite.py`: a thin HTTP client for the Kite Connect endpoints the app needs (session, profile,
  instruments, historical candles, quotes; never orders), and `KiteProvider` with Yahoo's interface. Candles
  go through the same normalizer. NSE chains come from the NFO contract list and quotes.
- `secrets.py`: the macOS Keychain through `keyring`; tests use an in-memory store.
- `services/broker.py`: credentials, the daily login (state-checked, 10-minute window, token until 6 AM IST),
  and which provider serves NSE. `settings.broker.india_data` chooses YAHOO or ZERODHA.
- The live poll picks the NSE provider each poll and falls back to Yahoo in the same poll when the session
  ends. Polling candles each minute rather than a WebSocket keeps one code path for both sources.

## 6. Risks and limits

- Yahoo can be delayed, rate-limited or changed without notice; the freshness monitor and backoff
  handle outages, and Stage D removes the dependency for India.
- Passing backtests is necessary, not sufficient: costs, slippage and regime changes make live results
  worse. The paper period in §5 is the real test.
- Leverage: F&O losses can exceed what a stop implies on gaps. Sizing is by risk, and the daily loss
  limit stays on.
- This is software, not financial advice.

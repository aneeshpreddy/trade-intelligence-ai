# Pre-registered strategy tests

Written on **2026-12-20**, before either test below was coded or run. The rules, the parameter sets and the
pass/fail tests are fixed here. Each test is run **once**. Its result is logged at the bottom of this file
whether it passes or fails. If a test fails, the rules are not changed and the test is not run again with
the failure "fixed". A change would be a new idea, with a new entry here written before it is run.

Data: real daily bars in `backend/data/tia.db` (Yahoo), from 2000-01-01, or later where an instrument's
history starts later, to the last close synced (2026-12-18). Costs are the app's current fee and slippage
settings, the same as earlier research runs.

---

## Idea A: Index trend with a volatility filter (`index_trend`)

**Why this might work.** Broad stock indices tend to keep rising during long uptrends and fall hardest in
calm-to-panic transitions. Riding index trends while skipping entries in unusually turbulent periods is a
documented idea (time-series momentum; volatility-managed portfolios). Whether it works here, after costs,
is what the test decides.

**Universe (8 instruments, all broad indices or index funds with listed derivatives):**

| Instrument | Data source | History from |
|---|---|---|
| NSE:NIFTY (NIFTY 50) | Yahoo `^NSEI` | 2007-09 |
| NSE:BANKNIFTY (NIFTY Bank) | Yahoo `^NSEBANK` | 2007-09 |
| NSE:NIFTYNXT50 (NIFTY Next 50), added for this test | Yahoo `^NSMIDCP` | 2007-09 |
| NSE:FINNIFTY (NIFTY Financial Services), added for this test | Yahoo `NIFTY_FIN_SERVICE.NS` | 2011-09 |
| NYSE:SPY (S&P 500 fund) | Yahoo `SPY` | 2000 |
| NASDAQ:QQQ (Nasdaq-100 fund) | Yahoo `QQQ` | 2000 |
| NYSE:IWM (Russell 2000 fund), added for this test | Yahoo `IWM` | 2000-05 |
| NYSE:DIA (Dow Jones fund), added for this test | Yahoo `DIA` | 2000 |

The four added instruments were chosen as the most liquid broad index products in each market that have
listed derivatives and usable Yahoo history. They were picked before any result was seen.

Data note, found while loading the data and before any test ran: Yahoo's NIFTY Financial Services bars for
2011-09 to 2012 are close-only (open = high = low = close on 114 days). They are used as they are. They
fall in the in-sample period, mostly inside the 200-day and one-year warm-up windows.

**Rules (daily bars, long only, one position per instrument):**

1. **Uptrend:** close above its 200-day average AND close above the close 126 trading days earlier.
2. **Entry:** in an uptrend, the close is a new N-day high (above the highest close of the previous N days).
   Buy at the next day's open.
3. **Volatility filter (when on):** skip the entry if 20-day realized volatility (standard deviation of daily
   log returns) is above the 80th percentile of its own readings over the past 252 days, today included.
4. **Stop:** K × ATR(14) below the signal-day close, then trailed at K × ATR below each close, moving up only.
5. **Exit:** the stop is hit, or a close below the 200-day average (sell at the next open).
6. **Sizing:** 1% of equity at risk per trade (the risk is the entry-to-stop distance).

**Parameter sets (8):** N ∈ {20, 50} × K ∈ {3, 4} × volatility filter ∈ {on, off}. As in every study, the set
with the best in-sample (2000–2018) Sharpe ratio is chosen and only that set is judged out of sample
(2019 onwards).

**Pass test:** the standard six research gates, unchanged:

1. At least 100 out-of-sample trades.
2. Out-of-sample profit factor ≥ 1.2 and average R > 0, after costs.
3. Beats random entries with the same exits (p ≤ 0.05).
4. Out-of-sample Sharpe ratio ≥ equal-weight buy & hold of the same 8 instruments.
5. At least 2/3 of the parameter sets profitable out of sample (profit factor > 1).
6. In-sample deflated Sharpe ratio ≥ 0.95.

**Expected risk, stated in advance:** index trends give few trades. The test may fail gate 1 (100 trades).
If it fails only on trade count and looks good otherwise, the verdict is **"promising but unproven"**. The
gate is not loosened.

---

## Idea B: Trend Following as a companion to buy & hold

**Why this might work.** Research run 7 (Trend Following) lost to buy & hold on Sharpe (0.96 vs 1.28) but
had half the worst drawdown (18.8% vs 38.6%). Something that earns less but falls at different times can
still improve a portfolio when mixed with holding. This test checks that claim directly.

**Hold sleeve:** equal weight of the same 12 instruments as run 7 (NIFTY, BANKNIFTY, RELIANCE, HDFCBANK,
INFY, TCS, SPY, QQQ, AAPL, NVDA, MSFT, TSLA): the average of their daily returns, the same buy & hold
benchmark the research gates use. No trading.

**Strategy sleeve:** Trend Following exactly as run 7 chose it: breakout_n 50, trend_n 200, trail_atr 4.0,
1% risk per trade, the same costs. No re-tuning.

- **No leverage:** each open position's exposure is 1% × entry price ÷ stop distance (fixed at entry). When
  the exposures of the positions held on a day add up to more than 100%, that day's strategy return is
  scaled down by 100% ÷ total exposure.

**Mix:** 50% hold sleeve, 50% strategy sleeve, rebalanced back to 50/50 on the first trading day of each
month (weights drift with each sleeve's returns in between).

**Periods:** judged on 2019-01-01 to 2026-12-18 (out of sample). 2000–2018 is a consistency check only.

**Passes only if ALL four hold:**

1. Out-of-sample: blend Sharpe ratio > buy & hold Sharpe ratio.
2. Out-of-sample: blend maximum drawdown ≤ 75% of buy & hold's maximum drawdown.
3. Paired block bootstrap of the out-of-sample days (1,000 draws, 20-day blocks, the same days drawn for
   both): blend Sharpe > buy & hold Sharpe in at least 95% of draws.
4. In-sample (2000–2018): blend Sharpe ratio ≥ buy & hold Sharpe ratio.

Sharpe ratios are annualised from daily returns (252 days). Drawdown is measured the same way as in the
research reports.

**Also reported, not gates:** total returns; 70/30 and 30/70 mixes; India-only and US-only versions.

---

## Results

Both tests were run once, on 2026-12-20, on data through 2026-12-18.

One note on Idea A's run. The study finished, but storing its report failed: the new strategy's database
row was written after the report that points to it, a bug fixed in `study.save`. The study was then run
again to store it. It uses the same data and a fixed random seed, so the second run computes the same
numbers. It was not a second attempt.

### Idea A: Index Trend. **Not approved (5 of 6 gates)**

Research run 10. Chosen set (best in-sample Sharpe): N 20, K 3, volatility filter on.

| Gate | Result | |
|---|---|---|
| ≥ 100 out-of-sample trades | 253 | pass |
| Profit factor ≥ 1.2 and average R > 0 | 1.33, +0.11 R | pass |
| Beats random entries (p ≤ 0.05) | p = 0.032 | pass |
| Sharpe ≥ buy & hold of the 8 indices | **0.33 vs 0.99** | **fail** |
| ≥ 2/3 of sets profitable out of sample | 8 of 8 | pass |
| In-sample deflated Sharpe ≥ 0.95 | 0.997 | pass |

- The rules time index entries better than chance and stayed profitable out of sample at the stated costs and at
  twice the costs (profit factor 1.27). But from 2019 to 2026 holding the eight indices earned about
  three times as much per unit of risk.
- Worst fall out of sample: 21.6% for the strategy vs 43.5% for holding.
- The volatility filter helped in sample and did not out of sample: all four filter-off sets had a higher
  out-of-sample Sharpe (0.36–0.42) than the chosen filter-on set (0.33). None comes close to holding.
- Out of sample by instrument: QQQ, BANKNIFTY, NIFTY, SPY and FINNIFTY were profitable; NIFTY Next 50, IWM
  and DIA lost.
- It failed on return per unit of risk, not on trade count, so the verdict is **not approved**, not
  "promising but unproven".

### Idea B: Trend Following alongside buy & hold. **Failed (2 of 4 tests)**

Report: `docs/results/trend_companion.json` (`uv run tia portfolio-test`). The strategy sleeve made the same
256 out-of-sample trades as research run 7.

| Test | Result | |
|---|---|---|
| Out of sample: blend Sharpe > buy & hold | 1.31 vs 1.28 | pass |
| Out of sample: blend max drawdown ≤ 75% of buy & hold's | 23.7% vs limit 28.9% (buy & hold 38.6%) | pass |
| Bootstrap: blend better in ≥ 95% of draws | **60%** | **fail** |
| In sample: blend Sharpe ≥ buy & hold | **0.87 vs 0.94** | **fail** |

- The 50/50 mix cut the worst fall from 38.6% to 23.7% out of sample with about the same return per unit
  of risk. But the small Sharpe edge (1.31 vs 1.28) is well within luck: the mix won in only 60% of
  resampled histories. In 2000–2018 it did worse than holding.
- The trade-off in money: from 2019 to 2026, holding returned +549%. The 50/50 mix returned +278%.
- Other mixes (reported, not tested): 70% hold / 30% strategy: Sharpe 1.31, worst fall 29.6%, +372%;
  30/70: Sharpe 1.25, worst fall 18.0%, +200%.
- By market, out of sample: India-only mix Sharpe 0.59 vs 0.63 holding (worst fall 23% vs 45%); US-only
  mix 1.26 vs 1.17 (worst fall 28% vs 47%).
- The strategy sleeve's exposure averaged 75% and was capped on 28% of out-of-sample days.

### What the two results say together

Neither idea beats simply holding broad indices on return per unit of risk. Mixing trend following with holding
mostly buys a smaller worst-case fall by giving up return. It is a known, legitimate trade-off, but on this
data it is not an improvement. No strategy is approved.

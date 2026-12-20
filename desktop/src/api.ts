// Typed client for the local FastAPI backend (127.0.0.1 only; nothing leaves the machine).

export const API_BASE: string = import.meta.env.VITE_API_BASE ?? "http://127.0.0.1:8000";

export class ApiError extends Error {
  constructor(public status: number, message: string) {
    super(message);
  }
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  let res: Response;
  try {
    res = await fetch(`${API_BASE}/api${path}`, {
      ...init,
      headers: init?.body instanceof FormData ? init?.headers : { "Content-Type": "application/json", ...init?.headers },
    });
  } catch {
    throw new ApiError(0, "Analysis engine not reachable");
  }
  if (!res.ok) {
    let msg = res.statusText;
    try {
      const body = await res.json();
      msg = typeof body.detail === "string" ? body.detail : JSON.stringify(body.detail ?? body);
    } catch {
      /* keep statusText */
    }
    throw new ApiError(res.status, msg);
  }
  return res.json() as Promise<T>;
}

export const get = <T,>(path: string) => request<T>(path);
export const post = <T,>(path: string, body?: unknown) =>
  request<T>(path, { method: "POST", body: body instanceof FormData ? body : JSON.stringify(body ?? {}) });
export const put = <T,>(path: string, body: unknown) => request<T>(path, { method: "PUT", body: JSON.stringify(body) });
export const patch = <T,>(path: string, body: unknown) => request<T>(path, { method: "PATCH", body: JSON.stringify(body) });
export const del = <T,>(path: string) => request<T>(path, { method: "DELETE" });

// ---- types ------------------------------------------------------------------------------------------
export type Market = "IN" | "US";
export type Direction = "LONG" | "SHORT";
export type Timeframe = "5m" | "15m" | "1h" | "1d";

export interface MarketFreshness {
  market: Market;
  session_open: boolean;
  latest_expected: string | null;
  last_bar: string | null;
  missing_bars: number;
  stale: boolean;
}

export interface LiveStatus {
  markets: Partial<Record<Market, MarketFreshness>>;
  last_poll_at: string | null;
  bars_processed: number;
  errors: string[];
  /** market -> where its bars come from */
  sources: Partial<Record<Market, "yahoo" | "zerodha">>;
  notes: string[];
}

export type DataMode = "SIMULATED" | "LIVE";

export interface FeedStatus {
  state: "STARTING" | "SEEDING" | "RUNNING" | "PAUSED" | "RETRYING" | "STALE";
  message: string;
  mode: DataMode;
  live: LiveStatus | null;
  /** SIMULATED: the simulated clock. LIVE: the time of the last poll. */
  sim_time: string | null;
  open_markets: Market[];
  last_tick_at: string | null;
  ticks: number;
  consecutive_failures: number;
  next_retry_in_s: number | null;
  last_error: string | null;
  seed_progress: string | null;
}

export interface Status {
  feed: FeedStatus;
  counts: { active_signals: number; open_trades: number; bars: number };
  data_mode: DataMode;
  real_orders: boolean;
}

export interface Instrument {
  id: number;
  key: string;
  symbol: string;
  name: string;
  exchange: string;
  market: Market;
  type: string;
  currency: "INR" | "USD";
  timezone: string;
  lot_size: number;
  data_feed: "SIMULATED" | "HISTORICAL" | "LIVE";
  is_active: boolean;
  has_derivatives: boolean;
  has_intraday_volume?: boolean;
  bars?: number;
  on_watchlist?: boolean;
}

export interface WatchItem extends Instrument {
  price: number | null;
  last_bar_ts: string | null;
  prev_close: number | null;
  change: number | null;
  change_pct: number | null;
  trend_state: string | null;
  trend_score: number | null;
  momentum: string | null;
  volatility: string | null;
  rsi: number | null;
  active_signals: number;
  open_trades: number;
  market_open: boolean;
  seeding: boolean;
}

export interface Point {
  time: number;
  value: number;
}

export interface ChartData {
  instrument: Instrument;
  timeframe: Timeframe;
  bars: { time: number; open: number; high: number; low: number; close: number; volume: number }[];
  overlays: Record<string, Point[]>;
  oscillators: Record<string, Point[]>;
  patterns: { time: number; name: string; direction: string; strength: number; confirmed: boolean | null }[];
  signals: { id: number; time: number; direction: Direction; status: string; entry: number; stop: number; target: number | null }[];
  trades: {
    id: number; direction: Direction; status: string; entry_time: number; entry: number;
    exit_time: number | null; exit: number | null; stop: number; target: number | null;
  }[];
}

export interface Analysis {
  instrument: Instrument;
  timeframe: Timeframe;
  indicators: Record<string, number | string | null> | null;
  state: {
    ts: string; trend_state: string; trend_score: number; momentum: string; momentum_score: number;
    volatility: string; volatility_pct: number | null;
  } | null;
  daily_trend: { state: string | null; score: number | null };
  patterns: { ts: string; name: string; direction: string; strength: number; confirmed: boolean | null }[];
}

export interface OptionsIdea {
  structure: string; expiry: string; long_strike: number; short_strike: number; option_type: string;
  net_debit: number; multiplier: number; max_loss: number; max_profit: number; breakeven: number; summary: string;
  simulated?: boolean;
}

/** Which data a list shows: the app's current mode by default. */
export type DataFilter = "simulated" | "real" | "all";
export const dataQuery = (d: DataFilter) => (d === "all" ? "" : `&data=${d}`);

export interface Signal {
  id: number;
  instrument_id: number;
  symbol: string;
  key: string;
  market: Market;
  currency: "INR" | "USD";
  strategy_id: string;
  strategy_version: number;
  timeframe: Timeframe;
  ts: string;
  direction: Direction;
  entry_price: number;
  stop_loss: number;
  /** null: no fixed target, the exit rules manage the trade */
  target_price: number | null;
  suggested_qty: number;
  risk_amount: number;
  score: number;
  score_breakdown: Record<string, number> & { facts?: Record<string, number | string> };
  explanation: string;
  options_idea: OptionsIdea | null;
  status: "ACTIVE" | "FILLED" | "CANCELED" | "EXPIRED" | "REJECTED";
  status_reason: string | null;
  valid_until: string;
  source: string;
  acknowledged: boolean;
  /** passed the research gates with these parameters */
  proven: boolean;
  exit_rules: string;
  vehicle: string | null;
  vehicles: Vehicle[] | null;
  events?: { ts: string; type: string; message: string }[];
}

export interface Vehicle {
  vehicle: "FUTURES" | "CASH_INTRADAY" | "CASH_DELIVERY" | "SHARES";
  label: string;
  unit: string;
  ok: boolean;
  qty: number;
  lots: number | null;
  risk_amount: number;
  risk_pct: number;
  reason: string | null;
  est_costs: number;
  cost_r: number | null;
}

export interface Trade {
  id: number;
  signal_id: number | null;
  instrument_id: number;
  symbol: string;
  market: Market;
  strategy_id: string | null;
  direction: Direction;
  status: "OPEN" | "CLOSED";
  entry_time: string;
  exit_time: string | null;
  entry_price: number;
  exit_price: number | null;
  quantity: number;
  stop_loss: number;
  target: number | null;
  initial_stop: number | null;
  timeframe: Timeframe | null;
  exit_rules: string;
  bars_held: number;
  /** an exit decided at a bar close, filled at the next open */
  pending_exit: string | null;
  vehicle: string | null;
  gross_pnl: number | null;
  fees: number;
  net_pnl: number | null;
  exit_reason: string | null;
  currency: "INR" | "USD";
  source: string;
  last_price?: number;
  unrealized_pnl?: number;
}

export interface OptionLeg {
  contract_id: number; price: number; bid: number; ask: number; volume: number; oi: number; oi_change: number;
  iv: number; delta: number; gamma: number; theta: number; vega: number;
}

export interface OptionChain {
  instrument: Instrument;
  ts: string;
  expiry: string;
  expiries: string[];
  spot: number;
  rows: { strike: number; CE?: OptionLeg; PE?: OptionLeg }[];
  pcr: number | null;
  max_pain: number | null;
  simulated: boolean;
}

export interface StrategyInfo {
  id: string;
  name: string;
  description: string;
  parameters: Record<string, number | boolean>;
  defaults: Record<string, number | boolean>;
  version: number;
  enabled: boolean;
  style: string;
  updated_at: string;
  signal_counts: Record<string, number>;
  timeframes: string[];
  research_timeframes: string[];
  paper_ready: boolean;
  research: ResearchBrief | null;
}

export type Verdict = "APPROVED" | "NOT_APPROVED" | "INSUFFICIENT";

export interface ResearchBrief {
  id: number;
  strategy_id: string;
  strategy_version: number;
  timeframe: string;
  verdict: Verdict;
  params: Record<string, number | boolean>;
  created_at: string;
  gates_passed: number;
  gates_total: number;
  oos_trades: number | null;
  oos_avg_r: number | null;
  oos_profit_factor: number | null;
  oos_sharpe: number | null;
  instruments: number | null;
}

export interface TradeStats {
  trades: number;
  win_rate: number | null;
  avg_r: number | null;
  total_r: number | null;
  profit_factor: number | null;
  avg_win_r: number | null;
  avg_loss_r: number | null;
}

export interface SeriesStats {
  sharpe: number | null;
  annual_return: number | null;
  max_drawdown: number | null;
  volatility: number | null;
}

export interface Gate {
  id: string;
  label: string;
  passed: boolean;
  value: unknown;
}

export interface ResearchReport {
  strategy_id: string;
  strategy_name: string;
  strategy_version: number;
  timeframe: string;
  verdict: Verdict;
  params: Record<string, number | boolean>;
  exit_policy: string;
  split_date: string;
  period: { from: string; to: string };
  instruments: number;
  skipped: string[];
  gates: Gate[];
  is: TradeStats & SeriesStats;
  oos: TradeStats & SeriesStats;
  buy_hold: { is: SeriesStats; oos: SeriesStats };
  correlation_to_buy_hold: number | null;
  permutation_p: number | null;
  deflated_sharpe: number | null;
  cost_stress: { avg_r: number | null; profit_factor: number | null };
  equity: { strategy: { date: string; value: number }[]; buy_hold: { date: string; value: number }[]; buy_hold_scale: number };
  per_instrument: { instrument: string; market: Market; bars: number; from: string; to: string; is: TradeStats; oos: TradeStats; exits: Record<string, number> }[];
  grid: { params: Record<string, number | boolean>; chosen: boolean; is_sharpe: number | null; oos_sharpe: number | null; is: TradeStats; oos: TradeStats }[];
  assumptions: string[];
  created_at: string;
}

export interface ResearchRunFull extends ResearchBrief {
  report: ResearchReport;
}

export interface ResearchStatus {
  state: "IDLE" | "RUNNING" | "DONE" | "FAILED";
  message: string;
  strategy_id: string | null;
  timeframe: string | null;
  started_at: string | null;
  finished_at: string | null;
  run_id: number | null;
  verdict: Verdict | null;
}

export interface PerfRun {
  id: number;
  strategy_id: string;
  strategy_version: number;
  run_type: "BACKTEST" | "PAPER";
  instrument_id: number | null;
  instrument: string | null;
  timeframe: string | null;
  currency: string;
  period_start: string | null;
  period_end: string | null;
  total_trades: number;
  wins: number;
  losses: number;
  win_rate: number;
  net_pnl: number;
  profit_factor: number | null;
  max_drawdown: number;
  max_drawdown_pct: number;
  avg_r: number | null;
  data_source: string;
  is_tentative: boolean;
  created_at: string;
  details?: {
    equity_curve: { time: number; equity: number }[];
    score_buckets?: Record<string, { trades: number; wins: number; win_rate: number }>;
    trades?: BacktestTrade[];
  };
}

export interface BacktestTrade {
  direction: Direction; entry_time: string; entry_price: number; exit_time: string | null; exit_price: number;
  exit_reason: string | null; qty: number; net_pnl: number; fees: number; score: number;
}

export interface Performance {
  paper: {
    currency: "INR" | "USD"; data: "SIMULATED" | "REAL"; starting_equity: number; equity: number; closed_trades: number; win_rate: number | null;
    net_pnl: number; equity_curve: Point[];
  }[];
  runs: PerfRun[];
}

export interface BacktestResult extends Omit<PerfRun, "details" | "run_type" | "created_at" | "strategy_version" | "instrument"> {
  instrument: string;
  bars: number;
  params: Record<string, number | boolean>;
  equity_curve: { time: number; equity: number }[];
  score_buckets: Record<string, { trades: number; wins: number; win_rate: number }>;
  trades: BacktestTrade[];
}

export interface AlertItem {
  id: number;
  level: "INFO" | "SIGNAL" | "TRADE" | "WARNING" | "ERROR";
  title: string;
  body: string;
  ref_type: string | null;
  ref_id: number | null;
  notify: boolean;
  created_at: string;
}

export interface Settings {
  data_mode: DataMode;
  watchlist: string[];
  auto_paper_trade: boolean;
  square_off_intraday: boolean;
  signal_valid_bars: number;
  risk: {
    equity_inr: number; equity_usd: number; risk_per_trade_pct: number; max_risk_per_trade_pct: number;
    daily_loss_limit_pct: number; max_open_positions: number;
  };
  alerts: { notify_new_signals: boolean; notify_trades: boolean; sound: boolean; min_score: number; notify_unproven: boolean };
  simulation: { seconds_per_bar: number; seed: number; history_days: number; options_every_n_bars: number };
  broker: { india_data: "YAHOO" | "ZERODHA" };
  live: { poll_seconds: number; idle_poll_seconds: number; stale_bars: number; daily_delay_min: number; catchup_max_bars: number };
  fees: {
    in_flat_per_order: number; in_bps_turnover: number; us_flat_per_order: number; us_bps_turnover: number;
    slippage_bps: number;
    india: Record<string, number>;
  };
  risk_free_rate_in: number;
  risk_free_rate_us: number;
}

export interface IngestionRun {
  id: number; provider: string; source: string; kind: string; instrument_id: number | null; timeframe: string | null;
  started_at: string; finished_at: string | null; status: string; rows_received: number; rows_inserted: number;
  error: string | null;
}

export interface QualityIssue { level: "warn" | "info"; text: string }

export interface TfQuality {
  timeframe: "1d" | "1h" | "5m"; bars: number; first?: string; last?: string; last_bar_age_min?: number;
  status: "OK" | "CHECK" | "EMPTY"; issues: QualityIssue[];
}

export interface InstrumentQuality {
  instrument_id: number; key: string; symbol: string; market: Market; is_active: boolean;
  has_intraday_volume: boolean; timeframes: TfQuality[];
}

export interface SyncStatus {
  state: "IDLE" | "RUNNING" | "DONE" | "FAILED"; message: string; progress: string | null;
  started_at: string | null; finished_at: string | null; errors: string[]; learned_closures: Record<string, number>;
  results: { instrument: string; timeframes: Record<string, { received: number; new: number }>; errors: string[] }[];
}

/** Zerodha (Kite Connect) connection. Credentials and tokens are never sent to the UI. */
export interface ZerodhaStatus {
  configured: boolean;
  api_key_hint: string | null;
  logged_in: boolean;
  user_id: string | null;
  login_at: string | null;
  expires_at: string | null;
  redirect_url: string;
  in_use: boolean;
  last_error: string | null;
}

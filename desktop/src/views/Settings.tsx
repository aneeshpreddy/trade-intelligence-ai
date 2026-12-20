import { useEffect, useState, type ReactNode } from "react";
import { get, post, put, type IngestionRun, type Instrument, type Settings as S } from "../api";
import { Chip, Panel } from "../components/ui";
import { usePoll } from "../hooks";
import { ensurePermission, notify } from "../notify";
import { RealData } from "./RealData";
import { Background } from "./Background";
import { Zerodha } from "./Zerodha";

export function Settings({ onSaved }: { onSaved: () => void }) {
  const remote = usePoll<S>(() => get("/settings"), 60000);
  const catalog = usePoll<Instrument[]>(() => get("/catalog"), 60000);
  const [s, setS] = useState<S | null>(null);
  const [msg, setMsg] = useState<string | null>(null);
  useEffect(() => {
    if (remote.data && !s) setS(remote.data);
  }, [remote.data, s]);
  if (!s) return <div className="view"><p className="muted">Loading…</p></div>;

  const dirty = JSON.stringify(s) !== JSON.stringify(remote.data);
  const set = <K extends keyof S>(k: K, v: S[K]) => setS({ ...s, [k]: v });
  const save = async () => {
    setMsg(null);
    try {
      const saved = await put<S>("/settings", s);
      setS(saved);
      remote.refresh();
      onSaved();
      setMsg("Saved");
    } catch (e) {
      setMsg(e instanceof Error ? e.message : String(e));
    }
  };
  const numField = (label: string, value: number, onChange: (v: number) => void, hint?: string, step = "any") => (
    <label className="field">
      <span>{label}</span>
      <input type="number" step={step} value={value} onChange={(e) => onChange(Number(e.target.value))} />
      {hint && <small>{hint}</small>}
    </label>
  );

  return (
    <div className="view">
      <div className="view-head">
        <h1>Settings</h1>
        <span className="spacer" />
        {msg && <span className="muted">{msg}</span>}
        <button className="btn" disabled={!dirty} onClick={() => setS(remote.data)}>Revert</button>
        <button className="btn primary" disabled={!dirty} onClick={save}>Save settings</button>
      </div>
      <div style={{ display: "grid", gap: 12 }}>
        <Panel title="Data mode" actions={s.data_mode === "LIVE" ? <Chip kind="up">REAL DATA</Chip> : <Chip kind="sim">SIMULATED</Chip>}>
          <div className="mode-pick">
            <label className={`mode-card ${s.data_mode === "SIMULATED" ? "on" : ""}`}>
              <input type="radio" name="mode" checked={s.data_mode === "SIMULATED"} onChange={() => set("data_mode", "SIMULATED")} />
              <div>
                <b>Simulated practice market</b>
                <p className="muted">Generated prices on a fast clock. Good for learning the app; results say nothing about real markets.</p>
              </div>
            </label>
            <label className={`mode-card ${s.data_mode === "LIVE" ? "on" : ""}`}>
              <input type="radio" name="mode" checked={s.data_mode === "LIVE"} onChange={() => set("data_mode", "LIVE")} />
              <div>
                <b>Real market data (Yahoo, delayed)</b>
                <p className="muted">
                  Polls 5-minute bars for the watchlist while NSE and NYSE are open; daily strategies run after the close. Yahoo's
                  data is delayed and sometimes arrives late, so signals do too: use them for paper trading and
                  learning, not for placing orders. Real US option chains; NSE chains stay modelled.
                </p>
              </div>
            </label>
          </div>
          {s.data_mode === "LIVE" && (
            <div className="form-grid" style={{ marginTop: 10 }}>
              {numField("Poll every (seconds)", s.live.poll_seconds, (v) => set("live", { ...s.live, poll_seconds: v }), "While a market is open (15–600)")}
              {numField("Poll when closed (seconds)", s.live.idle_poll_seconds, (v) => set("live", { ...s.live, idle_poll_seconds: v }), "60–3600")}
              {numField("Stale after (bars late)", s.live.stale_bars, (v) => set("live", { ...s.live, stale_bars: v }), "Signals from later bars are stored as missed, no alert", "1")}
              {numField("Daily run delay (minutes)", s.live.daily_delay_min, (v) => set("live", { ...s.live, daily_delay_min: v }), "After the close, before daily bars are read")}
              {numField("Bulk catch-up above (bars)", s.live.catchup_max_bars, (v) => set("live", { ...s.live, catchup_max_bars: v }), "Longer gaps are filled without signals", "1")}
            </div>
          )}
          <p className="faint" style={{ marginBottom: 0 }}>
            Simulated and real-data signals, trades and results are kept apart. Switching takes effect on save; the first switch to
            real data fetches history for the watchlist, which can take a minute.
          </p>
        </Panel>

        <Zerodha s={s} set={(b) => set("broker", b)} />

        <Background />

        <Panel title="Watchlist">
          <div className="form-grid">
            {catalog.data?.map((i) => (
              <label key={i.key} className="check">
                <input
                  type="checkbox"
                  checked={s.watchlist.includes(i.key)}
                  onChange={(e) => set("watchlist", e.target.checked ? [...s.watchlist, i.key] : s.watchlist.filter((k) => k !== i.key))}
                />
                <b>{i.symbol}</b> <span className="faint">{i.exchange} · {i.name}</span>
              </label>
            ))}
          </div>
          <p className="faint" style={{ marginBottom: 0 }}>
            {s.data_mode === "LIVE"
              ? "New instruments get their real history fetched on the next poll after save."
              : "New instruments get simulated history generated in the background on save."}
          </p>
        </Panel>

        <Panel title="Risk limits (paper account)">
          <div className="form-grid">
            {numField("Equity INR", s.risk.equity_inr, (v) => set("risk", { ...s.risk, equity_inr: v }))}
            {numField("Equity USD", s.risk.equity_usd, (v) => set("risk", { ...s.risk, equity_usd: v }))}
            {numField("Risk per trade %", s.risk.risk_per_trade_pct, (v) => set("risk", { ...s.risk, risk_per_trade_pct: v }), "Target loss at the stop")}
            {numField("Max risk per trade %", s.risk.max_risk_per_trade_pct, (v) => set("risk", { ...s.risk, max_risk_per_trade_pct: v }), "Signals needing more are rejected")}
            {numField("Daily loss limit %", s.risk.daily_loss_limit_pct, (v) => set("risk", { ...s.risk, daily_loss_limit_pct: v }), "Blocks new paper trades for the day")}
            {numField("Max open positions", s.risk.max_open_positions, (v) => set("risk", { ...s.risk, max_open_positions: v }), undefined, "1")}
          </div>
        </Panel>

        <Panel title="Signals & paper trading">
          <div className="form-grid">
            <label className="check"><input type="checkbox" checked={s.auto_paper_trade} onChange={(e) => set("auto_paper_trade", e.target.checked)} /> Auto paper-trade new ACTIVE signals</label>
            <label className="check"><input type="checkbox" checked={s.square_off_intraday} onChange={(e) => set("square_off_intraday", e.target.checked)} /> Square off intraday trades at session end</label>
            {numField("Signal valid for (bars)", s.signal_valid_bars, (v) => set("signal_valid_bars", v), undefined, "1")}
          </div>
        </Panel>

        <Panel title="Alerts">
          <div className="form-grid">
            <label className="check"><input type="checkbox" checked={s.alerts.notify_new_signals} onChange={(e) => set("alerts", { ...s.alerts, notify_new_signals: e.target.checked })} /> Notify on new signals</label>
            <label className="check"><input type="checkbox" checked={s.alerts.notify_trades} onChange={(e) => set("alerts", { ...s.alerts, notify_trades: e.target.checked })} /> Notify on paper fills and exits</label>
            <label className="check"><input type="checkbox" checked={s.alerts.sound} onChange={(e) => set("alerts", { ...s.alerts, sound: e.target.checked })} /> Sound</label>
            {numField("Minimum score to notify", s.alerts.min_score, (v) => set("alerts", { ...s.alerts, min_score: v }))}
            <label className="check" title="A strategy is proven when its latest study on real data passed every research gate with the same parameters">
              <input type="checkbox" checked={s.alerts.notify_unproven} onChange={(e) => set("alerts", { ...s.alerts, notify_unproven: e.target.checked })} />
              On real data, also notify for unproven strategies
            </label>
          </div>
          <div className="actions">
            <button className="btn" onClick={async () => { await ensurePermission(); notify("Trade Intelligence AI", "Notifications are working."); }}>Send test notification</button>
          </div>
        </Panel>

        <Panel title="Simulation" actions={<Chip kind="sim">SIMULATED FEED</Chip>}>
          <div className="form-grid">
            {numField("Seconds per 5m bar", s.simulation.seconds_per_bar, (v) => set("simulation", { ...s.simulation, seconds_per_bar: v }), "Lower = faster simulated market")}
            {numField("Option chain every N bars", s.simulation.options_every_n_bars, (v) => set("simulation", { ...s.simulation, options_every_n_bars: v }), undefined, "1")}
            {numField("History days (new instruments)", s.simulation.history_days, (v) => set("simulation", { ...s.simulation, history_days: v }), undefined, "1")}
            {numField("Random seed", s.simulation.seed, (v) => set("simulation", { ...s.simulation, seed: v }), "Applies after restart", "1")}
          </div>
        </Panel>

        <Panel title="Costs (approximate)" actions={<span className="faint">India futures and cash trades use itemised charges (STT 0.05% on futures sales, checked Dec 2026)</span>}>
          <div className="form-grid">
            {numField("India: flat ₹ per order", s.fees.in_flat_per_order, (v) => set("fees", { ...s.fees, in_flat_per_order: v }))}
            {numField("India: bps of turnover", s.fees.in_bps_turnover, (v) => set("fees", { ...s.fees, in_bps_turnover: v }), "STT, exchange, GST, stamp duty")}
            {numField("US: flat $ per order", s.fees.us_flat_per_order, (v) => set("fees", { ...s.fees, us_flat_per_order: v }))}
            {numField("US: bps of turnover", s.fees.us_bps_turnover, (v) => set("fees", { ...s.fees, us_bps_turnover: v }))}
            {numField("Slippage bps", s.fees.slippage_bps, (v) => set("fees", { ...s.fees, slippage_bps: v }), "Applied to market fills and stops")}
          </div>
        </Panel>

        <RealData />

        <DataImport />
      </div>
    </div>
  );
}

function DataImport() {
  const runs = usePoll<IngestionRun[]>(() => get("/ingestion-runs?limit=12"), 30000);
  const [file, setFile] = useState<File | null>(null);
  const [symbol, setSymbol] = useState("");
  const [exchange, setExchange] = useState("NSE");
  const [tf, setTf] = useState("1d");
  const [msg, setMsg] = useState<ReactNode>(null);
  const [busy, setBusy] = useState(false);

  const done = (r: { rows_received: number; rows_inserted: number; instrument: Instrument }) => {
    setMsg(<>Imported {r.instrument.key}: {r.rows_inserted} new of {r.rows_received} rows. Backtest it from Performance.</>);
    runs.refresh();
  };
  const fail = (e: unknown) => setMsg(<span className="error-text">{e instanceof Error ? e.message : String(e)}</span>);

  const uploadCsv = async () => {
    if (!file || !symbol) return;
    setBusy(true);
    const fd = new FormData();
    fd.append("file", file);
    fd.append("symbol", symbol);
    fd.append("exchange", exchange);
    fd.append("timeframe", tf);
    try {
      done(await post("/import/csv", fd));
    } catch (e) {
      fail(e);
    } finally {
      setBusy(false);
    }
  };
  return (
    <Panel title="Import a CSV file">
      <p className="muted" style={{ marginTop: 0 }}>
        For data Yahoo does not have (another source, longer intraday history). Imported bars are stored as a separate HISTORICAL
        instrument. Columns: date (or datetime), open, high, low, close, volume. Times without a zone are read in the exchange's
        timezone.
      </p>
      <div style={{ display: "flex", gap: 10, alignItems: "end", flexWrap: "wrap" }}>
        <label className="field"><span>Symbol</span><input type="text" value={symbol} placeholder="RELIANCE" onChange={(e) => setSymbol(e.target.value.toUpperCase())} /></label>
        <label className="field"><span>Exchange</span>
          <select value={exchange} onChange={(e) => setExchange(e.target.value)}>{["NSE", "NYSE", "NASDAQ"].map((x) => <option key={x}>{x}</option>)}</select>
        </label>
        <label className="field"><span>Timeframe</span>
          <select value={tf} onChange={(e) => setTf(e.target.value)}><option>1d</option><option>5m</option></select>
        </label>
        <label className="field"><span>CSV file</span><input type="file" accept=".csv,text/csv" onChange={(e) => setFile(e.target.files?.[0] ?? null)} /></label>
        <button className="btn primary" disabled={busy || !file || !symbol} onClick={uploadCsv}>Import CSV</button>
      </div>
      {msg && <p>{msg}</p>}
      <div className="section-title">Recent ingestion runs</div>
      <table className="grid">
        <thead><tr><th>#</th><th>Kind</th><th>Provider</th><th>Source</th><th>TF</th><th className="r">Received</th><th className="r">Inserted</th><th>Status</th></tr></thead>
        <tbody>
          {runs.data?.map((r) => (
            <tr key={r.id}>
              <td className="num faint">{r.id}</td><td>{r.kind}</td><td className="muted">{r.provider}</td><td>{r.source}</td>
              <td className="muted">{r.timeframe}</td><td className="num r">{r.rows_received}</td><td className="num r">{r.rows_inserted}</td>
              <td><Chip kind={r.status === "OK" ? "up" : r.status === "FAILED" ? "down" : ""}>{r.status}</Chip></td>
            </tr>
          ))}
        </tbody>
      </table>
    </Panel>
  );
}

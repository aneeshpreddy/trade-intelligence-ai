import { useState } from "react";
import { get, post, type BacktestResult, type Instrument, type Performance as Perf, type PerfRun, type StrategyInfo } from "../api";
import { EquityChart } from "../components/LineChart";
import { Chip, Empty, Panel } from "../components/ui";
import { money, num, pnlClass, strategyName } from "../format";
import { usePoll } from "../hooks";

export function Performance({ tick, live }: { tick: string | null; live: boolean }) {
  const perf = usePoll<Perf>(() => get("/performance"), 20000, [tick]);
  const [shown, setShown] = useState<PerfRun | BacktestResult | null>(null);

  const openRun = async (id: number) => setShown(await get<PerfRun>(`/performance/${id}`));

  return (
    <div className="view">
      <div className="view-head">
        <h1>Performance</h1>
        <span className="muted">Paper results and backtests. Anything computed on simulated data is tentative.</span>
      </div>
      <div className="cards">
        {[...(perf.data?.paper ?? [])].sort((a, b) => Number((b.data === "REAL") === live) - Number((a.data === "REAL") === live)).map((p) => (
          <Panel
            key={`${p.data}-${p.currency}`}
            title={`Paper account · ${p.currency}${p.data === "REAL" ? " · real data" : ""}`}
            actions={p.data === "REAL" ? <Chip kind="up">REAL DATA</Chip> : <Chip kind="sim">SIMULATED</Chip>}
          >
            <div className="stats" style={{ marginBottom: 10 }}>
              <div className="stat"><div className="label">Equity</div><div className="value">{money(p.equity, p.currency, 0)}</div></div>
              <div className="stat"><div className="label">Net P&amp;L</div><div className={`value ${pnlClass(p.net_pnl)}`}>{money(p.net_pnl, p.currency, 0)}</div></div>
              <div className="stat"><div className="label">Trades</div><div className="value">{p.closed_trades}</div></div>
              <div className="stat"><div className="label">Win rate</div><div className="value">{p.win_rate === null ? "—" : `${p.win_rate}%`}</div></div>
            </div>
            {p.equity_curve.length > 1 ? <EquityChart points={p.equity_curve} base={p.starting_equity} height={150} /> : <Empty>The equity curve appears after the first closed trade.</Empty>}
          </Panel>
        ))}
      </div>
      <div style={{ height: 12 }} />
      <BacktestRunner onResult={(r) => { setShown(r); perf.refresh(); }} />
      <div style={{ height: 12 }} />
      {shown && <RunDetail run={shown} onClose={() => setShown(null)} />}
      {shown && <div style={{ height: 12 }} />}
      <Panel title="Strategy performance log" flush>
        {perf.data?.runs.length === 0 ? <Empty>No runs yet. Run a backtest above, or close a paper trade.</Empty> : (
          <table className="grid">
            <thead><tr>
              <th>Type</th><th>Strategy</th><th>Instrument</th><th>TF</th><th className="r">Trades</th><th className="r">Win %</th>
              <th className="r">Profit factor</th><th className="r">Avg R</th><th className="r">Max DD</th><th className="r">Net P&amp;L</th><th>Data</th>
            </tr></thead>
            <tbody>
              {perf.data?.runs.map((r) => (
                <tr key={r.id} className="clickable" onClick={() => openRun(r.id)}>
                  <td><Chip kind={r.run_type === "PAPER" ? "OPEN" : "ACTIVE"}>{r.run_type}</Chip></td>
                  <td>{strategyName(r.strategy_id)} <span className="faint">v{r.strategy_version}</span></td>
                  <td>{r.instrument ?? `all ${r.currency}`}</td>
                  <td className="muted">{r.timeframe ?? "—"}</td>
                  <td className="num r">{r.total_trades}</td>
                  <td className="num r">{num(r.win_rate, 1)}</td>
                  <td className="num r">{num(r.profit_factor, 2)}</td>
                  <td className="num r">{num(r.avg_r, 2)}</td>
                  <td className="num r">{num(r.max_drawdown_pct, 1)}%</td>
                  <td className={`num r ${pnlClass(r.net_pnl)}`}>{money(r.net_pnl, r.currency, 0)}</td>
                  <td>{r.is_tentative ? <Chip kind="sim">TENTATIVE</Chip> : <Chip kind="up">REAL DATA</Chip>}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </Panel>
    </div>
  );
}

function BacktestRunner({ onResult }: { onResult: (r: BacktestResult) => void }) {
  const strategies = usePoll<StrategyInfo[]>(() => get("/strategies"), 60000);
  const insts = usePoll<Instrument[]>(() => get("/instruments"), 30000);
  const [sid, setSid] = useState("trend_breakout");
  const [iid, setIid] = useState<number | null>(null);
  const [tf, setTf] = useState("5m");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const usable = (insts.data ?? []).filter((i) => (i.bars ?? 0) > 0);
  const inst = iid ?? usable[0]?.id ?? null;

  const run = async () => {
    if (!inst) return;
    setBusy(true);
    setErr(null);
    try {
      onResult(await post<BacktestResult>("/backtests", { strategy_id: sid, instrument_id: inst, timeframe: tf }));
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };

  return (
    <Panel title="Backtest">
      <div style={{ display: "flex", gap: 10, alignItems: "end", flexWrap: "wrap" }}>
        <label className="field"><span>Strategy</span>
          <select value={sid} onChange={(e) => setSid(e.target.value)}>
            {strategies.data?.map((s) => <option key={s.id} value={s.id}>{s.name} (v{s.version})</option>)}
          </select>
        </label>
        <label className="field"><span>Instrument</span>
          <select value={inst ?? ""} onChange={(e) => setIid(Number(e.target.value))}>
            {usable.map((i) => <option key={i.id} value={i.id}>{i.key} · {i.data_feed} · {i.bars} bars</option>)}
          </select>
        </label>
        <label className="field"><span>Timeframe</span>
          <select value={tf} onChange={(e) => setTf(e.target.value)}>
            {["5m", "15m", "1h", "1d"].map((x) => <option key={x}>{x}</option>)}
          </select>
        </label>
        <button className="btn primary" disabled={busy || !inst} onClick={run}>{busy ? "Running…" : "Run backtest"}</button>
        <span className="faint" style={{ fontSize: 12, maxWidth: 460 }}>
          Bar-by-bar replay with no look-ahead: signals at a bar's close enter at the next bar's open, with fees and slippage
          from Settings. Uses the strategy's saved parameters.
        </span>
      </div>
      {err && <p className="error-text">{err}</p>}
    </Panel>
  );
}

function RunDetail({ run, onClose }: { run: PerfRun | BacktestResult; onClose: () => void }) {
  const curve = "equity_curve" in run ? run.equity_curve : run.details?.equity_curve ?? [];
  const buckets = "score_buckets" in run ? run.score_buckets : run.details?.score_buckets ?? {};
  const trades = "trades" in run ? run.trades : run.details?.trades ?? [];
  const start = curve.length ? curve[0].equity - (trades[0]?.net_pnl ?? 0) : 0;
  return (
    <Panel
      title={<>{strategyName(run.strategy_id)} · {run.instrument ?? ""} · {run.timeframe} {run.is_tentative ? <Chip kind="sim">TENTATIVE · simulated data</Chip> : <Chip kind="up">real data</Chip>}</>}
      actions={<button className="btn small" onClick={onClose}>Close</button>}
    >
      <div className="stats" style={{ marginBottom: 12 }}>
        <div className="stat"><div className="label">Trades</div><div className="value">{run.total_trades}</div></div>
        <div className="stat"><div className="label">Win rate</div><div className="value">{num(run.win_rate, 1)}%</div></div>
        <div className="stat"><div className="label">Profit factor</div><div className="value">{num(run.profit_factor, 2)}</div></div>
        <div className="stat"><div className="label">Avg R</div><div className="value">{num(run.avg_r, 2)}</div></div>
        <div className="stat"><div className="label">Max drawdown</div><div className="value down">{num(run.max_drawdown_pct, 1)}%</div></div>
        <div className="stat"><div className="label">Net P&amp;L</div><div className={`value ${pnlClass(run.net_pnl)}`}>{money(run.net_pnl, run.currency, 0)}</div></div>
      </div>
      {curve.length > 1 && <EquityChart points={curve.map((p) => ({ time: p.time, value: p.equity }))} base={start} height={200} />}
      <div style={{ display: "grid", gridTemplateColumns: "280px 1fr", gap: 16, marginTop: 12 }}>
        <div>
          <div className="section-title" style={{ marginTop: 0 }}>Score calibration</div>
          <table className="grid">
            <thead><tr><th>Score</th><th className="r">Trades</th><th className="r">Win %</th></tr></thead>
            <tbody>
              {Object.entries(buckets).map(([b, v]) => (
                <tr key={b}><td className="num">{b}</td><td className="num r">{v.trades}</td><td className="num r">{v.win_rate}</td></tr>
              ))}
            </tbody>
          </table>
          <p className="faint" style={{ fontSize: 11 }}>If higher score buckets don't win more often, the score isn't ranking well for this setup.</p>
        </div>
        <div style={{ maxHeight: 260, overflow: "auto" }}>
          <div className="section-title" style={{ marginTop: 0 }}>Trades (latest {Math.min(trades.length, 200)})</div>
          <table className="grid">
            <thead><tr><th>Entry</th><th>Side</th><th className="r">Entry px</th><th className="r">Exit px</th><th>Exit</th><th className="r">Score</th><th className="r">Net</th></tr></thead>
            <tbody>
              {trades.slice().reverse().map((t, n) => (
                <tr key={n}>
                  <td className="num">{t.entry_time.slice(0, 16).replace("T", " ")}</td>
                  <td><Chip kind={t.direction}>{t.direction}</Chip></td>
                  <td className="num r">{num(t.entry_price)}</td>
                  <td className="num r">{num(t.exit_price)}</td>
                  <td className="muted">{t.exit_reason}</td>
                  <td className="num r">{t.score.toFixed(0)}</td>
                  <td className={`num r ${pnlClass(t.net_pnl)}`}>{money(t.net_pnl, run.currency, 0)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>
    </Panel>
  );
}

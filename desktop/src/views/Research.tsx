import { useEffect, useMemo, useRef, useState } from "react";
import {
  get, post,
  type Gate, type ResearchBrief, type ResearchReport, type ResearchRunFull, type ResearchStatus, type StrategyInfo,
  type TradeStats, type Verdict,
} from "../api";
import { CompareChart } from "../components/LineChart";
import { Chip, Empty, Panel } from "../components/ui";
import { num, strategyName } from "../format";
import { usePoll } from "../hooks";

const VERDICT: Record<Verdict, { kind: string; text: string }> = {
  APPROVED: { kind: "up", text: "APPROVED" },
  NOT_APPROVED: { kind: "down", text: "NOT APPROVED" },
  INSUFFICIENT: { kind: "sim", text: "TOO FEW TRADES" },
};
const TF_LABEL: Record<string, string> = { "1d": "Daily", "1h": "Hourly" };

export function VerdictChip({ v }: { v: Verdict }) {
  return <Chip kind={VERDICT[v].kind}>{VERDICT[v].text}</Chip>;
}

function pct(v: number | null | undefined, digits = 1) {
  return v === null || v === undefined ? "—" : `${(v * 100).toFixed(digits)}%`;
}

function day(iso: string) {
  return new Date(iso.length === 10 ? `${iso}T00:00:00` : iso).toLocaleDateString(undefined, { day: "numeric", month: "short", year: "numeric" });
}

function gateValue(g: Gate): string {
  const v = g.value;
  if (v === null || v === undefined) return "—";
  if (typeof v === "number") {
    if (g.id === "robust") return pct(v, 0);
    return Number.isInteger(v) ? String(v) : v.toFixed(3);
  }
  if (typeof v === "object") {
    return Object.entries(v as Record<string, number | null>)
      .map(([k, x]) => `${k.replace(/_/g, " ")} ${x === null ? "—" : x}`)
      .join(" · ");
  }
  return String(v);
}

function params(p: Record<string, number | boolean>) {
  return Object.entries(p).map(([k, v]) => `${k.replace(/_/g, " ")} ${v}`).join(" · ");
}

/** Research: run a strategy study on all real data and read the verdict, gates and evidence. */
export function Research() {
  const strategies = usePoll<StrategyInfo[]>(() => get("/strategies"), 60000);
  const runs = usePoll<ResearchBrief[]>(() => get("/research/runs"), 60000);
  const status = usePoll<ResearchStatus>(() => get("/research/status"), 1500);
  const [sid, setSid] = useState("trend_following");
  const [tf, setTf] = useState("1d");
  const [shown, setShown] = useState<ResearchRunFull | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const wasRunning = useRef(false);

  const state = status.data?.state;
  const runId = status.data?.run_id ?? null;
  const refreshRuns = runs.refresh;
  const refreshStrategies = strategies.refresh;
  useEffect(() => {
    if (wasRunning.current && state !== "RUNNING") {
      refreshRuns();
      refreshStrategies();
      if (state === "DONE" && runId) open(runId);
    }
    wasRunning.current = state === "RUNNING";
  }, [state, runId, refreshRuns, refreshStrategies]);

  const strat = strategies.data?.find((s) => s.id === sid);
  const tfs = strat?.research_timeframes ?? ["1d"];
  useEffect(() => {
    if (!tfs.includes(tf)) setTf(tfs[0]);
  }, [tfs, tf]);

  async function open(id: number) {
    setShown(await get<ResearchRunFull>(`/research/runs/${id}`));
  }

  const start = async () => {
    setErr(null);
    try {
      await post("/research", { strategy_id: sid, timeframe: tf });
      await status.refresh();
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    }
  };

  const running = state === "RUNNING";
  return (
    <div className="view">
      <div className="view-head">
        <h1>Research</h1>
        <span className="muted">
          Does a strategy have an edge on real data, after costs, on data it was not tuned on? APPROVED means it survived
          these tests on the past, not that it will make money.
        </span>
      </div>

      <Panel title="Run a study">
        <div className="form-grid" style={{ alignItems: "end" }}>
          <label className="field">
            <span>Strategy</span>
            <select value={sid} onChange={(e) => setSid(e.target.value)} disabled={running}>
              {strategies.data?.map((s) => <option key={s.id} value={s.id}>{s.name}</option>)}
            </select>
          </label>
          <label className="field">
            <span>Timeframe</span>
            <select value={tf} onChange={(e) => setTf(e.target.value)} disabled={running}>
              {tfs.map((t) => <option key={t} value={t}>{TF_LABEL[t] ?? t}</option>)}
            </select>
          </label>
          <div>
            <button className="btn primary" disabled={running || !strategies.data} onClick={start}>
              {running ? "Running…" : "Run study"}
            </button>
          </div>
        </div>
        <p className="muted" style={{ marginBottom: 0 }}>
          Uses every instrument with real data (Settings &amp; data → Real market data). Each parameter set in the strategy's
          research grid is tested; the best one before the split date is then checked once on the later data.
          {strat && <> {strat.description}</>}
        </p>
        {status.data && status.data.state !== "IDLE" && (
          <p className={status.data.state === "FAILED" ? "error-text" : "faint"} style={{ marginBottom: 0 }}>
            {status.data.strategy_id && `${strategyName(status.data.strategy_id)} · ${status.data.timeframe}: `}{status.data.message}
          </p>
        )}
        {err && <p className="error-text" style={{ marginBottom: 0 }}>{err}</p>}
      </Panel>

      <div style={{ height: 12 }} />
      <Panel title="Studies" flush>
        {!runs.data?.length ? <Empty>No studies yet. Run one above.</Empty> : (
          <table className="grid">
            <thead><tr>
              <th>Strategy</th><th>TF</th><th>Verdict</th><th className="r">Gates</th><th className="r">OOS trades</th>
              <th className="r">OOS avg R</th><th className="r">OOS profit factor</th><th className="r">OOS Sharpe</th><th>Run</th>
            </tr></thead>
            <tbody>
              {runs.data.map((r) => (
                <tr key={r.id} className={`clickable ${shown?.id === r.id ? "selected" : ""}`} onClick={() => open(r.id)}>
                  <td>{strategyName(r.strategy_id)} <span className="faint">v{r.strategy_version}</span></td>
                  <td className="muted">{r.timeframe}</td>
                  <td><VerdictChip v={r.verdict} /></td>
                  <td className="num r">{r.gates_passed}/{r.gates_total}</td>
                  <td className="num r">{r.oos_trades ?? "—"}</td>
                  <td className="num r">{num(r.oos_avg_r, 3)}</td>
                  <td className="num r">{num(r.oos_profit_factor, 2)}</td>
                  <td className="num r">{num(r.oos_sharpe, 2)}</td>
                  <td className="faint">{day(r.created_at)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </Panel>

      {shown && <><div style={{ height: 12 }} /><Report r={shown.report} onClose={() => setShown(null)} /></>}
    </div>
  );
}

function StatRow({ label, is, oos, fmt }: { label: string; is: number | null | undefined; oos: number | null | undefined; fmt: (v: number | null | undefined) => string }) {
  return <tr><td className="muted">{label}</td><td className="num r">{fmt(is)}</td><td className="num r">{fmt(oos)}</td></tr>;
}

function TradeCells({ t }: { t: TradeStats }) {
  return (
    <>
      <td className="num r">{t.trades}</td>
      <td className="num r">{num(t.avg_r, 3)}</td>
      <td className="num r">{num(t.profit_factor, 2)}</td>
    </>
  );
}

function Report({ r, onClose }: { r: ResearchReport; onClose: () => void }) {
  const marker = useMemo(() => ({ date: r.split_date, text: "out of sample →" }), [r.split_date]);
  const n2 = (v: number | null | undefined) => num(v, 2);
  const n3 = (v: number | null | undefined) => num(v, 3);
  return (
    <Panel
      title={<>{r.strategy_name} · {TF_LABEL[r.timeframe] ?? r.timeframe} <VerdictChip v={r.verdict} /></>}
      actions={<button className="btn small" onClick={onClose}>Close</button>}
    >
      <p className="muted" style={{ marginTop: 0 }}>
        {r.instruments} instruments with real data, {day(r.period.from)} → {day(r.period.to)}. In-sample before{" "}
        {day(r.split_date)}, out-of-sample after. Chosen parameters: <span className="mono">{params(r.params)}</span> ({r.exit_policy}).
      </p>
      {r.verdict === "APPROVED" && (
        <div className="notice" style={{ marginBottom: 12 }}>
          Passing these tests is necessary, not sufficient. Paper-trade it before trusting it: past edges fade, and real F&amp;O
          costs (spreads, rollovers, margin) are higher than modelled.
        </div>
      )}

      <div className="research-grid">
        <div>
          <h3 className="sub">Gates</h3>
          <ul className="gates">
            {r.gates.map((g) => (
              <li key={g.id} className={g.passed ? "pass" : "fail"}>
                <span className="mark">{g.passed ? "✓" : "✗"}</span>
                <span>{g.label}<div className="faint mono">{gateValue(g)}</div></span>
              </li>
            ))}
          </ul>
        </div>
        <div>
          <h3 className="sub">In-sample vs out-of-sample</h3>
          <table className="grid compact">
            <thead><tr><th></th><th className="r">In-sample</th><th className="r">Out-of-sample</th></tr></thead>
            <tbody>
              <StatRow label="Trades" is={r.is.trades} oos={r.oos.trades} fmt={(v) => (v ?? "—").toString()} />
              <StatRow label="Win rate" is={r.is.win_rate} oos={r.oos.win_rate} fmt={(v) => pct(v)} />
              <StatRow label="Average R" is={r.is.avg_r} oos={r.oos.avg_r} fmt={n3} />
              <StatRow label="Profit factor" is={r.is.profit_factor} oos={r.oos.profit_factor} fmt={n2} />
              <StatRow label="Sharpe ratio (1% risk/trade)" is={r.is.sharpe} oos={r.oos.sharpe} fmt={n2} />
              <StatRow label="Buy & hold Sharpe ratio" is={r.buy_hold.is.sharpe} oos={r.buy_hold.oos.sharpe} fmt={n2} />
              <StatRow label="Return per year" is={r.is.annual_return} oos={r.oos.annual_return} fmt={(v) => pct(v)} />
              <StatRow label="Max drawdown" is={r.is.max_drawdown} oos={r.oos.max_drawdown} fmt={(v) => pct(v)} />
            </tbody>
          </table>
          <div className="stats" style={{ marginTop: 10 }}>
            <div className="stat"><div className="label">Random-entry p</div><div className="value">{num(r.permutation_p, 3)}</div></div>
            <div className="stat"><div className="label">Deflated Sharpe</div><div className="value">{num(r.deflated_sharpe, 3)}</div></div>
            <div className="stat"><div className="label">OOS at 2× costs</div><div className="value">{num(r.cost_stress.avg_r, 3)} R · PF {num(r.cost_stress.profit_factor, 2)}</div></div>
            <div className="stat"><div className="label">Correlation to B&amp;H</div><div className="value">{num(r.correlation_to_buy_hold, 2)}</div></div>
          </div>
        </div>
      </div>

      <h3 className="sub">Cumulative return at 1% risk per trade vs. buy &amp; hold</h3>
      <CompareChart a={r.equity.strategy} b={r.equity.buy_hold} aLabel="strategy" bLabel="buy & hold (same volatility)" marker={marker} />
      <p className="faint" style={{ marginTop: 4 }}>
        Buy &amp; hold is scaled ×{r.equity.buy_hold_scale} to the strategy's volatility, so the lines compare return per unit of risk.
      </p>

      <h3 className="sub">By instrument (chosen parameters)</h3>
      <table className="grid compact">
        <thead><tr>
          <th>Instrument</th><th>Data</th>
          <th className="r">IS trades</th><th className="r">IS avg R</th><th className="r">IS PF</th>
          <th className="r">OOS trades</th><th className="r">OOS avg R</th><th className="r">OOS PF</th><th>OOS exits</th>
        </tr></thead>
        <tbody>
          {r.per_instrument.map((p) => (
            <tr key={p.instrument}>
              <td>{p.instrument}</td>
              <td className="faint">{p.from.slice(0, 4)}–{p.to.slice(0, 4)}</td>
              <TradeCells t={p.is} />
              <TradeCells t={p.oos} />
              <td className="faint">{Object.entries(p.exits).map(([k, n]) => `${k.toLowerCase().replace(/_/g, " ")} ${n}`).join(" · ")}</td>
            </tr>
          ))}
        </tbody>
      </table>

      <h3 className="sub">Every parameter set tried</h3>
      <table className="grid compact">
        <thead><tr>
          <th>Parameters</th><th className="r">IS Sharpe</th><th className="r">IS trades</th><th className="r">IS avg R</th>
          <th className="r">OOS Sharpe</th><th className="r">OOS trades</th><th className="r">OOS avg R</th><th className="r">OOS PF</th>
        </tr></thead>
        <tbody>
          {r.grid.map((g, i) => (
            <tr key={i} className={g.chosen ? "selected" : ""}>
              <td className="mono">{params(g.params)} {g.chosen && <Chip kind="ACTIVE">CHOSEN</Chip>}</td>
              <td className="num r">{num(g.is_sharpe, 2)}</td>
              <td className="num r">{g.is.trades}</td>
              <td className="num r">{num(g.is.avg_r, 3)}</td>
              <td className="num r">{num(g.oos_sharpe, 2)}</td>
              <td className="num r">{g.oos.trades}</td>
              <td className="num r">{num(g.oos.avg_r, 3)}</td>
              <td className="num r">{num(g.oos.profit_factor, 2)}</td>
            </tr>
          ))}
        </tbody>
      </table>

      <h3 className="sub">Assumptions</h3>
      <ul className="muted assumptions">
        {r.assumptions.map((a) => <li key={a}>{a}</li>)}
        {r.skipped.map((s) => <li key={s} className="faint">Skipped {s}</li>)}
      </ul>
    </Panel>
  );
}

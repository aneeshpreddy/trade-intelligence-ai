import { useState } from "react";
import { dataQuery, get, post, type Signal } from "../api";
import { Chip, DATA_FILTER, DATA_LABELS, Empty, Panel, Seg, defaultDataLabel, type DataLabel } from "../components/ui";
import { TZ, marketTime, money, num, strategyName, tzLabel } from "../format";
import { usePoll } from "../hooks";

const FILTERS = ["Active", "Filled", "Closed out", "Rejected", "All"] as const;
type Filter = (typeof FILTERS)[number];
const STATUS: Record<Filter, string> = {
  Active: "ACTIVE",
  Filled: "FILLED",
  "Closed out": "CANCELED,EXPIRED",
  Rejected: "REJECTED",
  All: "",
};

export function Signals({ openId, setOpenId, tick, live }: { openId: number | null; setOpenId: (id: number | null) => void; tick: string | null; live: boolean }) {
  const [filter, setFilter] = useState<Filter>("All");
  const [picked, setData] = useState<DataLabel | null>(null); // null: follow the app's data mode
  const data = picked ?? defaultDataLabel(live);
  const list = usePoll<Signal[]>(
    () => get(`/signals?limit=300${STATUS[filter] ? `&status=${STATUS[filter]}` : ""}${dataQuery(DATA_FILTER[data])}`), 10000, [filter, data, tick]);
  const detail = usePoll<Signal | null>(() => (openId ? get(`/signals/${openId}`) : Promise.resolve(null)), 10000, [openId, tick]);

  return (
    <div className="view">
      <div className="view-head">
        <h1>Signals</h1>
        <span className="muted">Hypothetical until you paper-trade them. Scores rank signals; they are not probabilities.</span>
        <span className="spacer" />
        <Seg value={data} options={DATA_LABELS} onChange={setData} />
        <Seg value={filter} options={FILTERS} onChange={setFilter} />
      </div>
      <div className="signals-layout">
        <Panel flush>
          <table className="grid">
            <thead>
              <tr>
                <th>#</th><th>Time</th><th>Symbol</th><th>Side</th><th>Strategy</th><th className="r">Entry</th>
                <th className="r">Stop</th><th className="r">Target</th><th className="r">Qty</th><th className="r">Score</th><th>Status</th>
              </tr>
            </thead>
            <tbody>
              {list.data?.map((s) => (
                <tr key={s.id} className={`clickable ${s.id === openId ? "selected" : ""}`} onClick={() => setOpenId(s.id)}>
                  <td className="num faint">{s.id}</td>
                  <td className="num">{marketTime(s.ts, TZ[s.market])} <span className="faint">{tzLabel(TZ[s.market])}</span></td>
                  <td><b>{s.symbol}</b></td>
                  <td><Chip kind={s.direction}>{s.direction}</Chip></td>
                  <td className="muted">{strategyName(s.strategy_id)} {s.source !== "SIMULATED" && !s.proven && <Chip kind="sim">UNPROVEN</Chip>}</td>
                  <td className="num r">{num(s.entry_price)}</td>
                  <td className="num r down">{num(s.stop_loss)}</td>
                  <td className={`num r ${s.target_price === null ? "faint" : "up"}`}>{s.target_price === null ? "trailing" : num(s.target_price)}</td>
                  <td className="num r">{s.suggested_qty || "—"}</td>
                  <td className="num r"><b>{s.score.toFixed(0)}</b></td>
                  <td><Chip kind={s.status}>{s.status_reason?.startsWith("missed:") ? "MISSED" : s.status}</Chip></td>
                </tr>
              ))}
            </tbody>
          </table>
          {list.data?.length === 0 && <Empty>No signals in this view.</Empty>}
        </Panel>
        <div className="detail">
          {detail.data ? <SignalDetail s={detail.data} onChange={() => { detail.refresh(); list.refresh(); }} /> : <Panel title="Signal"><Empty>Select a signal to see why it was generated.</Empty></Panel>}
        </div>
      </div>
    </div>
  );
}

export function SignalDetail({ s, onChange }: { s: Signal; onChange: () => void }) {
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<string | null>(null);
  const tz = TZ[s.market];
  const act = async (path: string) => {
    setBusy(true);
    setMsg(null);
    try {
      const r = await post<{ note?: string }>(`/signals/${s.id}/${path}`);
      setMsg(r.note ?? "Done");
      onChange();
    } catch (e) {
      setMsg(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };
  const rr = s.target_price === null ? null : Math.abs(s.target_price - s.entry_price) / Math.abs(s.entry_price - s.stop_loss || 1);
  const real = s.source !== "SIMULATED";
  const factors = Object.entries(s.score_breakdown).filter(([k]) => k !== "facts") as [string, number][];
  const max: Record<string, number> = { trend: 25, momentum: 20, volume: 20, volatility: 15, pattern: 10, higher_tf: 10 };

  return (
    <Panel
      title={<>Signal #{s.id} <Chip kind={s.status}>{s.status}</Chip></>}
      actions={<span className="faint mono">{strategyName(s.strategy_id)} v{s.strategy_version}</span>}
    >
      <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
        <Chip kind={s.direction}>{s.direction}</Chip>
        <b style={{ fontSize: 15 }}>{s.symbol}</b>
        <span className="muted">{s.timeframe} · {marketTime(s.ts, tz)}</span>
        {real ? <Chip kind="up">REAL DATA</Chip> : <Chip kind="sim">SIMULATED</Chip>}
        {real && (s.proven
          ? <Chip kind="up">PROVEN</Chip>
          : <a href="#research" title="This strategy has not passed the research tests on real data"><Chip kind="sim">UNPROVEN</Chip></a>)}
      </div>
      <div className="levels-grid">
        <div className="level"><div className="label">Entry</div><div className="value">{num(s.entry_price)}</div></div>
        <div className="level"><div className="label">Stop</div><div className="value down">{num(s.stop_loss)}</div></div>
        <div className="level"><div className="label">Target</div><div className={`value ${s.target_price === null ? "faint" : "up"}`}>{s.target_price === null ? "none" : num(s.target_price)}</div></div>
        <div className="level"><div className="label">R:R</div><div className="value">{rr === null ? "open" : rr.toFixed(1)}</div></div>
      </div>
      <div className="kv" style={{ marginBottom: 12 }}>
        <span className="k">Suggested size</span><span className="v">{s.suggested_qty ? `${s.suggested_qty} qty` : "—"}</span>
        <span className="k">Capital at risk</span><span className="v">{money(s.risk_amount, s.currency)}</span>
        <span className="k">Valid until</span><span className="v">{marketTime(s.valid_until, tz)}</span>
        {s.status_reason && (<><span className="k">Status reason</span><span className="v" style={{ whiteSpace: "normal" }}>{s.status_reason}</span></>)}
      </div>
      <div className="muted" style={{ marginBottom: 10 }}><b>Exit rules:</b> {s.exit_rules}</div>
      <div className="explain">{s.explanation}</div>

      {s.vehicles && s.vehicles.length > 0 && (
        <>
          <div className="section-title">How to take it · sizing by instrument</div>
          <table className="grid compact">
            <thead><tr><th>Instrument</th><th className="r">Size</th><th className="r">Risk</th><th className="r">Est. costs</th></tr></thead>
            <tbody>
              {s.vehicles.map((v) => (
                <tr key={v.vehicle} className={v.vehicle === s.vehicle ? "selected" : ""}>
                  <td>{v.label} {v.vehicle === s.vehicle && <Chip kind="ACTIVE">used</Chip>}</td>
                  {v.ok ? (
                    <>
                      <td className="num r">{v.lots !== null ? `${v.lots} lot${v.lots === 1 ? "" : "s"} · ${v.qty}` : v.qty}</td>
                      <td className="num r" title={`${v.risk_pct.toFixed(2)}% of the paper account`}>{money(v.risk_amount, s.currency, 0)}</td>
                      <td className="num r">{money(v.est_costs, s.currency, 0)}{v.cost_r !== null ? ` · ${v.cost_r.toFixed(2)}R` : ""}</td>
                    </>
                  ) : (
                    <td colSpan={3} className="faint" style={{ whiteSpace: "normal" }}>does not fit: {v.reason}</td>
                  )}
                </tr>
              ))}
            </tbody>
          </table>
          <p className="faint" style={{ margin: "6px 0 0" }}>Costs: estimated round trip to the stop-to-target yardstick (2R when there is no target), including India's statutory charges.</p>
        </>
      )}

      <div className="section-title">Score {s.score.toFixed(0)} / 100 · factor breakdown</div>
      <div className="bars">
        {factors.map(([k, v]) => (
          <div className="bar-row" key={k}>
            <span className="muted">{k.replace("_", " ")}</span>
            <div className="bar-track"><span style={{ width: `${(v / (max[k] ?? 25)) * 100}%` }} /></div>
            <span className="mono" style={{ textAlign: "right" }}>{v.toFixed(0)}/{max[k] ?? "?"}</span>
          </div>
        ))}
      </div>

      {s.options_idea && (
        <>
          <div className="section-title">Options idea ({s.options_idea.simulated === false ? "real chain, delayed" : real ? "modelled chain, not market data" : "simulated chain"})</div>
          <div className="kv">
            <span className="k">Structure</span><span className="v">{s.options_idea.structure}</span>
            <span className="k">Legs</span><span className="v">+{s.options_idea.long_strike} / −{s.options_idea.short_strike} {s.options_idea.option_type} · {s.options_idea.expiry}</span>
            <span className="k">Net debit</span><span className="v">{num(s.options_idea.net_debit)} × {s.options_idea.multiplier}</span>
            <span className="k">Max loss / profit</span><span className="v"><span className="down">{money(s.options_idea.max_loss, s.currency, 0)}</span> / <span className="up">{money(s.options_idea.max_profit, s.currency, 0)}</span></span>
            <span className="k">Breakeven</span><span className="v">{num(s.options_idea.breakeven)}</span>
          </div>
        </>
      )}

      {s.status === "ACTIVE" && (
        <div className="actions">
          <button className="btn primary" disabled={busy} onClick={() => act("paper-trade")}>Paper trade</button>
          <button className="btn" disabled={busy || s.acknowledged} onClick={() => act("acknowledge")}>{s.acknowledged ? "Acknowledged" : "Acknowledge"}</button>
          <button className="btn danger" disabled={busy} onClick={() => act("cancel")}>Dismiss</button>
        </div>
      )}
      {msg && <div className="muted" style={{ marginTop: 8 }}>{msg}</div>}

      {s.events && s.events.length > 0 && (
        <>
          <div className="section-title">Lifecycle</div>
          <div className="timeline">
            {s.events.map((e, n) => (
              <div className="ev" key={n}>
                <span className="mono faint">{marketTime(e.ts, tz)}</span>
                <span><b className="mono" style={{ fontSize: 11 }}>{e.type.replace("SIGNAL_", "")}</b> <span className="muted">{e.type.startsWith("SIGNAL_ACTIVE") || e.type.startsWith("SIGNAL_REJECTED") ? "" : e.message}</span></span>
              </div>
            ))}
          </div>
        </>
      )}
    </Panel>
  );
}

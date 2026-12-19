import { useState } from "react";
import { get, post, type Signal } from "../api";
import { Chip, Empty, Panel, Seg } from "../components/ui";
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

export function Signals({ openId, setOpenId, tick }: { openId: number | null; setOpenId: (id: number | null) => void; tick: string | null }) {
  const [filter, setFilter] = useState<Filter>("All");
  const list = usePoll<Signal[]>(() => get(`/signals?limit=300${STATUS[filter] ? `&status=${STATUS[filter]}` : ""}`), 10000, [filter, tick]);
  const detail = usePoll<Signal | null>(() => (openId ? get(`/signals/${openId}`) : Promise.resolve(null)), 10000, [openId, tick]);

  return (
    <div className="view">
      <div className="view-head">
        <h1>Signals</h1>
        <span className="muted">Hypothetical until you paper-trade them. Scores rank signals; they are not probabilities.</span>
        <span className="spacer" />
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
                  <td className="muted">{strategyName(s.strategy_id)}</td>
                  <td className="num r">{num(s.entry_price)}</td>
                  <td className="num r down">{num(s.stop_loss)}</td>
                  <td className="num r up">{num(s.target_price)}</td>
                  <td className="num r">{s.suggested_qty || "—"}</td>
                  <td className="num r"><b>{s.score.toFixed(0)}</b></td>
                  <td><Chip kind={s.status}>{s.status}</Chip></td>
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
  const rr = Math.abs(s.target_price - s.entry_price) / Math.abs(s.entry_price - s.stop_loss || 1);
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
        {s.source !== "HISTORICAL" && <Chip kind="sim">SIMULATED</Chip>}
      </div>
      <div className="levels-grid">
        <div className="level"><div className="label">Entry</div><div className="value">{num(s.entry_price)}</div></div>
        <div className="level"><div className="label">Stop</div><div className="value down">{num(s.stop_loss)}</div></div>
        <div className="level"><div className="label">Target</div><div className="value up">{num(s.target_price)}</div></div>
        <div className="level"><div className="label">R:R</div><div className="value">{rr.toFixed(1)}</div></div>
      </div>
      <div className="kv" style={{ marginBottom: 12 }}>
        <span className="k">Suggested size</span><span className="v">{s.suggested_qty ? `${s.suggested_qty} qty` : "—"}</span>
        <span className="k">Capital at risk</span><span className="v">{money(s.risk_amount, s.currency)}</span>
        <span className="k">Valid until</span><span className="v">{marketTime(s.valid_until, tz)}</span>
        {s.status_reason && (<><span className="k">Status reason</span><span className="v" style={{ whiteSpace: "normal" }}>{s.status_reason}</span></>)}
      </div>
      <div className="explain">{s.explanation}</div>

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
          <div className="section-title">Options idea (simulated chain)</div>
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

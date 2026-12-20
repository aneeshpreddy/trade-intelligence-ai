import { useState } from "react";
import { dataQuery, get, post, type Trade } from "../api";
import { Chip, DATA_FILTER, DATA_LABELS, Empty, Panel, Seg, defaultDataLabel, type DataLabel } from "../components/ui";
import { TZ, marketTime, money, num, pnlClass, strategyName } from "../format";
import { usePoll } from "../hooks";

export function Trades({ tick, live }: { tick: string | null; live: boolean }) {
  const [picked, setData] = useState<DataLabel | null>(null); // null: follow the app's data mode
  const data = picked ?? defaultDataLabel(live);
  const dq = dataQuery(DATA_FILTER[data]);
  const open = usePoll<Trade[]>(() => get(`/trades?status=OPEN${dq}`), 8000, [tick, dq]);
  const closed = usePoll<Trade[]>(() => get(`/trades?status=CLOSED&limit=300${dq}`), 15000, [tick, dq]);
  const [eventsFor, setEventsFor] = useState<Trade | null>(null);
  const events = usePoll<{ ts: string; type: string; message: string }[] | null>(
    () => (eventsFor ? get(`/trades/${eventsFor.id}/events`) : Promise.resolve(null)), 15000, [eventsFor?.id],
  );
  const [err, setErr] = useState<string | null>(null);

  const closeTrade = async (id: number) => {
    setErr(null);
    try {
      await post(`/trades/${id}/close`);
      open.refresh();
      closed.refresh();
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    }
  };

  const totals = (closed.data ?? []).reduce<Record<string, number>>((acc, t) => {
    acc[t.currency] = (acc[t.currency] ?? 0) + (t.net_pnl ?? 0);
    return acc;
  }, {});

  return (
    <div className="view">
      <div className="view-head">
        <h1>Paper trades</h1>
        <span className="muted">Paper fills only. No order ever reaches a broker.</span>
        <span className="spacer" />
        {Object.entries(totals).map(([ccy, v]) => (
          <span key={ccy} className={`num ${pnlClass(v)}`} style={{ fontSize: 13 }}>Realized {ccy}: {money(v, ccy)}</span>
        ))}
        <Seg value={data} options={DATA_LABELS} onChange={setData} />
      </div>
      {err && <p className="error-text">{err}</p>}
      <Panel title={`Open positions (${open.data?.length ?? 0})`} flush>
        {open.data?.length === 0 ? <Empty>No open paper positions. Paper-trade an ACTIVE signal to open one.</Empty> : (
          <table className="grid">
            <thead><tr>
              <th>Symbol</th><th>Side</th><th>Strategy</th><th>Entry time</th><th className="r">Qty</th><th className="r">Entry</th>
              <th className="r">Last</th><th className="r">Stop</th><th className="r">Target</th><th>Exit rules</th><th className="r">Unrealized</th><th></th>
            </tr></thead>
            <tbody>
              {open.data?.map((t) => (
                <tr key={t.id} className="clickable" onClick={() => setEventsFor(t)}>
                  <td><b>{t.symbol}</b></td>
                  <td><Chip kind={t.direction}>{t.direction}</Chip></td>
                  <td className="muted">{strategyName(t.strategy_id)}</td>
                  <td className="num">{marketTime(t.entry_time, TZ[t.market])}</td>
                  <td className="num r">{t.quantity}</td>
                  <td className="num r">{num(t.entry_price)}</td>
                  <td className="num r">{num(t.last_price)}</td>
                  <td className="num r down" title={t.initial_stop !== null && t.initial_stop !== t.stop_loss ? `initial stop ${num(t.initial_stop)}` : undefined}>
                    {num(t.stop_loss)}{t.initial_stop !== null && t.initial_stop !== t.stop_loss && <span className="faint"> ↑</span>}
                  </td>
                  <td className={`num r ${t.target === null ? "faint" : "up"}`}>{t.target === null ? "—" : num(t.target)}</td>
                  <td className="muted" style={{ whiteSpace: "normal", maxWidth: 260 }}>
                    {t.timeframe === "1d" && <Chip>DAILY</Chip>} {t.exit_rules}
                    {t.timeframe && <span className="faint"> · {t.bars_held} bar{t.bars_held === 1 ? "" : "s"} held</span>}
                    {t.pending_exit && <> <Chip kind="sim">EXIT AT NEXT OPEN · {t.pending_exit}</Chip></>}
                  </td>
                  <td className={`num r ${pnlClass(t.unrealized_pnl)}`}><b>{money(t.unrealized_pnl, t.currency)}</b></td>
                  <td className="r"><button className="btn small" onClick={(e) => { e.stopPropagation(); closeTrade(t.id); }}>Close</button></td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </Panel>
      <div style={{ height: 12 }} />
      <div style={{ display: "grid", gridTemplateColumns: eventsFor ? "minmax(0,1fr) 380px" : "1fr", gap: 12, alignItems: "start" }}>
        <Panel title={`Closed trades (${closed.data?.length ?? 0})`} flush>
          {closed.data?.length === 0 ? <Empty>No closed trades yet.</Empty> : (
            <table className="grid">
              <thead><tr>
                <th>#</th><th>Symbol</th><th>Side</th><th>Entry</th><th>Exit</th><th className="r">Qty</th><th className="r">Entry px</th>
                <th className="r">Exit px</th><th>Reason</th><th className="r">Fees</th><th className="r">Net P&amp;L</th>
              </tr></thead>
              <tbody>
                {closed.data?.map((t) => (
                  <tr key={t.id} className={`clickable ${eventsFor?.id === t.id ? "selected" : ""}`} onClick={() => setEventsFor(t)}>
                    <td className="num faint">{t.id}</td>
                    <td><b>{t.symbol}</b></td>
                    <td><Chip kind={t.direction}>{t.direction}</Chip></td>
                    <td className="num">{marketTime(t.entry_time, TZ[t.market])}</td>
                    <td className="num">{marketTime(t.exit_time, TZ[t.market])}</td>
                    <td className="num r">{t.quantity}</td>
                    <td className="num r">{num(t.entry_price)}</td>
                    <td className="num r">{num(t.exit_price)}</td>
                    <td><Chip kind={t.exit_reason === "TARGET" ? "up" : t.exit_reason === "STOP" ? "down" : ""}>{t.exit_reason?.replace(/_/g, " ")}</Chip></td>
                    <td className="num r muted">{money(t.fees, t.currency)}</td>
                    <td className={`num r ${pnlClass(t.net_pnl)}`}><b>{money(t.net_pnl, t.currency)}</b></td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </Panel>
        {eventsFor && (
          <Panel title={`Trade #${eventsFor.id} · ${eventsFor.symbol}`} actions={<button className="btn small" onClick={() => setEventsFor(null)}>×</button>}>
            <div className="timeline">
              {events.data?.map((e, n) => (
                <div className="ev" key={n}>
                  <span className="mono faint">{marketTime(e.ts, TZ[eventsFor.market])}</span>
                  <span><b className="mono" style={{ fontSize: 11 }}>{e.type}</b><br /><span className="muted" style={{ whiteSpace: "normal" }}>{e.message}</span></span>
                </div>
              ))}
            </div>
          </Panel>
        )}
      </div>
    </div>
  );
}

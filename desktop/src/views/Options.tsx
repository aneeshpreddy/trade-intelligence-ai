import { useMemo, useState } from "react";
import { get, type OptionChain, type WatchItem } from "../api";
import { Chip, Empty, Panel } from "../components/ui";
import { compact, marketTime, num } from "../format";
import { usePoll } from "../hooks";

export function Options({ watch, tick }: { watch: WatchItem[] | null; tick: string | null }) {
  const fno = (watch ?? []).filter((w) => w.has_derivatives);
  const [instId, setInstId] = useState<number | null>(null);
  const [expiry, setExpiry] = useState<string | null>(null);
  const id = instId ?? fno[0]?.id ?? null;
  const chain = usePoll<OptionChain | null>(
    () => (id ? get(`/instruments/${id}/options${expiry ? `?expiry=${expiry}` : ""}`) : Promise.resolve(null)),
    15000,
    [id, expiry, tick],
  );
  const c = chain.data;
  const maxOi = useMemo(() => Math.max(1, ...(c?.rows ?? []).flatMap((r) => [r.CE?.oi ?? 0, r.PE?.oi ?? 0])), [c]);
  const atm = c ? c.rows.reduce((best, r) => (Math.abs(r.strike - c.spot) < Math.abs(best - c.spot) ? r.strike : best), c.rows[0]?.strike ?? 0) : 0;
  const us = c?.instrument.market === "US";
  const realSpot = c ? c.instrument.data_feed !== "SIMULATED" : false;
  const kind = !c ? null : !c.simulated ? "real" : realSpot ? "modelled" : "sim";

  return (
    <div className="view">
      <div className="view-head">
        <h1>Options chain</h1>
        {kind === "real" ? <Chip kind="up">REAL · Yahoo quotes, delayed</Chip>
          : kind === "modelled" ? <Chip kind="sim">MODELLED · Black-Scholes off the real spot</Chip>
          : <Chip kind="sim">SIMULATED · Black-Scholes model prices</Chip>}
        <span className="spacer" />
        <select value={id ?? ""} onChange={(e) => { setInstId(Number(e.target.value)); setExpiry(null); }}>
          {fno.map((w) => <option key={w.id} value={w.id}>{w.symbol}</option>)}
        </select>
        {c && (
          <select value={c.expiry} onChange={(e) => setExpiry(e.target.value)}>
            {c.expiries.map((x) => <option key={x} value={x}>{x}</option>)}
          </select>
        )}
      </div>
      {chain.error && !c && <Panel><Empty>{chain.error}</Empty></Panel>}
      {c && (
        <>
          <Panel>
            <div className="stats">
              <div className="stat"><div className="label">Spot</div><div className="value">{num(c.spot)}</div></div>
              <div className="stat"><div className="label">Expiry</div><div className="value">{c.expiry}</div></div>
              <div className="stat"><div className="label">PCR (OI)</div><div className="value">{num(c.pcr, 2)}</div></div>
              <div className="stat"><div className="label">Max pain</div><div className="value">{num(c.max_pain, us ? 1 : 0)}</div></div>
              <div className="stat"><div className="label">Lot / multiplier</div><div className="value">{c.instrument.lot_size}</div></div>
              <div className="stat"><div className="label">Snapshot</div><div className="value" style={{ fontSize: 13 }}>{marketTime(c.ts, c.instrument.timezone)}</div></div>
            </div>
          </Panel>
          <div style={{ height: 12 }} />
          <Panel flush>
            <table className="grid chain">
              <thead>
                <tr>
                  <th className="r">OI</th><th className="r">ΔOI</th><th className="r">Vol</th><th className="r">IV</th><th className="r">Δ</th>
                  <th className="r">θ/day</th><th className="r">{us ? "Call" : "CE"} LTP</th>
                  <th style={{ textAlign: "center" }}>Strike</th>
                  <th className="r">{us ? "Put" : "PE"} LTP</th><th className="r">θ/day</th><th className="r">Δ</th><th className="r">IV</th>
                  <th className="r">Vol</th><th className="r">ΔOI</th><th className="r">OI</th>
                </tr>
              </thead>
              <tbody>
                {c.rows.map((r) => {
                  const ce = r.CE, pe = r.PE;
                  const ceItm = r.strike < c.spot, peItm = r.strike > c.spot;
                  return (
                    <tr key={r.strike} className={r.strike === atm ? "atm" : ""}>
                      <td className={`num r oi-bar ${ceItm ? "itm" : ""}`}>
                        <i style={{ right: 0, width: `${((ce?.oi ?? 0) / maxOi) * 100}%`, background: "var(--down)" }} />
                        {compact(ce?.oi)}
                      </td>
                      <td className={`num r ${ceItm ? "itm" : ""} ${(ce?.oi_change ?? 0) >= 0 ? "up" : "down"}`}>{compact(ce?.oi_change)}</td>
                      <td className={`num r muted ${ceItm ? "itm" : ""}`}>{compact(ce?.volume)}</td>
                      <td className={`num r ${ceItm ? "itm" : ""}`}>{ce ? (ce.iv * 100).toFixed(1) : "—"}</td>
                      <td className={`num r ${ceItm ? "itm" : ""}`}>{num(ce?.delta, 2)}</td>
                      <td className={`num r muted ${ceItm ? "itm" : ""}`}>{num(ce?.theta, 2)}</td>
                      <td className={`num r ${ceItm ? "itm" : ""}`}><b>{num(ce?.price)}</b></td>
                      <td className="num strike">{num(r.strike, us ? 1 : 0)}</td>
                      <td className={`num r ${peItm ? "itm" : ""}`}><b>{num(pe?.price)}</b></td>
                      <td className={`num r muted ${peItm ? "itm" : ""}`}>{num(pe?.theta, 2)}</td>
                      <td className={`num r ${peItm ? "itm" : ""}`}>{num(pe?.delta, 2)}</td>
                      <td className={`num r ${peItm ? "itm" : ""}`}>{pe ? (pe.iv * 100).toFixed(1) : "—"}</td>
                      <td className={`num r muted ${peItm ? "itm" : ""}`}>{compact(pe?.volume)}</td>
                      <td className={`num r ${peItm ? "itm" : ""} ${(pe?.oi_change ?? 0) >= 0 ? "up" : "down"}`}>{compact(pe?.oi_change)}</td>
                      <td className={`num r oi-bar ${peItm ? "itm" : ""}`}>
                        <i style={{ left: 0, width: `${((pe?.oi ?? 0) / maxOi) * 100}%`, background: "var(--up)" }} />
                        {compact(pe?.oi)}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </Panel>
          <p className="faint" style={{ marginTop: 10 }}>
            {kind === "real" ? (
              <>Bid, ask, last price, volume, open interest and implied volatility from Yahoo, delayed and refreshed every 15 minutes
                while the market is open. Greeks are computed here from that implied volatility. Shaded cells are in the money. Check a
                live quote before acting on any price.</>
            ) : kind === "modelled" ? (
              <>No free source for NSE option chains: premiums come from Black-Scholes at a modelled volatility smile around the real
                underlying price; open interest and volume are synthetic. Shaded cells are in the money. Not market data.</>
            ) : (
              <>Premiums come from Black-Scholes at a simulated implied-volatility smile; open interest and volume are synthetic.
                Shaded cells are in the money. This chain exists to exercise the analysis and must not be read as market data.</>
            )}
          </p>
        </>
      )}
    </div>
  );
}

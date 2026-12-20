import { useMemo, useState } from "react";
import { get, type Analysis, type ChartData, type Signal, type Timeframe, type WatchItem } from "../api";
import { PriceChart, type Overlays } from "../components/PriceChart";
import { Chip, Empty, Panel, Seg, trendKind } from "../components/ui";
import { marketTime, money, num, signed, strategyName, tzLabel } from "../format";
import { usePoll } from "../hooks";

const TFS = ["5m", "15m", "1h", "1d"] as const;

export function Dashboard(props: {
  watch: WatchItem[] | null;
  selected: number | null;
  onSelect: (id: number) => void;
  onOpenSignal: (id: number) => void;
  tick: string | null;
  live: boolean;
}) {
  const { watch, selected, onSelect, onOpenSignal, tick, live } = props;
  const [tf, setTf] = useState<Timeframe>("5m");
  const [ov, setOv] = useState<Overlays>({ ema: true, vwap: true, bb: false, patterns: true });
  const inst = watch?.find((w) => w.id === selected) ?? watch?.[0] ?? null;
  const instId = inst?.id ?? null;

  // refetch when the feed ticks (sim_time changes) or the selection changes
  const chart = usePoll<ChartData | null>(() => (instId ? get(`/instruments/${instId}/chart?timeframe=${tf}&limit=600`) : Promise.resolve(null)), 15000, [instId, tf, tick]);
  const analysis = usePoll<Analysis | null>(() => (instId ? get(`/instruments/${instId}/analysis?timeframe=${tf === "1d" ? "1d" : "5m"}`) : Promise.resolve(null)), 15000, [instId, tf, tick]);
  const signals = usePoll<Signal[]>(() => get(`/signals?limit=25&data=${live ? "real" : "simulated"}`), 15000, [tick, live]);

  const last = chart.data?.bars.at(-1);
  const ovMemo = useMemo(() => ov, [ov]);

  return (
    <div className="dash">
      <Panel title="Watchlist" flush className="col" bodyClass="scroll">
        <div style={{ overflow: "auto" }}>
          {!watch && <Empty>Loading…</Empty>}
          {watch?.map((w) => (
            <div key={w.id} className={`watch-row ${w.id === inst?.id ? "selected" : ""}`} onClick={() => onSelect(w.id)}>
              <div className="watch-sym">
                {w.symbol}
                {w.active_signals > 0 && <Chip kind="ACTIVE">{w.active_signals} sig</Chip>}
                {w.open_trades > 0 && <Chip kind="OPEN">pos</Chip>}
              </div>
              <div className="num" style={{ textAlign: "right", fontWeight: 600 }}>
                {w.seeding ? <span className="faint">seeding…</span> : num(w.price)}
              </div>
              <div className="watch-meta">
                <span className={`mkt-dot ${w.market_open ? "open" : ""}`} title={w.market_open ? "session open" : "closed"} />
                {w.exchange}
                {w.trend_state && <Chip kind={trendKind(w.trend_state)}>{w.trend_state}</Chip>}
              </div>
              <div className={`num ${w.change && w.change > 0 ? "up" : w.change && w.change < 0 ? "down" : "muted"}`} style={{ textAlign: "right" }}>
                {signed(w.change_pct, 2, "%")}
              </div>
            </div>
          ))}
        </div>
      </Panel>

      <section className="panel chart-panel">
        <div className="chart-toolbar">
          <div className="chart-title">
            <span className="sym">{inst?.symbol ?? "—"}</span>
            <span className="px">{last ? num(last.close) : ""}</span>
            {inst && (
              <span className={inst.change && inst.change > 0 ? "up num" : inst.change && inst.change < 0 ? "down num" : "muted num"}>
                {signed(inst.change)} ({signed(inst.change_pct, 2, "%")})
              </span>
            )}
          </div>
          <div className="chart-controls">
          <div className="toggles">
            {(["ema", "vwap", "bb", "patterns"] as const).map((k) => (
              <label key={k}>
                <input type="checkbox" checked={ov[k]} onChange={(e) => setOv({ ...ov, [k]: e.target.checked })} />
                {k === "ema" ? "EMA" : k === "bb" ? "BB" : k === "vwap" ? "VWAP" : "Patterns"}
              </label>
            ))}
          </div>
          <Seg value={tf} options={TFS} onChange={setTf} />
          </div>
        </div>
        <div className="chart-host">
          {last && inst && (
            <div className="legend">
              <span>{marketTime(last.time, inst.timezone)} {tzLabel(inst.timezone)}</span>
              <span>O {num(last.open)}</span>
              <span>H {num(last.high)}</span>
              <span>L {num(last.low)}</span>
              <span>C {num(last.close)}</span>
              {ov.ema && <span><span style={{ color: "#5b9dff" }}>20</span> <span style={{ color: "#e8b04b" }}>50</span> <span style={{ color: "#b07cff" }}>200</span></span>}
              {ov.vwap && tf !== "1d" && <span style={{ color: "#e879a6" }}>VWAP</span>}
            </div>
          )}
          <PriceChart data={chart.data ?? null} overlays={ovMemo} />
        </div>
      </section>

      <div className="col" style={{ overflow: "auto" }}>
        <AnalysisPanel a={analysis.data ?? null} currency={inst?.currency ?? "INR"} />
        <Panel title="Latest signals" flush>
          {signals.data?.length === 0 && <Empty>{live
            ? "No real-data signals yet. Intraday strategies run on each new 5m bar while a market is open; daily ones after the close."
            : "No signals yet. Strategies run on every new 5m bar."}</Empty>}
          {signals.data?.slice(0, 12).map((s) => (
            <div key={s.id} className="sig-card" onClick={() => onOpenSignal(s.id)}>
              <div className="top">
                <Chip kind={s.direction}>{s.direction}</Chip>
                <span className="sym">{s.symbol}</span>
                <Chip kind={s.status}>{s.status}</Chip>
                <span className="score-pill">{s.score.toFixed(0)}</span>
              </div>
              <div className="levels">
                <span>{strategyName(s.strategy_id)}</span>
                <span>@ {num(s.entry_price)}</span>
                <span>{marketTime(s.ts, s.market === "IN" ? "Asia/Kolkata" : "America/New_York")}</span>
              </div>
            </div>
          ))}
        </Panel>
      </div>
    </div>
  );
}

function AnalysisPanel({ a, currency }: { a: Analysis | null; currency: string }) {
  if (!a || !a.state) return <Panel title="Analysis"><Empty>Waiting for data…</Empty></Panel>;
  const i = a.indicators ?? {};
  const v = (k: string, d = 2) => num(typeof i[k] === "number" ? (i[k] as number) : null, d);
  const st = a.state;
  return (
    <Panel title={`Analysis · ${a.timeframe}`} actions={<span className="faint mono">{String(i.calc_version ?? "")}</span>}>
      <div className="state-row">
        <div className="state-cell">
          <div className="label">Trend</div>
          <div className={`value ${trendKind(st.trend_state)}`}>{st.trend_state}</div>
          <div className="score-meter"><span style={{ width: `${Math.abs(st.trend_score)}%`, background: st.trend_score >= 0 ? "var(--up)" : "var(--down)" }} /></div>
        </div>
        <div className="state-cell">
          <div className="label">Momentum</div>
          <div className="value">{st.momentum.replace("_", " ")}</div>
          <div className="score-meter"><span style={{ width: `${Math.abs(st.momentum_score)}%`, background: st.momentum_score >= 0 ? "var(--up)" : "var(--down)" }} /></div>
        </div>
        <div className="state-cell">
          <div className="label">Volatility</div>
          <div className="value">{st.volatility}</div>
          <div className="faint mono" style={{ fontSize: 11, marginTop: 4 }}>ATR {num(st.volatility_pct, 2)}%</div>
        </div>
      </div>
      <div className="kv">
        <span className="k">RSI 14</span><span className="v">{v("rsi14", 1)}</span>
        <span className="k">EMA 20 / 50</span><span className="v">{v("ema20")} / {v("ema50")}</span>
        <span className="k">EMA 200</span><span className="v">{v("ema200")}</span>
        <span className="k">MACD / signal</span><span className="v">{v("macd")} / {v("macd_signal")}</span>
        <span className="k">ADX (+DI / −DI)</span><span className="v">{v("adx14", 1)} ({v("plus_di", 0)}/{v("minus_di", 0)})</span>
        <span className="k">ATR 14</span><span className="v">{money(typeof i.atr14 === "number" ? i.atr14 : null, currency)}</span>
        {a.timeframe !== "1d" && (<><span className="k">VWAP</span><span className="v">{v("vwap")}</span></>)}
        <span className="k">Daily trend</span>
        <span className="v"><span className={trendKind(a.daily_trend.state)}>{a.daily_trend.state ?? "—"}</span></span>
      </div>
      <div className="section-title">Recent patterns</div>
      <div className="pattern-list">
        {a.patterns.length === 0 && <span className="faint">None detected recently</span>}
        {a.patterns.slice(0, 6).map((p, n) => (
          <div className="pattern-item" key={n}>
            <span className={`name ${trendKind(p.direction)}`}>{p.name}</span>
            <span className="faint mono">{marketTime(p.ts, a.instrument.timezone, false)}</span>
            <span className="mono">{p.strength.toFixed(0)}</span>
            <Chip kind={p.confirmed ? "up" : p.confirmed === false ? "" : "ACTIVE"}>
              {p.confirmed ? "confirmed" : p.confirmed === false ? "failed" : p.direction === "NEUTRAL" ? "neutral" : "pending"}
            </Chip>
          </div>
        ))}
      </div>
    </Panel>
  );
}

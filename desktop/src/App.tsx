import { useEffect, useRef, useState } from "react";
import { get, post, type AlertItem, type FeedStatus, type Market, type Settings, type Status, type WatchItem } from "./api";
import { Chip } from "./components/ui";
import { marketTime } from "./format";
import { usePoll } from "./hooks";
import { beep, notify } from "./notify";
import { Dashboard } from "./views/Dashboard";
import { Options } from "./views/Options";
import { Performance } from "./views/Performance";
import { Research } from "./views/Research";
import { Settings as SettingsView } from "./views/Settings";
import { Signals } from "./views/Signals";
import { Strategies } from "./views/Strategies";
import { Trades } from "./views/Trades";

type View = "dashboard" | "signals" | "options" | "trades" | "performance" | "research" | "strategies" | "settings";

const NAV: { id: View; label: string }[] = [
  { id: "dashboard", label: "Dashboard" },
  { id: "signals", label: "Signals" },
  { id: "options", label: "Options chain" },
  { id: "trades", label: "Paper trades" },
  { id: "performance", label: "Performance" },
  { id: "research", label: "Research" },
  { id: "strategies", label: "Strategies" },
  { id: "settings", label: "Settings & data" },
];

function viewFromHash(): View {
  const h = window.location.hash.replace("#", "").split("/")[0] as View;
  return NAV.some((n) => n.id === h) ? h : "dashboard";
}

/** `#signals/42` opens signal 42. */
function signalFromHash(): number | null {
  const m = window.location.hash.match(/^#signals\/(\d+)$/);
  return m ? Number(m[1]) : null;
}

export default function App() {
  const [view, setViewState] = useState<View>(viewFromHash);
  const setView = (v: View) => {
    setViewState(v);
    window.history.replaceState(null, "", `#${v}`);
  };
  useEffect(() => {
    const onHash = () => setViewState(viewFromHash()); // in-app links such as <a href="#research">
    window.addEventListener("hashchange", onHash);
    return () => window.removeEventListener("hashchange", onHash);
  }, []);
  const [selected, setSelected] = useState<number | null>(null);
  const [openSignal, setOpenSignal] = useState<number | null>(signalFromHash);
  const status = usePoll<Status>(() => get("/status"), 1500);
  const tick = status.data?.feed.sim_time ?? null;
  const watch = usePoll<WatchItem[]>(() => get("/watchlist"), 10000, [tick]);
  const settings = usePoll<Settings>(() => get("/settings"), 30000);
  const toasts = useAlerts(settings.data, (a) => {
    if (a.ref_type === "signal" && a.ref_id) {
      setOpenSignal(a.ref_id);
      setView("signals");
    } else if (a.ref_type === "trade") {
      setView("trades");
    }
  });

  const feed = status.data?.feed;
  const live = feed?.mode === "LIVE";
  const now = useNow(live ? 15000 : null);
  const clockTime = live ? new Date(now).toISOString() : feed?.sim_time;
  const connected = !!status.data;
  const ready = feed && feed.state !== "STARTING" && feed.state !== "SEEDING";

  const feedAction = async (a: "pause" | "resume" | "step") => {
    await post(`/feed/${a}`);
    status.refresh();
  };

  return (
    <div className="app">
      <div className={`sim-banner ${live ? "live" : ""}`} data-tauri-drag-region>
        {live ? (
          <>
            <b>REAL MARKET DATA</b> · Yahoo, delayed · paper trading only · no real orders are ever placed
            <span className="spacer" />
            {feed && <Freshness feed={feed} />}
            {feed?.sim_time && <span className="mono">last poll {marketTime(feed.sim_time, Intl.DateTimeFormat().resolvedOptions().timeZone, false)}</span>}
          </>
        ) : (
          <>
            <b>SIMULATED DATA</b> · paper trading only · no real orders are ever placed
            <span className="spacer" />
            {feed?.sim_time && <span className="mono">sim {new Date(feed.sim_time).toISOString().slice(0, 16).replace("T", " ")} UTC</span>}
          </>
        )}
      </div>
      <aside className="sidebar">
        <div className="brand">
          <div className="brand-name">Trade Intelligence</div>
          <div className="brand-sub">F&amp;O analysis · India &amp; US</div>
        </div>
        <nav className="nav">
          {NAV.map((n) => (
            <button key={n.id} className={view === n.id ? "active" : ""} onClick={() => setView(n.id)}>
              {n.label}
              {n.id === "signals" && !!status.data?.counts.active_signals && <span className="count hot">{status.data.counts.active_signals}</span>}
              {n.id === "trades" && !!status.data?.counts.open_trades && <span className="count">{status.data.counts.open_trades}</span>}
            </button>
          ))}
        </nav>
        <div className="feed-box">
          <div className="feed-state">
            <span className={`dot ${feed?.state === "RUNNING" ? "running" : feed?.state === "PAUSED" || feed?.state === "STALE" ? "paused" : feed?.state === "RETRYING" ? "error" : ""}`} />
            <span>{feed?.message ?? "Connecting…"}</span>
          </div>
          {feed && clockTime && (
            <div className="clock mono">
              <div className="clock-row"><span className="faint">NSE{live ? "" : " sim"}</span><span>{marketTime(clockTime, "Asia/Kolkata")} {feed.open_markets.includes("IN") ? <span className="up">●</span> : <span className="faint">○</span>}</span></div>
              <div className="clock-row"><span className="faint">NYSE{live ? "" : " sim"}</span><span>{marketTime(clockTime, "America/New_York")} {feed.open_markets.includes("US") ? <span className="up">●</span> : <span className="faint">○</span>}</span></div>
            </div>
          )}
          <div style={{ display: "flex", gap: 6 }}>
            {feed?.state === "PAUSED" ? (
              <button className="btn small primary" onClick={() => feedAction("resume")}>Resume</button>
            ) : (
              <button className="btn small" onClick={() => feedAction("pause")} disabled={!ready}>Pause</button>
            )}
            {live ? (
              <button className="btn small" onClick={() => feedAction("step")} disabled={!ready} title="Fetch new bars from Yahoo now">Poll now</button>
            ) : (
              <button className="btn small" onClick={() => feedAction("step")} disabled={!ready} title="Advance one 5-minute bar">Step bar</button>
            )}
          </div>
        </div>
      </aside>
      <main className="main">
        {view === "dashboard" && (
          <div className="view" style={{ overflow: "hidden" }}>
            <Dashboard
              watch={watch.data}
              selected={selected}
              onSelect={setSelected}
              onOpenSignal={(id) => { setOpenSignal(id); setView("signals"); }}
              tick={tick}
              live={live}
            />
          </div>
        )}
        {view === "signals" && <Signals openId={openSignal} setOpenId={setOpenSignal} tick={tick} live={live} />}
        {view === "options" && <Options watch={watch.data} tick={tick} />}
        {view === "trades" && <Trades tick={tick} live={live} />}
        {view === "performance" && <Performance tick={tick} live={live} />}
        {view === "research" && <Research />}
        {view === "strategies" && <Strategies />}
        {view === "settings" && <SettingsView onSaved={() => { settings.refresh(); watch.refresh(); }} />}
      </main>

      <div className="toasts">
        {toasts.items.map((a) => (
          <div key={a.id} className={`toast ${a.level}`} onClick={() => { toasts.dismiss(a.id); toasts.open(a); }}>
            <div className="t">{a.title}</div>
            <div className="b">{a.body}</div>
          </div>
        ))}
      </div>

      {(!connected || !ready) && (
        <div className="overlay">
          <div className="overlay-card">
            <div className="spinner" />
            <h2>{!connected ? "Connecting to the analysis engine…" : feed?.state === "SEEDING" ? (live ? "Connecting to real market data" : "Preparing simulated market data") : "Starting…"}</h2>
            <p className="muted" style={{ margin: 0 }}>
              {!connected
                ? "The Python backend runs at 127.0.0.1:8000. The desktop app starts it automatically; in development run backend/run.sh."
                : `${feed?.message ?? ""} ${feed?.seed_progress ? `(${feed.seed_progress})` : ""}`}
            </p>
            {status.error && connected === false && <p className="faint" style={{ margin: 0 }}>{status.error} – retrying…</p>}
          </div>
        </div>
      )}
    </div>
  );
}

const MARKET_LABEL: Record<Market, string> = { IN: "NSE", US: "NYSE" };

/** Per market: closed, up to date, or how many bars are missing (stale bars' signals are stored as missed). */
function Freshness({ feed }: { feed: FeedStatus }) {
  const markets = feed.live?.markets ?? {};
  return (
    <>
      {(Object.keys(markets) as Market[]).map((m) => {
        const f = markets[m]!;
        const label = `${MARKET_LABEL[m]}${feed.live?.sources?.[m] === "zerodha" ? " · Zerodha" : ""}`;
        if (f.stale) return <Chip key={m} kind="down">{label} {f.missing_bars} bars late</Chip>;
        if (f.missing_bars > 0) return <Chip key={m} kind="sim">{label} catching up</Chip>;
        return <Chip key={m} kind={f.session_open ? "up" : ""}>{label} {f.session_open ? "up to date" : "closed"}</Chip>;
      })}
      {feed.live?.notes?.some((n) => n.startsWith("Zerodha")) && <a href="#settings"><Chip kind="sim">Zerodha: log in</Chip></a>}
    </>
  );
}

/** Wall-clock time, refreshed every `ms` (null: not refreshed). */
function useNow(ms: number | null): number {
  const [now, setNow] = useState(Date.now());
  useEffect(() => {
    if (ms === null) return;
    const id = window.setInterval(() => setNow(Date.now()), ms);
    return () => window.clearInterval(id);
  }, [ms]);
  return now;
}

/** Poll new alerts, show them as toasts, and send desktop notifications/sounds for the ones flagged `notify`. */
function useAlerts(settings: Settings | null, onOpen: (a: AlertItem) => void) {
  const [items, setItems] = useState<AlertItem[]>([]);
  const lastId = useRef<number | null>(null);
  const settingsRef = useRef(settings);
  settingsRef.current = settings;

  useEffect(() => {
    let stop = false;
    const poll = async () => {
      try {
        if (lastId.current === null) {
          const latest = await get<AlertItem[]>("/alerts?limit=1");
          lastId.current = latest[0]?.id ?? 0; // don't replay history on launch
        } else {
          const fresh = (await get<AlertItem[]>(`/alerts?after_id=${lastId.current}&limit=50`)).reverse();
          if (fresh.length && !stop) {
            lastId.current = fresh[fresh.length - 1].id;
            const visible = fresh.filter((a) => a.level !== "INFO" || a.notify);
            setItems((cur) => [...cur, ...visible].slice(-4));
            for (const a of visible) {
              window.setTimeout(() => setItems((cur) => cur.filter((x) => x.id !== a.id)), 9000);
            }
            const s = settingsRef.current;
            for (const a of fresh.filter((x) => x.notify).slice(-3)) {
              notify(a.title, a.body);
              if (s?.alerts.sound) beep(a.level);
            }
          }
        }
      } catch {
        /* backend unreachable: the overlay already says so */
      }
      if (!stop) window.setTimeout(poll, 2000);
    };
    poll();
    return () => {
      stop = true;
    };
  }, []);

  return {
    items,
    dismiss: (id: number) => setItems((cur) => cur.filter((x) => x.id !== id)),
    open: onOpen,
  };
}

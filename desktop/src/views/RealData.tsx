import { Fragment, useEffect, useRef, useState } from "react";
import { get, post, type InstrumentQuality, type SyncStatus, type TfQuality } from "../api";
import { Chip, Panel } from "../components/ui";
import { usePoll } from "../hooks";

const TF_LABEL: Record<string, string> = { "1d": "Daily", "1h": "Hourly", "5m": "5-minute" };

function day(iso?: string) {
  return iso ? new Date(iso).toLocaleDateString(undefined, { day: "numeric", month: "short", year: "numeric" }) : "";
}

function TfCell({ q }: { q: TfQuality }) {
  if (!q.bars) return <td className="faint">—</td>;
  const warn = q.issues.filter((i) => i.level === "warn").length;
  return (
    <td>
      <span className="num">{q.bars.toLocaleString()}</span> <span className="faint">bars</span>
      {warn > 0 && <> <Chip kind="sim">{warn} to check</Chip></>}
      <div className="faint" style={{ fontSize: 11 }}>{day(q.first)} → {day(q.last)}</div>
    </td>
  );
}

/** Real market data from Yahoo: fetch/update, coverage per timeframe, and data-quality notes. */
export function RealData() {
  const sync = usePoll<SyncStatus>(() => get("/data/sync"), 1500);
  const quality = usePoll<InstrumentQuality[]>(() => get("/data/quality"), 300000);
  const [open, setOpen] = useState<number | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [starting, setStarting] = useState(false);
  const wasRunning = useRef(false);

  const state = sync.data?.state;
  const refreshQuality = quality.refresh;
  useEffect(() => {
    if (wasRunning.current && state !== "RUNNING") refreshQuality(); // a sync just finished
    wasRunning.current = state === "RUNNING";
  }, [state, refreshQuality]);

  const start = async (full: boolean) => {
    setErr(null);
    setStarting(true);
    try {
      await post("/data/sync", { full });
      await sync.refresh();
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    } finally {
      setStarting(false);
    }
  };

  const rows = quality.data ?? [];
  const busy = starting || state === "RUNNING";
  return (
    <Panel
      title="Real market data · Yahoo Finance"
      actions={
        <>
          <button className="btn primary" disabled={busy} onClick={() => start(false)}>
            {rows.length ? "Update" : "Fetch real history"}
          </button>
          {rows.length > 0 && (
            <button className="btn" disabled={busy} onClick={() => start(true)} title="Re-download the whole window Yahoo serves, to repair gaps">
              Full refresh
            </button>
          )}
        </>
      }
    >
      <p className="muted" style={{ marginTop: 0 }}>
        Free and unofficial: daily bars for decades, hourly for the last 2 years, 5-minute for the last 60 days. Every bar
        fetched is kept, so the 5-minute archive grows each time you update (at least once every ~2 months avoids gaps). No
        Indian option chains. Stored separately from the simulated market; backtests on it are not marked tentative.
      </p>
      {sync.data && sync.data.state !== "IDLE" && (
        <p className={sync.data.state === "FAILED" ? "error-text" : ""}>
          {sync.data.message}
          {sync.data.progress && <span className="faint"> · {sync.data.progress}</span>}
          {sync.data.state === "DONE" && sync.data.learned_closures?.IN != null && (
            <span className="faint"> · exchange closures learned: NSE {sync.data.learned_closures.IN}, US {sync.data.learned_closures.US ?? 0}</span>
          )}
        </p>
      )}
      {sync.data?.errors?.length ? (
        <ul className="error-text" style={{ marginTop: 0 }}>{sync.data.errors.slice(0, 6).map((e) => <li key={e}>{e}</li>)}</ul>
      ) : null}
      {err && <p className="error-text">{err}</p>}
      {quality.error && <p className="error-text">{quality.error}</p>}

      {rows.length === 0 ? (
        !busy && <p className="faint">No real data yet. “Fetch real history” downloads the watchlist (about 15 seconds).</p>
      ) : (
        <table className="grid">
          <thead>
            <tr><th>Instrument</th>{["1d", "1h", "5m"].map((tf) => <th key={tf}>{TF_LABEL[tf]}</th>)}<th>Status</th></tr>
          </thead>
          <tbody>
            {rows.map((r) => {
              const issues = r.timeframes.flatMap((q) => q.issues.map((i) => ({ ...i, tf: q.timeframe })));
              const warn = issues.some((i) => i.level === "warn");
              return (
                <Fragment key={r.instrument_id}>
                  <tr onClick={() => setOpen(open === r.instrument_id ? null : r.instrument_id)} style={{ cursor: "pointer" }}>
                    <td>
                      <b>{r.symbol}</b> <span className="faint">{r.key.split(":")[0]}</span>
                      {!r.has_intraday_volume && <div className="faint" style={{ fontSize: 11 }}>no intraday volume</div>}
                    </td>
                    {r.timeframes.map((q) => <TfCell key={q.timeframe} q={q} />)}
                    <td>
                      <Chip kind={warn ? "sim" : "up"}>{warn ? "CHECK" : "OK"}</Chip>{" "}
                      {issues.length > 0 && <span className="faint">{open === r.instrument_id ? "▾" : "▸"} {issues.length} note{issues.length > 1 ? "s" : ""}</span>}
                    </td>
                  </tr>
                  {open === r.instrument_id && issues.length > 0 && (
                    <tr>
                      <td colSpan={5} style={{ background: "var(--bg)" }}>
                        <ul style={{ margin: "4px 0", paddingLeft: 18 }}>
                          {issues.map((i, n) => (
                            <li key={n} className={i.level === "warn" ? "" : "faint"} style={{ marginBottom: 2 }}>
                              <span className="faint">{TF_LABEL[i.tf]}:</span> {i.level === "warn" && <Chip kind="sim">check</Chip>} {i.text}
                            </li>
                          ))}
                        </ul>
                      </td>
                    </tr>
                  )}
                </Fragment>
              );
            })}
          </tbody>
        </table>
      )}
    </Panel>
  );
}

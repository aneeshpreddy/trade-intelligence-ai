import { useEffect, useState } from "react";
import { get, patch, type StrategyInfo } from "../api";
import { Chip, Panel } from "../components/ui";
import { usePoll } from "../hooks";

export function Strategies() {
  const list = usePoll<StrategyInfo[]>(() => get("/strategies"), 30000);
  return (
    <div className="view">
      <div className="view-head">
        <h1>Strategies</h1>
        <span className="muted">Deterministic rules. Changing a parameter bumps the strategy version; live rules never change on their own.</span>
      </div>
      <div style={{ display: "grid", gap: 12 }}>
        {list.data?.map((s) => <StrategyCard key={s.id} s={s} onSaved={list.refresh} />)}
      </div>
    </div>
  );
}

function StrategyCard({ s, onSaved }: { s: StrategyInfo; onSaved: () => void }) {
  const [params, setParams] = useState(s.parameters);
  const [msg, setMsg] = useState<string | null>(null);
  useEffect(() => setParams(s.parameters), [s.parameters]);
  const dirty = JSON.stringify(params) !== JSON.stringify(s.parameters);

  const save = async (body: object) => {
    setMsg(null);
    try {
      await patch(`/strategies/${s.id}`, body);
      setMsg("Saved");
      onSaved();
    } catch (e) {
      setMsg(e instanceof Error ? e.message : String(e));
    }
  };

  return (
    <Panel
      title={<>{s.name} <span className="faint mono">v{s.version}</span> <Chip kind={s.enabled ? "OPEN" : ""}>{s.enabled ? "ENABLED" : "DISABLED"}</Chip></>}
      actions={<button className={`btn small ${s.enabled ? "" : "primary"}`} onClick={() => save({ enabled: !s.enabled })}>{s.enabled ? "Disable" : "Enable"}</button>}
    >
      <p className="muted" style={{ marginTop: 0, maxWidth: 900 }}>{s.description}</p>
      <div className="form-grid">
        {Object.entries(params).map(([k, v]) => (
          <label key={k} className={typeof v === "boolean" ? "check" : "field"}>
            {typeof v === "boolean" ? (
              <>
                <input type="checkbox" checked={v} onChange={(e) => setParams({ ...params, [k]: e.target.checked })} />
                {k.replace(/_/g, " ")}
              </>
            ) : (
              <>
                <span>{k.replace(/_/g, " ")} <small>(default {String(s.defaults[k])})</small></span>
                <input type="number" step="any" value={v} onChange={(e) => setParams({ ...params, [k]: Number(e.target.value) })} />
              </>
            )}
          </label>
        ))}
      </div>
      <div className="actions">
        <button className="btn primary" disabled={!dirty} onClick={() => save({ parameters: params })}>Save parameters</button>
        <button className="btn" onClick={() => setParams(s.defaults)}>Reset to defaults</button>
        <span className="faint" style={{ alignSelf: "center" }}>
          Signals so far: {Object.entries(s.signal_counts).map(([k, n]) => `${k.toLowerCase()} ${n}`).join(" · ") || "none"}
        </span>
        {msg && <span className="muted" style={{ alignSelf: "center" }}>{msg}</span>}
      </div>
    </Panel>
  );
}

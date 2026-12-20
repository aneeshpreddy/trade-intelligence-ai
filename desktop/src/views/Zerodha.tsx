import { useState } from "react";
import { del, get, post, put, type Settings, type ZerodhaStatus } from "../api";
import { Chip, Panel } from "../components/ui";
import { marketTime } from "../format";
import { usePoll } from "../hooks";

/** Zerodha (Kite Connect) as the NSE data source. Read-only: the app never sends orders. */
export function Zerodha({ s, set }: { s: Settings; set: (b: Settings["broker"]) => void }) {
  const st = usePoll<ZerodhaStatus>(() => get("/broker/zerodha"), 4000);
  const [key, setKey] = useState("");
  const [secret, setSecret] = useState("");
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null);
  const [busy, setBusy] = useState(false);
  const z = st.data;

  const run = async (f: () => Promise<{ ok: boolean; text: string } | void>) => {
    setBusy(true);
    setMsg(null);
    try {
      const r = await f();
      if (r) setMsg(r);
    } catch (e) {
      setMsg({ ok: false, text: e instanceof Error ? e.message : String(e) });
    } finally {
      setBusy(false);
      st.refresh();
    }
  };
  const saveCreds = () => run(async () => {
    await put("/broker/zerodha/credentials", { api_key: key.trim(), api_secret: secret.trim() });
    setKey("");
    setSecret("");
    return { ok: true, text: "Saved in the macOS Keychain. Now log in." };
  });
  const login = () => run(async () => {
    await post("/broker/zerodha/login", { open_browser: true });
    return { ok: true, text: "Zerodha's login page opened in your browser. Log in there; this panel updates when it's done." };
  });
  const test = () => run(async () => {
    const r = await post<{ ok: boolean; message: string }>("/broker/zerodha/test");
    return { ok: r.ok, text: r.message };
  });
  const remove = () => run(async () => {
    await del("/broker/zerodha");
    return { ok: true, text: "Removed the API key, secret and session from the Keychain." };
  });
  const copy = (t: string) => navigator.clipboard?.writeText(t);

  const chip = !z ? null
    : z.logged_in ? <Chip kind="up">LOGGED IN{z.user_id ? ` · ${z.user_id}` : ""}</Chip>
    : z.configured ? <Chip kind="sim">NOT LOGGED IN</Chip>
    : <Chip>NOT SET UP</Chip>;

  return (
    <Panel title="Zerodha · Kite Connect (NSE data)" actions={chip}>
      <p className="muted" style={{ marginTop: 0 }}>
        Real NSE prices and option chains from your Zerodha account, instead of Yahoo's delayed data. Read-only: the app
        never places orders. Market data needs the paid <b>Kite Connect</b> plan (₹500 a month per API key); the free
        Personal plan has no quotes or candles.
      </p>
      <ol className="steps">
        <li>Create an app at <span className="mono">developers.kite.trade</span> (Kite Connect).</li>
        <li>
          Set its redirect URL to <span className="mono">{z?.redirect_url ?? "…"}</span>{" "}
          {z && <button className="btn small" onClick={() => copy(z.redirect_url)}>Copy</button>}
        </li>
        <li>Paste the app's API key and secret here. They are stored in the macOS Keychain, not in any file.</li>
        <li>Log in once a day: Zerodha ends every session at 6 AM IST.</li>
      </ol>

      <div style={{ display: "flex", gap: 10, alignItems: "end", flexWrap: "wrap" }}>
        <label className="field"><span>API key {z?.api_key_hint && <span className="faint">(saved: {z.api_key_hint})</span>}</span>
          <input type="text" autoComplete="off" spellCheck={false} value={key} onChange={(e) => setKey(e.target.value)} />
        </label>
        <label className="field"><span>API secret</span>
          <input type="password" autoComplete="off" value={secret} onChange={(e) => setSecret(e.target.value)} />
        </label>
        <button className="btn" disabled={busy || !key || !secret} onClick={saveCreds}>Save key</button>
        <span className="spacer" />
        <button className="btn primary" disabled={busy || !z?.configured} onClick={login}>{z?.logged_in ? "Log in again" : "Log in to Zerodha"}</button>
        <button className="btn" disabled={busy || !z?.logged_in} onClick={test}>Test connection</button>
        <button className="btn danger" disabled={busy || !z?.configured} onClick={remove}>Remove</button>
      </div>
      {z?.logged_in && z.expires_at && (
        <p className="faint">Session valid until {marketTime(z.expires_at, "Asia/Kolkata")} IST.</p>
      )}
      {msg && <p className={msg.ok ? "muted" : "error-text"}>{msg.text}</p>}
      {!msg && z?.last_error && <p className="error-text">{z.last_error}</p>}

      <div className="section-title">NSE data source (real-data mode)</div>
      <div style={{ display: "flex", gap: 16 }}>
        <label className="check">
          <input type="radio" name="india" checked={s.broker.india_data === "YAHOO"} onChange={() => set({ india_data: "YAHOO" })} />
          Yahoo (free, delayed)
        </label>
        <label className="check">
          <input type="radio" name="india" checked={s.broker.india_data === "ZERODHA"} onChange={() => set({ india_data: "ZERODHA" })} />
          Zerodha, when logged in (Yahoo otherwise)
        </label>
      </div>
      <p className="faint" style={{ marginBottom: 0 }}>Takes effect when you save settings. US data always comes from Yahoo.</p>
    </Panel>
  );
}

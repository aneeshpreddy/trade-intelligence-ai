import { useEffect, useState } from "react";
import { Chip, Panel } from "../components/ui";

const inTauri = typeof window !== "undefined" && "__TAURI_INTERNALS__" in window;

/** Start at login: a macOS Launch Agent opens the app hidden in the menu bar, where monitoring runs. */
export function Background() {
  const [on, setOn] = useState<boolean | null>(null);
  const [err, setErr] = useState<string | null>(null);

  useEffect(() => {
    if (!inTauri) return;
    import("@tauri-apps/plugin-autostart")
      .then((a) => a.isEnabled())
      .then(setOn)
      .catch((e) => setErr(String(e)));
  }, []);

  const toggle = async (v: boolean) => {
    setErr(null);
    try {
      const a = await import("@tauri-apps/plugin-autostart");
      if (v) await a.enable();
      else await a.disable();
      setOn(await a.isEnabled());
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    }
  };

  return (
    <Panel title="Running in the background" actions={on ? <Chip kind="up">STARTS AT LOGIN</Chip> : null}>
      {inTauri ? (
        <label className="check">
          <input type="checkbox" checked={!!on} disabled={on === null} onChange={(e) => toggle(e.target.checked)} />
          Start at login, in the menu bar with the window hidden
        </label>
      ) : (
        <p className="muted" style={{ margin: 0 }}>Start at login is available in the desktop app.</p>
      )}
      {err && <p className="error-text">{err}</p>}
      <p className="faint" style={{ marginBottom: 0 }}>
        Closing the window keeps the app monitoring from the menu bar; quit it from the menu-bar icon. While the Mac sleeps
        nothing is fetched: on wake the app catches up, and bars that arrive late give no alerts. If you move the app (for
        example into Applications), turn this off and on again so macOS starts the new copy.
      </p>
    </Panel>
  );
}

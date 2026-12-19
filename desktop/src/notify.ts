// Desktop notifications through Tauri's notification plugin (falls back to the Web Notification API
// when the UI runs in a plain browser during development), plus an optional short alert tone.
import type { AlertItem } from "./api";

const inTauri = typeof window !== "undefined" && "__TAURI_INTERNALS__" in window;

let permission: boolean | null = null;

async function ensurePermission(): Promise<boolean> {
  if (permission !== null) return permission;
  try {
    if (inTauri) {
      const n = await import("@tauri-apps/plugin-notification");
      permission = (await n.isPermissionGranted()) || (await n.requestPermission()) === "granted";
    } else if ("Notification" in window) {
      permission = Notification.permission === "granted" || (await Notification.requestPermission()) === "granted";
    } else {
      permission = false;
    }
  } catch {
    permission = false;
  }
  return permission;
}

export async function notify(title: string, body: string): Promise<void> {
  if (!(await ensurePermission())) return;
  try {
    if (inTauri) {
      const n = await import("@tauri-apps/plugin-notification");
      n.sendNotification({ title, body });
    } else {
      new Notification(title, { body });
    }
  } catch {
    /* notifications are best-effort */
  }
}

let audio: AudioContext | null = null;

export function beep(kind: AlertItem["level"]): void {
  try {
    audio ??= new AudioContext();
    const ctx = audio;
    const notes = kind === "ERROR" ? [330, 247] : kind === "TRADE" ? [660, 880] : [880, 1175];
    notes.forEach((f, i) => {
      const o = ctx.createOscillator();
      const g = ctx.createGain();
      o.type = "sine";
      o.frequency.value = f;
      const t = ctx.currentTime + i * 0.12;
      g.gain.setValueAtTime(0.0001, t);
      g.gain.exponentialRampToValueAtTime(0.12, t + 0.02);
      g.gain.exponentialRampToValueAtTime(0.0001, t + 0.11);
      o.connect(g).connect(ctx.destination);
      o.start(t);
      o.stop(t + 0.12);
    });
  } catch {
    /* audio is optional */
  }
}

export { ensurePermission };

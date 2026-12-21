const CCY: Record<string, string> = { INR: "₹", USD: "$" };

export function num(v: number | null | undefined, digits = 2): string {
  if (v === null || v === undefined || Number.isNaN(v)) return "—";
  return v.toLocaleString("en-US", { minimumFractionDigits: digits, maximumFractionDigits: digits });
}

export function money(v: number | null | undefined, currency: string, digits = 2): string {
  if (v === null || v === undefined || Number.isNaN(v)) return "—";
  const sign = v < 0 ? "−" : "";
  const locale = currency === "INR" ? "en-IN" : "en-US";
  return `${sign}${CCY[currency] ?? ""}${Math.abs(v).toLocaleString(locale, { minimumFractionDigits: digits, maximumFractionDigits: digits })}`;
}

export function signed(v: number | null | undefined, digits = 2, suffix = ""): string {
  if (v === null || v === undefined || Number.isNaN(v)) return "—";
  return `${v > 0 ? "+" : v < 0 ? "−" : ""}${Math.abs(v).toFixed(digits)}${suffix}`;
}

export function compact(v: number | null | undefined): string {
  if (v === null || v === undefined) return "—";
  const a = Math.abs(v);
  if (a >= 1e7) return `${(v / 1e7).toFixed(2)}Cr`;
  if (a >= 1e5) return `${(v / 1e5).toFixed(2)}L`;
  if (a >= 1e3) return `${(v / 1e3).toFixed(1)}K`;
  return `${v}`;
}

const fmtCache = new Map<string, Intl.DateTimeFormat>();
function fmt(tz: string, opts: Intl.DateTimeFormatOptions): Intl.DateTimeFormat {
  const key = tz + JSON.stringify(opts);
  let f = fmtCache.get(key);
  if (!f) {
    f = new Intl.DateTimeFormat("en-GB", { timeZone: tz, ...opts });
    fmtCache.set(key, f);
  }
  return f;
}

/** Date/time in the exchange's timezone (e.g. Asia/Kolkata, America/New_York). */
export function marketTime(iso: string | number | null | undefined, tz: string, withDate = true): string {
  if (iso === null || iso === undefined) return "—";
  const d = typeof iso === "number" ? new Date(iso * 1000) : new Date(iso);
  const t = fmt(tz, { hour: "2-digit", minute: "2-digit", hour12: false }).format(d);
  if (!withDate) return t;
  return `${fmt(tz, { day: "2-digit", month: "short" }).format(d)} ${t}`;
}

export function tzLabel(tz: string): string {
  return tz === "Asia/Kolkata" ? "IST" : tz === "America/New_York" ? "ET" : tz;
}

export const TZ: Record<string, string> = { IN: "Asia/Kolkata", US: "America/New_York" };

export function pnlClass(v: number | null | undefined): string {
  if (!v) return "";
  return v > 0 ? "up" : "down";
}

export function strategyName(id: string | null): string {
  if (!id) return "—";
  return {
    trend_breakout: "Trend Breakout", pattern_reversal: "Pattern Reversal", trend_following: "Trend Following",
    pullback_uptrend: "Pullback in Uptrend", index_trend: "Index Trend",
  }[id] ?? id;
}

import type { ReactNode } from "react";
import type { DataFilter } from "../api";

export function Panel(props: { title?: ReactNode; actions?: ReactNode; children: ReactNode; className?: string; bodyClass?: string; flush?: boolean }) {
  return (
    <section className={`panel ${props.className ?? ""}`}>
      {props.title !== undefined && (
        <div className="panel-head">
          {props.title}
          <span className="spacer" />
          {props.actions}
        </div>
      )}
      <div className={props.flush ? props.bodyClass : `panel-body ${props.bodyClass ?? ""}`}>{props.children}</div>
    </section>
  );
}

export function Chip({ kind, children }: { kind?: string | null; children: ReactNode }) {
  return <span className={`chip ${kind ?? ""}`}>{children}</span>;
}

export function Seg<T extends string>({ value, options, onChange }: { value: T; options: readonly T[]; onChange: (v: T) => void }) {
  return (
    <div className="seg">
      {options.map((o) => (
        <button key={o} className={o === value ? "on" : ""} onClick={() => onChange(o)}>
          {o}
        </button>
      ))}
    </div>
  );
}

export function Empty({ children }: { children: ReactNode }) {
  return <div className="empty">{children}</div>;
}

export function trendKind(state: string | null | undefined): string {
  return state === "BULLISH" ? "up" : state === "BEARISH" ? "down" : "";
}

/** The simulated / real-data filter on lists; defaults to the app's current mode. */
export const DATA_LABELS = ["Simulated", "Real data", "Both"] as const;
export type DataLabel = (typeof DATA_LABELS)[number];
export const DATA_FILTER: Record<DataLabel, DataFilter> = { Simulated: "simulated", "Real data": "real", Both: "all" };
export const defaultDataLabel = (live: boolean): DataLabel => (live ? "Real data" : "Simulated");

import type { ReactNode } from "react";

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

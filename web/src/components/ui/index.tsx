import type { ReactNode } from "react";

import type { RunEvent, RunStatus } from "@/lib/api";
import { clock, describe, DOMAIN_COLOR, pct, RISK_CLASS, STATUS, TONE_TEXT, type Tone } from "@/lib/format";
import { cn } from "@/lib/utils";

// Project components, styled to web/DESIGN.md. shadcn/ui primitives live beside this file (button, input, label).

/** The page title block: a 48px weight-200 title, the dominant rule, one line of description. */
export function PageHeader({ title, description, eyebrow, action }: {
  title: ReactNode;
  description?: ReactNode;
  eyebrow?: ReactNode;
  action?: ReactNode;
}) {
  return (
    <header className="flex flex-wrap items-end justify-between gap-6">
      <div className="min-w-0 max-w-4xl">
        {eyebrow && <div className="mb-2">{eyebrow}</div>}
        <h1 className="font-display text-display font-extralight tracking-tight text-fg">{title}</h1>
        <span aria-hidden className="mt-4 block w-16 border-t-4 border-dominant" />
        {description && <div className="mt-4 max-w-prose text-body text-muted">{description}</div>}
      </div>
      {action}
    </header>
  );
}

/** A titled panel: 1px border, one radius, no shadow. `flush` drops the body padding (for tables and lists). */
export function Card({ title, action, children, className, flush = false }: {
  title?: ReactNode;
  action?: ReactNode;
  children: ReactNode;
  className?: string;
  flush?: boolean;
}) {
  return (
    <section className={cn("rounded-lg border border-line bg-panel", className)}>
      {(title || action) && (
        <header className="flex min-h-12 flex-wrap items-center justify-between gap-x-4 gap-y-2 border-b border-line px-4 py-2">
          <h2 className="text-label text-fg">{title}</h2>
          {action}
        </header>
      )}
      <div className={flush ? undefined : "p-4"}>{children}</div>
    </section>
  );
}

/** Small print beside a card title or under a block: 12px, weight 400. */
export function Meta({ children, className }: { children: ReactNode; className?: string }) {
  return <span className={cn("text-meta text-faint", className)}>{children}</span>;
}

/** A section label inside a card: 12px, 800, uppercase. */
export function SectionLabel({ children, className }: { children: ReactNode; className?: string }) {
  return <div className={cn("text-label text-muted", className)}>{children}</div>;
}

export interface Metric {
  label: string;
  value: ReactNode;
  unit?: string;
  hint?: ReactNode;
  /** weight 800 and the tone's color: for the one figure that needs attention now */
  strong?: Tone;
}

/** Metrics as one strip with 1px dividers (not a row of tiles). Cells share the row and wrap on narrow screens. */
export function MetricStrip({ items, className }: { items: Metric[]; className?: string }) {
  return (
    <dl className={cn("flex flex-wrap overflow-hidden rounded-lg border border-line bg-panel", className)}>
      {items.map((m) => (
        <div key={m.label} className="-ml-px -mt-px min-w-0 flex-1 basis-40 border-l border-t border-line px-6 py-4">
          <dt className="text-label text-muted">{m.label}</dt>
          <dd className={cn("mt-2 font-display text-display tabular-nums",
            m.strong ? cn("font-extrabold", TONE_TEXT[m.strong]) : "font-extralight text-fg")}>
            {m.value}
            {m.unit && <span className="ml-1 font-sans text-body font-normal text-muted">{m.unit}</span>}
          </dd>
          {m.hint && <dd className="text-meta text-faint">{m.hint}</dd>}
        </div>
      ))}
    </dl>
  );
}

export function StatusBadge({ status }: { status: RunStatus }) {
  const s = STATUS[status] ?? { label: status, className: "bg-panel-2 text-muted" };
  return (
    <span className={cn("inline-flex h-6 items-center gap-2 whitespace-nowrap rounded-full px-2 text-label", s.className)}>
      {(status === "investigating" || status === "executing") && (
        <span className="size-2 animate-pulse rounded-full bg-current" aria-hidden />
      )}
      {s.label}
    </span>
  );
}

export function RiskBadge({ risk }: { risk: string }) {
  return (
    <span className={cn("inline-flex h-6 items-center whitespace-nowrap rounded-full px-2 text-label", RISK_CLASS[risk] ?? "bg-panel-2 text-muted")}>
      {risk} risk
    </span>
  );
}

/** A plain chip for a name or an id (not a status). */
export function Chip({ children, className }: { children: ReactNode; className?: string }) {
  return (
    <span className={cn("inline-flex h-6 items-center rounded-lg bg-panel-2 px-2 font-mono text-meta text-fg", className)}>
      {children}
    </span>
  );
}

export function DomainDot({ domain }: { domain: string }) {
  return (
    <span className="inline-flex items-center gap-2">
      <span className="size-2 rounded-full" style={{ background: DOMAIN_COLOR[domain] ?? "var(--faint)" }} aria-hidden />
      {domain}
    </span>
  );
}

export function ProbBars({ probs }: { probs: Record<string, number> }) {
  const rows = Object.entries(probs).sort((a, b) => b[1] - a[1]);
  return (
    <div className="space-y-2">
      {rows.map(([domain, p]) => (
        <div key={domain} className="grid grid-cols-[6rem_1fr_3rem] items-center gap-4">
          <DomainDot domain={domain} />
          <div className="h-2 overflow-hidden rounded-full bg-panel-2">
            <div className="h-full rounded-full" style={{ width: `${Math.max(1, p * 100)}%`, background: DOMAIN_COLOR[domain] }} />
          </div>
          <span className="text-right tabular-nums text-muted">{pct(p)}</span>
        </div>
      ))}
    </div>
  );
}

const TONE_DOT: Record<Tone, string> = {
  neutral: "bg-faint",
  info: "bg-dominant",
  good: "bg-ok",
  warn: "bg-warn",
  bad: "bg-bad",
};

export function Timeline({ events, showRun = false, empty = "Nothing yet." }: {
  events: RunEvent[];
  showRun?: boolean;
  empty?: string;
}) {
  if (events.length === 0) return <Empty>{empty}</Empty>;
  return (
    <ol className="space-y-2">
      {events.map((e) => {
        const line = describe(e);
        return (
          <li key={`${e.run_id}-${e.id}`} className="grid grid-cols-[4.5rem_1rem_1fr] gap-2">
            <time className="text-meta leading-6 tabular-nums text-faint">{clock(e.at)}</time>
            <span className={cn("mt-2 size-2 rounded-full", TONE_DOT[line.tone])} aria-hidden />
            <div className="min-w-0">
              <div className="text-fg">
                {showRun && <span className="mr-2 font-mono text-meta text-faint">{e.run_id.slice(4, 10)}</span>}
                {line.text}
              </div>
              {line.detail && <div className="truncate text-meta text-muted" title={line.detail}>{line.detail}</div>}
            </div>
          </li>
        );
      })}
    </ol>
  );
}

export function Empty({ children }: { children: ReactNode }) {
  return <p className="py-4 text-faint">{children}</p>;
}

/** An error line: the bad color, always with words. */
export function Problem({ children }: { children: ReactNode }) {
  return <p role="alert" className="text-bad">{children}</p>;
}

/** A table header cell and body cell with the rhythm of web/DESIGN.md (40px rows). */
export function Th({ children, className }: { children?: ReactNode; className?: string }) {
  return <th className={cn("h-10 whitespace-nowrap px-4 text-left align-middle text-label text-muted", className)}>{children}</th>;
}

export function Td({ children, className, title }: { children?: ReactNode; className?: string; title?: string }) {
  return <td className={cn("px-4 py-2 align-top", className)} title={title}>{children}</td>;
}

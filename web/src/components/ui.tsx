import clsx from "clsx";
import type { ReactNode } from "react";

import type { RunEvent, RunStatus } from "@/lib/api";
import { clock, describe, DOMAIN_COLOR, pct, RISK_CLASS, STATUS, type Tone } from "@/lib/format";

export function Card({ title, action, children, className }: {
  title?: ReactNode;
  action?: ReactNode;
  children: ReactNode;
  className?: string;
}) {
  return (
    <section className={clsx("rounded-xl border border-line bg-panel shadow-sm", className)}>
      {(title || action) && (
        <header className="flex items-center justify-between gap-3 border-b border-line px-4 py-3">
          <h2 className="text-sm font-semibold text-fg">{title}</h2>
          {action}
        </header>
      )}
      <div className="p-4">{children}</div>
    </section>
  );
}

export function StatusBadge({ status }: { status: RunStatus }) {
  const s = STATUS[status] ?? { label: status, className: "bg-slate-500/15" };
  return (
    <span className={clsx("inline-flex items-center gap-1.5 rounded-full px-2.5 py-0.5 text-xs font-medium", s.className)}>
      {(status === "investigating" || status === "executing") && (
        <span className="h-1.5 w-1.5 animate-pulse rounded-full bg-current" aria-hidden />
      )}
      {s.label}
    </span>
  );
}

export function RiskBadge({ risk }: { risk: string }) {
  return (
    <span className={clsx("rounded px-1.5 py-0.5 text-[11px] font-medium uppercase tracking-wide", RISK_CLASS[risk])}>
      {risk} risk
    </span>
  );
}

export function DomainDot({ domain }: { domain: string }) {
  return (
    <span className="inline-flex items-center gap-1.5">
      <span className="h-2 w-2 rounded-full" style={{ background: DOMAIN_COLOR[domain] ?? "#8892a0" }} aria-hidden />
      {domain}
    </span>
  );
}

export function StatTile({ label, value, hint }: { label: string; value: ReactNode; hint?: string }) {
  return (
    <div className="rounded-xl border border-line bg-panel px-4 py-3 shadow-sm">
      <div className="text-xs font-medium uppercase tracking-wide text-muted">{label}</div>
      <div className="mt-1 text-2xl font-semibold tabular-nums text-fg">{value}</div>
      {hint && <div className="mt-0.5 text-xs text-faint">{hint}</div>}
    </div>
  );
}

export function ProbBars({ probs }: { probs: Record<string, number> }) {
  const rows = Object.entries(probs).sort((a, b) => b[1] - a[1]);
  return (
    <div className="space-y-2">
      {rows.map(([domain, p]) => (
        <div key={domain} className="grid grid-cols-[6rem_1fr_3rem] items-center gap-3 text-sm">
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
  neutral: "bg-slate-400",
  info: "bg-sky-500",
  good: "bg-emerald-500",
  warn: "bg-amber-500",
  bad: "bg-rose-500",
};

export function Timeline({ events, showRun = false, empty = "Nothing yet." }: {
  events: RunEvent[];
  showRun?: boolean;
  empty?: string;
}) {
  if (events.length === 0) return <p className="text-sm text-faint">{empty}</p>;
  return (
    <ol className="space-y-2.5">
      {events.map((e) => {
        const line = describe(e);
        return (
          <li key={`${e.run_id}-${e.id}`} className="grid grid-cols-[4.5rem_0.75rem_1fr] gap-2 text-sm">
            <time className="pt-0.5 text-xs tabular-nums text-faint">{clock(e.at)}</time>
            <span className={clsx("mt-1.5 h-2 w-2 rounded-full", TONE_DOT[line.tone])} aria-hidden />
            <div className="min-w-0">
              <div className="text-fg">
                {showRun && <span className="mr-1.5 font-mono text-xs text-faint">{e.run_id.slice(4, 10)}</span>}
                {line.text}
              </div>
              {line.detail && <div className="truncate text-xs text-muted" title={line.detail}>{line.detail}</div>}
            </div>
          </li>
        );
      })}
    </ol>
  );
}

export function Empty({ children }: { children: ReactNode }) {
  return <p className="py-6 text-center text-sm text-faint">{children}</p>;
}

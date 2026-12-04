"use client";

import clsx from "clsx";
import { ArrowLeft, CircleStop } from "lucide-react";
import Link from "next/link";
import { useParams } from "next/navigation";
import { useCallback, useEffect, useState } from "react";

import { ApprovalCard } from "@/components/ApprovalCard";
import { Card, DomainDot, Empty, ProbBars, RiskBadge, StatusBadge, Timeline } from "@/components/ui";
import { api, API, TERMINAL, type Approval, type RunDetail, type RunEvent } from "@/lib/api";
import { useEventStream } from "@/lib/events";
import { actionText, clock, pct } from "@/lib/format";

const REFRESH_ON = new Set(["status", "decided", "approval_requested", "approval_decided", "stage_finished", "finished"]);

const VERDICT_CLASS: Record<string, string> = {
  owner: "bg-emerald-500/15 text-emerald-700 dark:text-emerald-300",
  not_mine: "bg-slate-500/15 text-slate-600 dark:text-slate-300",
  unsure: "bg-amber-500/20 text-amber-800 dark:text-amber-300",
};

const STANCE_CLASS: Record<string, string> = {
  supports: "text-emerald-600 dark:text-emerald-400",
  contradicts: "text-rose-600 dark:text-rose-400",
  cannot_tell: "text-muted",
};

export default function RunPage() {
  const { id } = useParams<{ id: string }>();
  const [run, setRun] = useState<RunDetail | null>(null);
  const [events, setEvents] = useState<RunEvent[]>([]);
  const [pending, setPending] = useState<Approval[]>([]);
  const [error, setError] = useState<string | null>(null);

  const refresh = useCallback(() => {
    api.run(id).then((r) => { setRun(r); setError(null); }).catch((e) => setError(e.message));
    api.approvals("pending").then((a) => setPending(a.filter((x) => x.run_id === id))).catch(() => undefined);
  }, [id]);

  useEffect(refresh, [refresh]);

  const onEvent = useCallback((e: RunEvent) => {
    setEvents((old) => (old.some((x) => x.id === e.id) ? old : [...old, e]));
    if (REFRESH_ON.has(e.event)) refresh();
  }, [refresh]);
  const stream = useEventStream(id ? `${API}/runs/${id}/events` : null, onEvent, "finished");

  if (error && !run) {
    return <div className="mx-auto max-w-3xl"><Card><Empty>Could not load this run: {error}</Empty></Card></div>;
  }
  if (!run) return <div className="mx-auto max-w-3xl"><Empty>Loading…</Empty></div>;

  const d = run.resolution?.deliberation;
  const plan = run.resolution?.plan;
  const live = !TERMINAL.includes(run.status);

  return (
    <div className="mx-auto max-w-7xl space-y-6">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <Link href="/" className="inline-flex items-center gap-1 text-xs text-muted hover:text-fg">
            <ArrowLeft className="h-3.5 w-3.5" aria-hidden /> Operations
          </Link>
          <h1 className="mt-1 flex flex-wrap items-center gap-3 text-xl font-semibold text-fg">
            {run.title} <StatusBadge status={run.status} />
          </h1>
          <p className="font-mono text-xs text-faint">{run.incident_id} · {run.priority} · {run.id} · started {clock(run.created_at)}</p>
          {run.outcome && <p className="mt-1 text-sm text-muted">{run.outcome}{run.error && ` (${run.error})`}</p>}
        </div>
        {live && (
          <button
            onClick={() => api.cancelRun(run.id).then(refresh).catch((e) => setError(e.message))}
            className="inline-flex items-center gap-1.5 rounded-lg border border-line px-3 py-1.5 text-sm text-muted hover:bg-panel-2 hover:text-fg"
          >
            <CircleStop className="h-4 w-4" aria-hidden /> Cancel run
          </button>
        )}
      </div>

      {pending.map((a) => (
        <ApprovalCard key={a.id} approval={a} precedents={plan?.precedents} onDecided={refresh} showRunLink={false} />
      ))}

      <div className="grid grid-cols-1 gap-6 lg:grid-cols-[1fr_26rem]">
        <div className="min-w-0 space-y-6">
          {plan && (
            <Card
              title={<>Plan: <span className="capitalize">{plan.kind}</span></>}
              action={<span className="text-xs text-muted">{pct(plan.confidence)} sure · expected loss {plan.expected_loss}</span>}
            >
              <p className="text-sm text-fg">{plan.root_cause}</p>
              {plan.actions.length > 0 && (
                <ol className="mt-3 space-y-1.5">
                  {plan.actions.map((a, i) => (
                    <li key={i} className="flex flex-wrap items-center gap-2 rounded-lg bg-panel-2 px-3 py-2 text-sm">
                      <span className="text-xs font-semibold text-muted">stage {a.stage}</span>
                      <code className="font-mono text-fg">{actionText(a)}</code>
                      <RiskBadge risk={a.risk} />
                    </li>
                  ))}
                </ol>
              )}
              <div className="mt-4 overflow-x-auto">
                <table className="w-full text-sm">
                  <thead className="text-left text-xs uppercase tracking-wide text-muted">
                    <tr><th className="pb-1.5 font-medium">Options considered</th>
                      <th className="pb-1.5 text-right font-medium">P(fixed)</th><th className="pb-1.5 text-right font-medium">Expected loss</th></tr>
                  </thead>
                  <tbody className="divide-y divide-line">
                    {plan.options.map((o, i) => (
                      <tr key={i} className={clsx(o.chosen && "font-medium text-fg")}>
                        <td className="py-1.5 pr-3">{o.chosen ? "▶ " : ""}{o.label}</td>
                        <td className="py-1.5 text-right tabular-nums">{pct(o.p_fixed)}</td>
                        <td className="py-1.5 text-right tabular-nums">{o.expected_loss.toFixed(2)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
              {plan.policy && (
                <div className="mt-4">
                  <div className="text-xs font-medium uppercase tracking-wide text-muted">
                    Policy agent: {plan.policy.approved ? "approved" : "not approved"}{plan.policy.needs_human && ", a person must say yes"}
                  </div>
                  <ul className="mt-1 list-disc pl-5 text-sm text-muted">{plan.policy.reasons.map((r, i) => <li key={i}>{r}</li>)}</ul>
                </div>
              )}
              {plan.precedents.length > 0 && (
                <div className="mt-4">
                  <div className="text-xs font-medium uppercase tracking-wide text-muted">Similar past incidents (history agent)</div>
                  <ul className="mt-1 space-y-0.5 text-sm text-muted">
                    {plan.precedents.map((p) => (
                      <li key={p.incident_id}>
                        <span className="tabular-nums">{Math.round(p.similarity * 100)}%</span> alike · owner {p.owner ?? "?"} · fixed by {p.fix.join("; ") || "a person"}
                      </li>
                    ))}
                  </ul>
                </div>
              )}
            </Card>
          )}

          {d && (
            <Card title="Agents' answers" action={<span className="text-xs text-muted">{d.calls.length} calls · {run.cost_units} cost units</span>}>
              <ul className="space-y-3">
                {d.proposals.map((p, i) => (
                  <li key={i} className="rounded-lg border border-line p-3">
                    <div className="flex flex-wrap items-center gap-2 text-sm">
                      <span className="font-medium text-fg">{p.agent_id}</span>
                      <span className={clsx("rounded-full px-2 py-0.5 text-xs font-medium", VERDICT_CLASS[p.verdict])}>{p.verdict.replace("_", " ")}</span>
                      <span className="text-xs text-muted"><DomainDot domain={p.domain} /></span>
                      <span className="text-xs text-faint" title="self-reported: the controller does not trust it">self-reported {pct(p.confidence)}</span>
                    </div>
                    {p.root_cause && <p className="mt-1 text-sm text-fg">{p.root_cause}</p>}
                    {p.actions.map((a, j) => (
                      <div key={j} className="mt-1.5 flex flex-wrap items-center gap-2 text-xs">
                        <code className="font-mono text-muted">fix: {actionText(a)}</code><RiskBadge risk={a.risk} />
                      </div>
                    ))}
                    {p.findings.length > 0 && (
                      <ul className="mt-1.5 space-y-0.5 text-xs text-muted">
                        {p.findings.slice(0, 3).map((f, j) => <li key={j}><span className="text-faint">[{f.tool}]</span> {f.fact}</li>)}
                      </ul>
                    )}
                    {d.reviews.filter((r) => r.claim_agent === p.agent_id && r.claim_domain === p.domain).map((r, j) => (
                      <div key={j} className="mt-1.5 text-xs">
                        <span className={STANCE_CLASS[r.stance]}>{r.reviewer} {r.stance.replace("_", " ")}</span>
                        <span className="text-muted"> · {r.reason}</span>
                      </div>
                    ))}
                  </li>
                ))}
              </ul>
              {(d.escalations.length > 0 || d.transfers.length > 0) && (
                <ul className="mt-3 space-y-0.5 text-xs text-muted">
                  {[...d.transfers, ...d.escalations].map((t, i) => <li key={i}>↪ {t}</li>)}
                </ul>
              )}
            </Card>
          )}

          {run.execution.length > 0 && (
            <Card title="Execution">
              <ol className="space-y-2">
                {run.execution.map((s) => (
                  <li key={s.stage} className="rounded-lg bg-panel-2 px-3 py-2 text-sm">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="font-medium text-fg">Stage {s.stage}</span>
                      <span className="text-xs text-muted">{s.decision}</span>
                      <span className={clsx("text-xs font-medium", s.healthy ? "text-emerald-600 dark:text-emerald-400" : s.healthy === false ? "text-rose-600 dark:text-rose-400" : "text-muted")}>
                        {s.healthy ? "healthy after this stage" : s.healthy === false ? "still broken" : "not verified"}
                      </span>
                    </div>
                    {s.outcomes.map((o, i) => <div key={i} className="text-xs text-muted">{o.intent}: {o.status}{o.detail && ` (${o.detail})`}</div>)}
                  </li>
                ))}
              </ol>
            </Card>
          )}
        </div>

        <div className="space-y-6">
          <Card
            title="Live timeline"
            action={<span className={clsx("text-xs", stream === "live" ? "text-emerald-600 dark:text-emerald-400" : "text-faint")}>{stream}</span>}
          >
            <Timeline events={events} empty="Connecting to the live feed…" />
          </Card>
          {d && (
            <Card title="Routing" action={<span className="text-xs text-muted">team: {d.routing.team.join(" + ")}</span>}>
              <ProbBars probs={d.routing.owner_probs} />
              <p className="mt-3 text-xs text-faint">
                Classifier probabilities before any agent answered; the team is the calibrated (conformal) set.
              </p>
            </Card>
          )}
        </div>
      </div>
    </div>
  );
}

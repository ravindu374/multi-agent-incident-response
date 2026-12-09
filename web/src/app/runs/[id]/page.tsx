"use client";

import { ArrowLeft, CircleStop } from "lucide-react";
import Link from "next/link";
import { useParams } from "next/navigation";
import { useCallback, useEffect, useState } from "react";

import { ApprovalCard } from "@/components/ApprovalCard";
import { Card, DomainDot, Empty, Meta, PageHeader, Problem, ProbBars, RiskBadge, SectionLabel, StatusBadge, Td, Th, Timeline } from "@/components/ui";
import { Button } from "@/components/ui/button";
import { api, API, TERMINAL, type Approval, type RunDetail, type RunEvent } from "@/lib/api";
import { useEventStream } from "@/lib/events";
import { actionText, clock, pct } from "@/lib/format";
import { cn } from "@/lib/utils";

const REFRESH_ON = new Set(["status", "decided", "approval_requested", "approval_decided", "stage_finished", "finished"]);

const VERDICT_CLASS: Record<string, string> = {
  owner: "bg-ok/15 text-ok",
  not_mine: "bg-panel-2 text-muted",
  unsure: "bg-warn/15 text-warn",
};

const STANCE_CLASS: Record<string, string> = {
  supports: "text-ok",
  contradicts: "text-bad",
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
    <div className="mx-auto max-w-7xl space-y-8">
      <PageHeader
        eyebrow={
          <Link href="/" className="inline-flex items-center gap-2 text-label text-muted hover:text-fg">
            <ArrowLeft className="size-4" aria-hidden /> Operations
          </Link>
        }
        title={run.title}
        description={
          <div className="space-y-2">
            <div className="flex flex-wrap items-center gap-x-4 gap-y-2">
              <StatusBadge status={run.status} />
              <span className="font-mono text-meta text-faint">{run.incident_id} · {run.priority} · {run.id} · started {clock(run.created_at)}</span>
            </div>
            {run.outcome && <div>{run.outcome}{run.error && ` (${run.error})`}</div>}
          </div>
        }
        action={live && (
          <Button variant="outline" onClick={() => api.cancelRun(run.id).then(refresh).catch((e) => setError(e.message))}>
            <CircleStop aria-hidden /> Cancel run
          </Button>
        )}
      />
      {error && <Problem>{error}</Problem>}

      {pending.map((a) => (
        <ApprovalCard key={a.id} approval={a} precedents={plan?.precedents} onDecided={refresh} showRunLink={false} />
      ))}

      <div className="grid grid-cols-1 gap-6 lg:grid-cols-[1fr_26rem]">
        <div className="min-w-0 space-y-6">
          {plan && (
            <Card
              title={<>Plan: {plan.kind}</>}
              action={<Meta>{pct(plan.confidence)} sure · expected loss {plan.expected_loss}</Meta>}
            >
              <p className="max-w-prose text-fg">{plan.root_cause}</p>
              {plan.actions.length > 0 && (
                <ol className="mt-4 space-y-2">
                  {plan.actions.map((a, i) => (
                    <li key={i} className="flex flex-wrap items-center gap-2 rounded-lg bg-panel-2 px-4 py-2">
                      <span className="text-label text-muted">stage {a.stage}</span>
                      <code className="font-mono text-fg">{actionText(a)}</code>
                      <RiskBadge risk={a.risk} />
                    </li>
                  ))}
                </ol>
              )}
              <div className="mt-6 overflow-x-auto">
                <table className="w-full">
                  <thead className="border-b border-line">
                    <tr>
                      <Th className="pl-0">Options considered</Th>
                      <Th className="text-right">P(fixed)</Th>
                      <Th className="pr-0 text-right">Expected loss</Th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-line">
                    {plan.options.map((o, i) => (
                      <tr key={i} className={o.chosen ? "font-extrabold text-fg" : "text-muted"}>
                        <Td className="pl-0">{o.chosen ? "▶ " : ""}{o.label}</Td>
                        <Td className="text-right tabular-nums">{pct(o.p_fixed)}</Td>
                        <Td className="pr-0 text-right tabular-nums">{o.expected_loss.toFixed(2)}</Td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
              {plan.policy && (
                <div className="mt-6">
                  <SectionLabel>
                    Policy agent: {plan.policy.approved ? "approved" : "not approved"}{plan.policy.needs_human && ", a person must say yes"}
                  </SectionLabel>
                  <ul className="mt-2 list-disc pl-6 text-muted">{plan.policy.reasons.map((r, i) => <li key={i}>{r}</li>)}</ul>
                </div>
              )}
              {plan.precedents.length > 0 && (
                <div className="mt-6">
                  <SectionLabel>Similar past incidents (history agent)</SectionLabel>
                  <ul className="mt-2 text-muted">
                    {plan.precedents.map((p) => (
                      <li key={p.incident_id}>
                        <span className="font-extrabold tabular-nums text-fg">{Math.round(p.similarity * 100)}%</span> alike · owner{" "}
                        {p.owner ?? "?"} · fixed by {p.fix.join("; ") || "a person"}
                      </li>
                    ))}
                  </ul>
                </div>
              )}
            </Card>
          )}

          {d && (
            <Card title="Agents' answers" action={<Meta>{d.calls.length} calls · {run.cost_units} cost units</Meta>}>
              <ul className="space-y-4">
                {d.proposals.map((p, i) => (
                  <li key={i} className="rounded-lg border border-line p-4">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="font-extrabold text-fg">{p.agent_id}</span>
                      <span className={cn("inline-flex h-6 items-center rounded-full px-2 text-label", VERDICT_CLASS[p.verdict])}>
                        {p.verdict.replace("_", " ")}
                      </span>
                      <span className="text-muted"><DomainDot domain={p.domain} /></span>
                      <span title="self-reported: the controller does not trust it"><Meta>self-reported {pct(p.confidence)}</Meta></span>
                    </div>
                    {p.root_cause && <p className="mt-2 max-w-prose text-fg">{p.root_cause}</p>}
                    {p.actions.map((a, j) => (
                      <div key={j} className="mt-2 flex flex-wrap items-center gap-2">
                        <code className="font-mono text-meta text-muted">fix: {actionText(a)}</code><RiskBadge risk={a.risk} />
                      </div>
                    ))}
                    {p.findings.length > 0 && (
                      <ul className="mt-2 text-meta text-muted">
                        {p.findings.slice(0, 3).map((f, j) => <li key={j}><span className="font-mono text-faint">[{f.tool}]</span> {f.fact}</li>)}
                      </ul>
                    )}
                    {d.reviews.filter((r) => r.claim_agent === p.agent_id && r.claim_domain === p.domain).map((r, j) => (
                      <div key={j} className="mt-2 text-meta">
                        <span className={cn("font-extrabold", STANCE_CLASS[r.stance])}>{r.reviewer} {r.stance.replace("_", " ")}</span>
                        <span className="text-muted"> · {r.reason}</span>
                      </div>
                    ))}
                  </li>
                ))}
              </ul>
              {(d.escalations.length > 0 || d.transfers.length > 0) && (
                <ul className="mt-4 text-meta text-muted">
                  {[...d.transfers, ...d.escalations].map((t, i) => <li key={i}>↪ {t}</li>)}
                </ul>
              )}
            </Card>
          )}

          {run.execution.length > 0 && (
            <Card title="Execution">
              <ol className="space-y-2">
                {run.execution.map((s) => (
                  <li key={s.stage} className="rounded-lg bg-panel-2 px-4 py-2">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="font-extrabold text-fg">Stage {s.stage}</span>
                      <Meta>{s.decision}</Meta>
                      <span className={cn("text-label", s.healthy ? "text-ok" : s.healthy === false ? "text-bad" : "text-muted")}>
                        {s.healthy ? "healthy after this stage" : s.healthy === false ? "still broken" : "not verified"}
                      </span>
                    </div>
                    {s.outcomes.map((o, i) => <div key={i} className="text-meta text-muted">{o.intent}: {o.status}{o.detail && ` (${o.detail})`}</div>)}
                  </li>
                ))}
              </ol>
            </Card>
          )}
        </div>

        <div className="space-y-6">
          <Card
            title="Live timeline"
            action={
              <span className={cn("inline-flex items-center gap-2 text-label", stream === "live" ? "text-accent" : "text-faint")}>
                {stream === "live" && <span className="size-2 animate-pulse rounded-full bg-accent" aria-hidden />}
                {stream}
              </span>
            }
          >
            <Timeline events={events} empty="Connecting to the live feed…" />
          </Card>
          {d && (
            <Card title="Routing" action={<Meta>team: {d.routing.team.join(" + ")}</Meta>}>
              <ProbBars probs={d.routing.owner_probs} />
              <p className="mt-4 text-meta text-faint">
                Classifier probabilities before any agent answered; the team is the calibrated (conformal) set.
              </p>
            </Card>
          )}
        </div>
      </div>
    </div>
  );
}

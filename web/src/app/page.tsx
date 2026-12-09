"use client";

import { Play, Search } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useState } from "react";

import { useFeed } from "@/components/Feed";
import { Card, Empty, Meta, MetricStrip, PageHeader, Problem, StatusBadge, Td, Th, Timeline } from "@/components/ui";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { api, type IncidentItem, type RunSummary, type Stats } from "@/lib/api";
import { ago, minutesParts, pct } from "@/lib/format";
import { cn } from "@/lib/utils";


function StartIncident() {
  const router = useRouter();
  const [q, setQ] = useState("");
  const [items, setItems] = useState<IncidentItem[]>([]);
  const [total, setTotal] = useState(0);
  const [error, setError] = useState<string | null>(null);
  const [starting, setStarting] = useState<string | null>(null);

  useEffect(() => {
    const timer = setTimeout(() => {
      api.incidents(q, 6).then((page) => { setItems(page.items); setTotal(page.total); setError(null); })
        .catch((e) => setError(e.message));
    }, 200);
    return () => clearTimeout(timer);
  }, [q]);

  async function start(id: string) {
    setStarting(id);
    try {
      const run = await api.startRun(id);
      router.push(`/runs/${run.id}`);
    } catch (e) {
      setError((e as Error).message);
      setStarting(null);
    }
  }

  return (
    <Card title="Start an incident" action={<Meta>{total} available</Meta>}>
      <div className="relative">
        <Search className="pointer-events-none absolute left-4 top-1/2 size-4 -translate-y-1/2 text-faint" aria-hidden />
        <Input
          className="pl-10" aria-label="Search incidents"
          placeholder="SchemaMismatch, lock, CPU, login" value={q} onChange={(e) => setQ(e.target.value)}
        />
      </div>
      {error && <div className="mt-2"><Problem>{error}</Problem></div>}
      <ul className="mt-2 divide-y divide-line">
        {items.map((i) => (
          <li key={i.incident_id} className="flex items-center gap-4 py-2">
            <div className="min-w-0 flex-1">
              <div className="truncate text-fg">{i.alerts.join(", ") || i.title}</div>
              <div className="font-mono text-meta text-faint">{i.incident_id} · {i.priority}</div>
            </div>
            <Button size="sm" variant="outline" onClick={() => start(i.incident_id)} disabled={starting !== null}>
              <Play aria-hidden /> {starting === i.incident_id ? "Starting…" : "Run"}
            </Button>
          </li>
        ))}
      </ul>
    </Card>
  );
}

export default function OperationsPage() {
  const { events, tick } = useFeed();
  const [stats, setStats] = useState<Stats | null>(null);
  const [runs, setRuns] = useState<RunSummary[]>([]);

  useEffect(() => {
    const timer = setTimeout(() => {  // a burst of events causes one refetch, not dozens
      api.stats().then(setStats).catch(() => undefined);
      api.runs(20).then((page) => setRuns(page.items)).catch(() => undefined);
    }, 150);
    return () => clearTimeout(timer);
  }, [tick]);

  // counted by the service over every run, not just the 20 listed below; undefined from an older service
  const active = stats?.active;
  const recent = events.slice(-25).reverse();
  const waiting = stats?.pending_approvals ?? 0;
  const toPlan = minutesParts(stats?.mean_minutes_to_plan);
  const toResolve = minutesParts(stats?.mean_minutes_to_resolve);

  return (
    <div className="mx-auto max-w-7xl space-y-8">
      <PageHeader
        title={<>Operations</>}
        description="Incidents investigated by specialist agents over A2A; risky fixes wait for a person."
        action={
          <div className="flex items-end gap-4" aria-label={active == null ? "active incidents unknown" : `${active} active incidents`}>
            <span className={cn("font-display text-hero font-extralight tabular-nums", active ? "text-dominant" : "text-faint")}>
              {active ?? "–"}
            </span>
            <span className="pb-6 text-label text-muted">active<br />now</span>
          </div>
        }
      />

      <MetricStrip items={[
        { label: "Needs approval", value: stats ? waiting : "–", hint: "a person must say yes", strong: waiting > 0 ? "warn" : undefined },
        { label: "Resolved", value: pct(stats?.resolved_share), hint: "of verified runs" },
        { label: "Time to plan", ...toPlan, hint: "mean" },
        { label: "Time to resolve", ...toResolve, hint: "mean" },
        { label: "Agent calls", value: stats?.agent_calls ?? "–", hint: stats ? `${stats.cost_units} cost units` : undefined },
      ]} />

      <div className="grid grid-cols-1 gap-6 lg:grid-cols-[1fr_24rem]">
        <div className="min-w-0 space-y-6">
          <Card title="Runs" flush>
            {runs.length === 0 ? <div className="px-4"><Empty>No runs yet: pick one under “Start an incident”.</Empty></div> : (
              <div className="overflow-x-auto">
                <table className="w-full">
                  <thead className="border-b border-line">
                    <tr>
                      <Th>Incident</Th><Th>Status</Th><Th>Plan</Th>
                      <Th className="hidden sm:table-cell">Owner</Th>
                      <Th className="hidden text-right 2xl:table-cell">Calls</Th>
                      <Th className="hidden text-right sm:table-cell">Started</Th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-line">
                    {runs.map((r) => (
                      <tr key={r.id} className="hover:bg-panel-2">
                        <Td>
                          <Link href={`/runs/${r.id}`} className="block">
                            <div className="text-fg">{r.title}</div>
                            <div className="font-mono text-meta text-faint">{r.incident_id} · {r.priority}</div>
                          </Link>
                        </Td>
                        <Td><StatusBadge status={r.status} /></Td>
                        <Td className="whitespace-nowrap text-muted">{r.plan_kind ?? "–"}{r.confidence != null && ` · ${pct(r.confidence)}`}</Td>
                        <Td className="hidden text-muted sm:table-cell">{r.owner ?? "–"}</Td>
                        <Td className="hidden text-right tabular-nums text-muted 2xl:table-cell">{r.agent_calls || "–"}</Td>
                        <Td className="hidden whitespace-nowrap text-right text-meta leading-6 text-faint sm:table-cell">{ago(r.created_at)}</Td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </Card>
          <Card title="Live activity" action={<Meta>all runs, newest first</Meta>}>
            <Timeline events={recent} showRun empty="Waiting for activity…" />
          </Card>
        </div>
        <StartIncident />
      </div>
    </div>
  );
}

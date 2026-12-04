"use client";

import { Play, Search } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useState } from "react";

import { useFeed } from "@/components/Feed";
import { Card, Empty, StatTile, StatusBadge, Timeline } from "@/components/ui";
import { api, type IncidentItem, type RunSummary, type Stats } from "@/lib/api";
import { ago, minutes, pct } from "@/lib/format";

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
    <Card title="Start an incident" action={<span className="text-xs text-faint">{total} available</span>}>
      <label className="flex items-center gap-2 rounded-lg border border-line bg-panel-2 px-3 py-2">
        <Search className="h-4 w-4 text-faint" aria-hidden />
        <input
          className="w-full bg-transparent text-sm text-fg outline-none placeholder:text-faint"
          placeholder="Search alerts, e.g. SchemaMismatch, lock, CPU, login" value={q} onChange={(e) => setQ(e.target.value)}
        />
      </label>
      {error && <p className="mt-2 text-sm text-rose-600 dark:text-rose-400">{error}</p>}
      <ul className="mt-3 divide-y divide-line">
        {items.map((i) => (
          <li key={i.incident_id} className="flex items-center gap-3 py-2">
            <div className="min-w-0 flex-1">
              <div className="truncate text-sm text-fg">{i.alerts.join(", ") || i.title}</div>
              <div className="font-mono text-xs text-faint">{i.incident_id} · {i.priority}</div>
            </div>
            <button
              onClick={() => start(i.incident_id)} disabled={starting !== null}
              className="inline-flex items-center gap-1.5 rounded-lg bg-accent px-3 py-1.5 text-xs font-medium text-white hover:opacity-90 disabled:opacity-50"
            >
              <Play className="h-3.5 w-3.5" aria-hidden /> {starting === i.incident_id ? "Starting…" : "Run"}
            </button>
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

  const active = runs.filter((r) => ["queued", "investigating", "awaiting_approval", "executing"].includes(r.status)).length;
  const recent = events.slice(-25).reverse();

  return (
    <div className="mx-auto max-w-7xl space-y-6">
      <div>
        <h1 className="text-xl font-semibold text-fg">Operations</h1>
        <p className="text-sm text-muted">Incidents investigated by specialist agents over A2A; risky fixes wait for a person.</p>
      </div>

      <div className="grid grid-cols-2 gap-3 lg:grid-cols-6">
        <StatTile label="Active" value={active} hint="investigating or waiting" />
        <StatTile label="Needs approval" value={stats?.pending_approvals ?? "–"} />
        <StatTile label="Resolved" value={pct(stats?.resolved_share)} hint="of verified runs" />
        <StatTile label="Time to plan" value={minutes(stats?.mean_minutes_to_plan)} hint="mean" />
        <StatTile label="Time to resolve" value={minutes(stats?.mean_minutes_to_resolve)} hint="mean" />
        <StatTile label="Agent calls" value={stats?.agent_calls ?? "–"} hint={stats ? `${stats.cost_units} cost units` : undefined} />
      </div>

      <div className="grid grid-cols-1 gap-6 lg:grid-cols-[1fr_24rem]">
        <div className="min-w-0 space-y-6">
          <Card title="Runs">
            {runs.length === 0 ? <Empty>No runs yet: pick one under “Start an incident”.</Empty> : (
              <div className="overflow-x-auto">
                <table className="w-full text-sm">
                  <thead className="text-left text-xs uppercase tracking-wide text-muted">
                    <tr><th className="pb-2 font-medium">Incident</th><th className="pb-2 font-medium">Status</th>
                      <th className="pb-2 font-medium">Plan</th><th className="hidden pb-2 font-medium sm:table-cell">Owner</th>
                      <th className="hidden pb-2 text-right font-medium sm:table-cell">Calls</th><th className="hidden pb-2 text-right font-medium sm:table-cell">Started</th></tr>
                  </thead>
                  <tbody className="divide-y divide-line">
                    {runs.map((r) => (
                      <tr key={r.id} className="hover:bg-panel-2">
                        <td className="py-2 pr-3">
                          <Link href={`/runs/${r.id}`} className="block">
                            <div className="text-fg">{r.title}</div>
                            <div className="font-mono text-xs text-faint">{r.incident_id} · {r.priority}</div>
                          </Link>
                        </td>
                        <td className="py-2 pr-3"><StatusBadge status={r.status} /></td>
                        <td className="py-2 pr-3 text-muted">{r.plan_kind ?? "–"}{r.confidence != null && ` · ${pct(r.confidence)}`}</td>
                        <td className="hidden py-2 pr-3 text-muted sm:table-cell">{r.owner ?? "–"}</td>
                        <td className="hidden py-2 pr-3 text-right tabular-nums text-muted sm:table-cell">{r.agent_calls || "–"}</td>
                        <td className="hidden py-2 text-right text-xs text-faint sm:table-cell">{ago(r.created_at)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </Card>
          <Card title="Live activity" action={<span className="text-xs text-faint">all runs, newest first</span>}>
            <Timeline events={recent} showRun empty="Waiting for activity…" />
          </Card>
        </div>
        <StartIncident />
      </div>
    </div>
  );
}

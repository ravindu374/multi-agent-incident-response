"use client";

import clsx from "clsx";
import { useEffect, useState } from "react";

import { useFeed } from "@/components/Feed";
import { Card, DomainDot, Empty } from "@/components/ui";
import { api, type AgentInfo } from "@/lib/api";

const ROLE_ORDER: Record<string, number> = { specialist: 0, generalist: 1, policy: 2, history: 3 };

export default function AgentsPage() {
  const { tick } = useFeed();
  const [agents, setAgents] = useState<AgentInfo[]>([]);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    const timer = setTimeout(() => {
      api.agents().then((a) => { setAgents(a); setError(null); }).catch((e) => setError(e.message));
    }, 300);
    return () => clearTimeout(timer);
  }, [tick]);

  const sorted = [...agents].sort((a, b) =>
    (ROLE_ORDER[a.role] ?? 9) - (ROLE_ORDER[b.role] ?? 9) || (a.domains[0] ?? "").localeCompare(b.domains[0] ?? "") ||
    a.tier.localeCompare(b.tier));

  return (
    <div className="mx-auto max-w-6xl space-y-6">
      <div>
        <h1 className="text-xl font-semibold text-fg">Agents</h1>
        <p className="text-sm text-muted">
          The agent pool from its A2A Agent Cards: specialists per domain in a fast and a strong tier, a generalist,
          the policy agent and the history agent. Calls and latency are this service's live counters.
        </p>
      </div>
      {error && <p className="text-sm text-rose-600 dark:text-rose-400">{error}</p>}
      <Card>
        {sorted.length === 0 ? <Empty>No agents.</Empty> : (
          <div className="overflow-x-auto">
            <table className="w-full text-sm">
              <thead className="text-left text-xs uppercase tracking-wide text-muted">
                <tr>
                  <th className="pb-2 font-medium">Agent</th><th className="pb-2 font-medium">Role</th>
                  <th className="pb-2 font-medium">Domain</th><th className="pb-2 font-medium">Model</th>
                  <th className="pb-2 font-medium">Status</th><th className="pb-2 text-right font-medium">Answered</th>
                  <th className="pb-2 text-right font-medium">Failed</th><th className="pb-2 text-right font-medium">Latency</th>
                  <th className="pb-2 text-right font-medium">Cost/call</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-line">
                {sorted.map((a) => (
                  <tr key={a.agent_id}>
                    <td className="py-2 pr-3 font-medium text-fg">{a.agent_id}</td>
                    <td className="py-2 pr-3 text-muted">{a.role}{a.role === "specialist" && ` · ${a.tier}`}</td>
                    <td className="py-2 pr-3 text-muted">
                      {a.domains.length === 0 ? "–" : a.domains.length > 1 ? "all" : <DomainDot domain={a.domains[0]} />}
                    </td>
                    <td className="max-w-[16rem] truncate py-2 pr-3 font-mono text-xs text-muted" title={a.model}>{a.model}</td>
                    <td className="py-2 pr-3">
                      <span className={clsx("inline-flex items-center gap-1.5 text-xs",
                        a.status === "up" ? "text-emerald-600 dark:text-emerald-400" : "text-rose-600 dark:text-rose-400")}>
                        <span className="h-1.5 w-1.5 rounded-full bg-current" aria-hidden />{a.status}
                        {a.in_flight > 0 && <span className="text-muted"> · {a.in_flight} working</span>}
                      </span>
                    </td>
                    <td className="py-2 pr-3 text-right tabular-nums text-muted">{a.successes}</td>
                    <td className={clsx("py-2 pr-3 text-right tabular-nums", a.failures ? "text-rose-600 dark:text-rose-400" : "text-muted")}>{a.failures}</td>
                    <td className="py-2 pr-3 text-right tabular-nums text-muted">{a.latency_s == null ? "–" : `${a.latency_s}s`}</td>
                    <td className="py-2 text-right tabular-nums text-muted">{a.cost_units}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Card>
    </div>
  );
}

"use client";

import { useEffect, useState } from "react";

import { useFeed } from "@/components/Feed";
import { Card, DomainDot, Empty, PageHeader, Problem, Td, Th } from "@/components/ui";
import { api, type AgentInfo } from "@/lib/api";
import { cn } from "@/lib/utils";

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
  const up = agents.filter((a) => a.status === "up").length;

  return (
    <div className="mx-auto max-w-6xl space-y-8">
      <PageHeader
        title={<>Agents</>}
        description={
          <>
            The agent pool from its A2A Agent Cards: specialists per domain in a fast and a strong tier, a
            generalist, the policy agent and the history agent. Calls and latency are this service&apos;s live
            counters.
          </>
        }
        action={agents.length > 0 && (
          <div className="flex items-end gap-2">
            <span className="font-display text-display font-extralight tabular-nums text-fg">
              <strong className="font-extrabold">{up}</strong>/{agents.length}
            </span>
            <span className="pb-2 text-label text-muted">up</span>
          </div>
        )}
      />
      {error && <Problem>{error}</Problem>}
      <Card flush>
        {sorted.length === 0 ? <div className="px-4"><Empty>No agents.</Empty></div> : (
          <div className="overflow-x-auto">
            <table className="w-full">
              <thead className="border-b border-line">
                <tr>
                  <Th>Agent · model</Th><Th>Role</Th><Th>Domain</Th><Th>Status</Th>
                  <Th className="text-right">Answered</Th><Th className="text-right">Failed</Th>
                  <Th className="text-right">Latency</Th><Th className="text-right">Cost/call</Th>
                </tr>
              </thead>
              <tbody className="divide-y divide-line">
                {sorted.map((a) => (
                  <tr key={a.agent_id}>
                    <Td>
                      <div className="whitespace-nowrap font-extrabold text-fg">{a.agent_id}</div>
                      <div className="max-w-64 truncate font-mono text-meta text-faint" title={a.model}>{a.model}</div>
                    </Td>
                    <Td className="whitespace-nowrap text-muted">{a.role}{a.role === "specialist" && ` · ${a.tier}`}</Td>
                    <Td className="whitespace-nowrap text-muted">
                      {a.domains.length === 0 ? "–" : a.domains.length > 1 ? "all" : <DomainDot domain={a.domains[0]} />}
                    </Td>
                    <Td>
                      <span className={cn("inline-flex items-center gap-2 whitespace-nowrap", a.status === "up" ? "text-ok" : "text-bad")}>
                        <span className="size-2 rounded-full bg-current" aria-hidden />{a.status}
                        {a.in_flight > 0 && <span className="text-muted"> · {a.in_flight} working</span>}
                      </span>
                    </Td>
                    <Td className="text-right tabular-nums text-muted">{a.successes}</Td>
                    <Td className={cn("text-right tabular-nums", a.failures ? "font-extrabold text-bad" : "text-muted")}>{a.failures}</Td>
                    <Td className="text-right tabular-nums text-muted">{a.latency_s == null ? "–" : `${a.latency_s}s`}</Td>
                    <Td className="text-right tabular-nums text-muted">{a.cost_units}</Td>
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

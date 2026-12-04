"use client";

import clsx from "clsx";
import Link from "next/link";
import { useEffect, useState } from "react";

import { ApprovalCard } from "@/components/ApprovalCard";
import { useFeed } from "@/components/Feed";
import { Card, Empty } from "@/components/ui";
import { api, type Approval } from "@/lib/api";
import { actionText, ago } from "@/lib/format";

const DECIDED_CLASS: Record<string, string> = {
  approved: "text-emerald-600 dark:text-emerald-400",
  rejected: "text-rose-600 dark:text-rose-400",
  expired: "text-amber-700 dark:text-amber-400",
  cancelled: "text-muted",
};

export default function ApprovalsPage() {
  const { tick } = useFeed();
  const [approvals, setApprovals] = useState<Approval[]>([]);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    api.approvals().then((a) => { setApprovals(a); setError(null); }).catch((e) => setError(e.message));
  }, [tick]);

  const pending = approvals.filter((a) => a.status === "pending");
  const decided = approvals.filter((a) => a.status !== "pending");

  return (
    <div className="mx-auto max-w-5xl space-y-6">
      <div>
        <h1 className="text-xl font-semibold text-fg">Approval center</h1>
        <p className="text-sm text-muted">
          Fixes the policy agent will not let run alone: high risk, irreversible while unsure, or a P1 while unsure.
          Each decision is bound to the exact actions shown; if they change, an old decision no longer counts.
        </p>
      </div>
      {error && <p className="text-sm text-rose-600 dark:text-rose-400">{error}</p>}
      {pending.length === 0 ? <Card><Empty>Nothing is waiting for approval.</Empty></Card>
        : pending.map((a) => <ApprovalCard key={a.id} approval={a} />)}
      <Card title="Decided">
        {decided.length === 0 ? <Empty>No decisions yet.</Empty> : (
          <ul className="divide-y divide-line">
            {decided.map((a) => (
              <li key={a.id} className="flex flex-wrap items-center gap-x-4 gap-y-1 py-2 text-sm">
                <span className={clsx("w-20 font-medium capitalize", DECIDED_CLASS[a.status])}>{a.status}</span>
                <Link href={`/runs/${a.run_id}`} className="font-mono text-xs text-accent hover:underline">{a.incident_id}</Link>
                <span className="min-w-0 flex-1 truncate text-muted">stage {a.stage}: {a.actions.map(actionText).join("; ")}</span>
                <span className="text-xs text-faint">{a.operator ? `${a.operator} · ` : ""}{ago(a.decided_at ?? a.created_at)}</span>
              </li>
            ))}
          </ul>
        )}
      </Card>
    </div>
  );
}

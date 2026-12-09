"use client";

import Link from "next/link";
import { useEffect, useState } from "react";

import { ApprovalCard } from "@/components/ApprovalCard";
import { useFeed } from "@/components/Feed";
import { Card, Empty, Meta, PageHeader, Problem } from "@/components/ui";
import { api, type Approval } from "@/lib/api";
import { actionText, ago } from "@/lib/format";
import { cn } from "@/lib/utils";

const DECIDED_CLASS: Record<string, string> = {
  approved: "text-ok",
  rejected: "text-bad",
  expired: "text-warn",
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
    <div className="mx-auto max-w-5xl space-y-8">
      <PageHeader
        title={<>Approval <strong className="font-extrabold">center</strong></>}
        description={
          <>
            Fixes the policy agent will not let run alone: high risk, irreversible while unsure, or a P1 while
            unsure. Each decision is bound to the exact actions shown; if they change, an old decision no longer
            counts.
          </>
        }
      />
      {error && <Problem>{error}</Problem>}
      <div className="space-y-6">
        {pending.length === 0 ? <Card><Empty>Nothing is waiting for approval.</Empty></Card>
          : pending.map((a) => <ApprovalCard key={a.id} approval={a} />)}
      </div>
      <Card title="Decided" flush>
        {decided.length === 0 ? <div className="px-4"><Empty>No decisions yet.</Empty></div> : (
          <ul className="divide-y divide-line">
            {decided.map((a) => (
              <li key={a.id} className="flex flex-wrap items-center gap-x-4 gap-y-1 px-4 py-2">
                <span className={cn("w-24 text-label", DECIDED_CLASS[a.status])}>{a.status}</span>
                <Link href={`/runs/${a.run_id}`} className="font-mono text-meta text-accent underline-offset-4 hover:underline">
                  {a.incident_id}
                </Link>
                <span className="min-w-0 flex-1 truncate text-muted">stage {a.stage}: {a.actions.map(actionText).join("; ")}</span>
                <Meta>{a.operator ? `${a.operator} · ` : ""}{ago(a.decided_at ?? a.created_at)}</Meta>
              </li>
            ))}
          </ul>
        )}
      </Card>
    </div>
  );
}

"use client";

import { Check, ShieldAlert, X } from "lucide-react";
import Link from "next/link";
import { useEffect, useState } from "react";

import { api, ApiError, type Approval, type Precedent } from "@/lib/api";
import { actionText, ago, clock } from "@/lib/format";
import { savedOperator, saveOperator } from "@/lib/operator";

import { Meta, Problem, RiskBadge, SectionLabel } from "./ui";
import { Button } from "./ui/button";
import { Input } from "./ui/input";
import { Label } from "./ui/label";

export function ApprovalCard({ approval, precedents = [], onDecided, showRunLink = true }: {
  approval: Approval;
  precedents?: Precedent[];
  onDecided?: (a: Approval) => void;
  showRunLink?: boolean;
}) {
  const [operator, setOperator] = useState("");
  const [comment, setComment] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => setOperator(savedOperator()), []);

  async function decide(decision: "approve" | "reject") {
    if (!operator.trim()) {
      setError("Enter your name: every decision is recorded with who made it.");
      return;
    }
    setBusy(true);
    setError(null);
    try {
      saveOperator(operator.trim());
      // the stage_hash binds this decision to exactly these actions: if they changed, the service refuses
      const result = await api.decide(approval.id, { decision, operator: operator.trim(), stage_hash: approval.stage_hash, comment });
      onDecided?.(result);
    } catch (e) {
      const status = e instanceof ApiError ? e.status : 0;
      setError(status === 410 ? "This request expired: the stage did not run."
        : status === 409 ? `Not applied: ${(e as Error).message}`
        : `Could not reach the service: ${(e as Error).message}`);
    } finally {
      setBusy(false);
    }
  }

  const nameId = `operator-${approval.id}`;
  const commentId = `comment-${approval.id}`;
  return (
    <article className="rounded-lg border border-line border-l-4 border-l-warn bg-panel">
      <header className="flex min-h-12 flex-wrap items-center justify-between gap-x-4 gap-y-2 border-b border-line px-4 py-2">
        <div className="flex flex-wrap items-center gap-2">
          <ShieldAlert className="size-4 text-warn" aria-hidden />
          <span className="text-label text-fg">Stage {approval.stage} needs your approval</span>
          <span className="font-mono text-meta text-faint">{approval.incident_id}</span>
        </div>
        <div className="flex items-center gap-4 text-meta text-muted">
          <span>requested {ago(approval.created_at)}</span>
          {showRunLink && <Link className="text-accent underline-offset-4 hover:underline" href={`/runs/${approval.run_id}`}>open incident</Link>}
        </div>
      </header>
      <div className="space-y-4 p-4">
        <div>
          <SectionLabel>Root cause</SectionLabel>
          <p className="mt-1 text-fg">{approval.root_cause}</p>
        </div>
        <div>
          <SectionLabel>Will run</SectionLabel>
          <ul className="mt-2 space-y-2">
            {approval.actions.map((a, i) => (
              <li key={i} className="rounded-lg bg-panel-2 px-4 py-2">
                <div className="flex flex-wrap items-center gap-2">
                  <code className="font-mono text-fg">{actionText(a)}</code>
                  <RiskBadge risk={a.risk} />
                </div>
                {a.rationale && <div className="text-meta text-muted">{a.rationale}</div>}
              </li>
            ))}
          </ul>
        </div>
        {precedents.length > 0 && (
          <div>
            <SectionLabel>Similar past incidents</SectionLabel>
            <ul className="mt-1 text-meta text-muted">
              {precedents.slice(0, 3).map((p) => (
                <li key={p.incident_id}>
                  {Math.round(p.similarity * 100)}% alike · owner {p.owner ?? "?"} · fixed by {p.fix.join("; ") || "a person"}
                </li>
              ))}
            </ul>
          </div>
        )}
        <div className="grid gap-4 sm:grid-cols-[16rem_1fr]">
          <div className="space-y-2">
            <Label htmlFor={nameId}>Your name</Label>
            <Input id={nameId} value={operator} onChange={(e) => setOperator(e.target.value)} maxLength={80} />
          </div>
          <div className="space-y-2">
            <Label htmlFor={commentId}>Comment (what you checked)</Label>
            <Input id={commentId} value={comment} onChange={(e) => setComment(e.target.value)} />
          </div>
        </div>
        {error && <Problem>{error}</Problem>}
        <div className="flex flex-wrap items-center gap-2">
          <Button variant="ok" onClick={() => decide("approve")} disabled={busy}>
            <Check aria-hidden /> Approve stage {approval.stage}
          </Button>
          <Button variant="outline" onClick={() => decide("reject")} disabled={busy}>
            <X aria-hidden /> Reject
          </Button>
          <Meta className="ml-2">expires {clock(approval.expires_at)}</Meta>
        </div>
      </div>
    </article>
  );
}

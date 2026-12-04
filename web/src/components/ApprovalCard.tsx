"use client";

import { Check, ShieldAlert, X } from "lucide-react";
import Link from "next/link";
import { useEffect, useState } from "react";

import { api, ApiError, type Approval, type Precedent } from "@/lib/api";
import { actionText, ago } from "@/lib/format";

import { RiskBadge } from "./ui";

const OPERATOR_KEY = "a2a-oncall.operator";

function savedOperator(): string {
  try {
    return localStorage.getItem(OPERATOR_KEY) ?? "";
  } catch {
    return "";
  }
}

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
      try {
        localStorage.setItem(OPERATOR_KEY, operator.trim());
      } catch {
        /* private window: fine */
      }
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

  return (
    <article className="rounded-xl border border-amber-500/40 bg-panel shadow-sm">
      <header className="flex flex-wrap items-center justify-between gap-2 border-b border-line px-4 py-3">
        <div className="flex items-center gap-2">
          <ShieldAlert className="h-4 w-4 text-amber-500" aria-hidden />
          <span className="text-sm font-semibold text-fg">Stage {approval.stage} needs your approval</span>
          <span className="font-mono text-xs text-faint">{approval.incident_id}</span>
        </div>
        <div className="flex items-center gap-3 text-xs text-muted">
          <span>requested {ago(approval.created_at)}</span>
          {showRunLink && <Link className="text-accent hover:underline" href={`/runs/${approval.run_id}`}>open incident</Link>}
        </div>
      </header>
      <div className="space-y-3 p-4">
        <div>
          <div className="text-xs font-medium uppercase tracking-wide text-muted">Root cause</div>
          <p className="text-sm text-fg">{approval.root_cause}</p>
        </div>
        <div>
          <div className="text-xs font-medium uppercase tracking-wide text-muted">Will run</div>
          <ul className="mt-1 space-y-1.5">
            {approval.actions.map((a, i) => (
              <li key={i} className="rounded-lg bg-panel-2 px-3 py-2 text-sm">
                <div className="flex flex-wrap items-center gap-2">
                  <code className="font-mono text-fg">{actionText(a)}</code>
                  <RiskBadge risk={a.risk} />
                </div>
                {a.rationale && <div className="mt-0.5 text-xs text-muted">{a.rationale}</div>}
              </li>
            ))}
          </ul>
        </div>
        {precedents.length > 0 && (
          <div>
            <div className="text-xs font-medium uppercase tracking-wide text-muted">Similar past incidents</div>
            <ul className="mt-1 space-y-0.5 text-xs text-muted">
              {precedents.slice(0, 3).map((p) => (
                <li key={p.incident_id}>
                  {Math.round(p.similarity * 100)}% alike · owner {p.owner ?? "?"} · fixed by {p.fix.join("; ") || "a person"}
                </li>
              ))}
            </ul>
          </div>
        )}
        <div className="grid gap-2 sm:grid-cols-[12rem_1fr]">
          <input
            className="rounded-lg border border-line bg-panel-2 px-3 py-2 text-sm text-fg placeholder:text-faint"
            placeholder="Your name" value={operator} onChange={(e) => setOperator(e.target.value)} aria-label="Operator name"
          />
          <input
            className="rounded-lg border border-line bg-panel-2 px-3 py-2 text-sm text-fg placeholder:text-faint"
            placeholder="Comment (what you checked)" value={comment} onChange={(e) => setComment(e.target.value)} aria-label="Comment"
          />
        </div>
        {error && <p className="text-sm text-rose-600 dark:text-rose-400">{error}</p>}
        <div className="flex flex-wrap items-center gap-2">
          <button
            onClick={() => decide("approve")} disabled={busy}
            className="inline-flex items-center gap-1.5 rounded-lg bg-emerald-600 px-3.5 py-2 text-sm font-medium text-white hover:bg-emerald-700 disabled:opacity-50"
          >
            <Check className="h-4 w-4" aria-hidden /> Approve stage {approval.stage}
          </button>
          <button
            onClick={() => decide("reject")} disabled={busy}
            className="inline-flex items-center gap-1.5 rounded-lg border border-line px-3.5 py-2 text-sm font-medium text-fg hover:bg-panel-2 disabled:opacity-50"
          >
            <X className="h-4 w-4" aria-hidden /> Reject
          </button>
          <span className="text-xs text-faint">expires {new Date(approval.expires_at).toLocaleTimeString()}</span>
        </div>
      </div>
    </article>
  );
}

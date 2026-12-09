import type { PlannedAction, RunEvent, RunStatus, SwitchMode } from "./api";

export const DOMAIN_COLOR: Record<string, string> = {
  network: "#257de0",
  data: "#f47230",
  infra: "#00a884",
  security: "#d99a00",
};

export const STATUS: Record<RunStatus, { label: string; className: string }> = {
  queued: { label: "Queued", className: "bg-slate-500/15 text-slate-600 dark:text-slate-300" },
  investigating: { label: "Investigating", className: "bg-sky-500/15 text-sky-700 dark:text-sky-300" },
  awaiting_approval: { label: "Needs approval", className: "bg-amber-500/20 text-amber-800 dark:text-amber-300" },
  executing: { label: "Executing", className: "bg-sky-500/15 text-sky-700 dark:text-sky-300" },
  resolved: { label: "Resolved", className: "bg-emerald-500/15 text-emerald-700 dark:text-emerald-300" },
  unresolved: { label: "Unresolved", className: "bg-rose-500/15 text-rose-700 dark:text-rose-300" },
  escalated: { label: "Escalated", className: "bg-violet-500/15 text-violet-700 dark:text-violet-300" },
  planned: { label: "Planned (dry run)", className: "bg-slate-500/15 text-slate-600 dark:text-slate-300" },
  failed: { label: "Failed", className: "bg-rose-500/15 text-rose-700 dark:text-rose-300" },
  cancelled: { label: "Cancelled", className: "bg-slate-500/15 text-slate-600 dark:text-slate-300" },
};

/** The execution gateway's kill switch, in words. */
export const SWITCH: Record<SwitchMode, { label: string; help: string; className: string; tone: Tone }> = {
  on: {
    label: "On",
    help: "Fixes that earned it run on their own; everything else waits for a person.",
    className: "bg-emerald-500/15 text-emerald-700 dark:text-emerald-300",
    tone: "good",
  },
  pause: {
    label: "Paused",
    help: "Nothing runs on its own: every fix waits for a person's yes.",
    className: "bg-amber-500/20 text-amber-800 dark:text-amber-300",
    tone: "warn",
  },
  freeze: {
    label: "Frozen",
    help: "Nothing runs at all, not even a fix a person approved.",
    className: "bg-rose-500/15 text-rose-700 dark:text-rose-300",
    tone: "bad",
  },
};

const SWITCH_VERB: Record<SwitchMode, string> = {
  on: "switched automatic fixes back on",
  pause: "paused automatic fixes",
  freeze: "froze the execution gateway",
};

export const RISK_CLASS: Record<string, string> = {
  low: "bg-emerald-500/15 text-emerald-700 dark:text-emerald-300",
  medium: "bg-amber-500/20 text-amber-800 dark:text-amber-300",
  high: "bg-rose-500/15 text-rose-700 dark:text-rose-300",
};

export function pct(value: number | null | undefined, digits = 0): string {
  return value == null ? "–" : `${(value * 100).toFixed(digits)}%`;
}

export function clock(iso: string | null | undefined): string {
  if (!iso) return "–";
  return new Date(iso).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" });
}

export function ago(iso: string | null | undefined): string {
  if (!iso) return "–";
  const seconds = Math.max(0, (Date.now() - new Date(iso).getTime()) / 1000);
  if (seconds < 60) return `${Math.round(seconds)}s ago`;
  if (seconds < 3600) return `${Math.round(seconds / 60)}m ago`;
  return `${Math.round(seconds / 3600)}h ago`;
}

export function minutes(value: number | null | undefined): string {
  if (value == null) return "–";
  return value < 1 ? `${Math.round(value * 60)}s` : `${value.toFixed(1)} min`;
}

export function actionText(a: PlannedAction): string {
  const params = Object.entries(a.params)
    .map(([k, v]) => `${k}=${typeof v === "object" ? JSON.stringify(v) : String(v)}`)
    .join(", ");
  return `${a.intent} on ${a.target}${params ? ` (${params})` : ""}`;
}

export type Tone = "neutral" | "info" | "good" | "warn" | "bad";

const KIND_VERB: Record<string, string> = {
  investigate: "investigate",
  review: "review a fix",
  policy: "check the plan",
  history: "look up similar incidents",
  remember: "remember the outcome",
};

/** One readable timeline line per event: what happened, in plain words (never an agent's full reasoning). */
export function describe(e: RunEvent): { text: string; detail?: string; tone: Tone } {
  const d = e.data;
  switch (e.event) {
    case "run_created":
      return { text: `Incident received: ${d.title}`, detail: `${d.incident_id} · ${d.priority}`, tone: "info" };
    case "status":
      return { text: `Status: ${STATUS[d.status as RunStatus]?.label ?? d.status}`, detail: d.outcome, tone: "neutral" };
    case "routed": {
      const probs = Object.entries(d.owner_probs as Record<string, number>)
        .sort((a, b) => b[1] - a[1])
        .map(([k, v]) => `${k} ${pct(v)}`)
        .join(" · ");
      return { text: `Routed to ${(d.team as string[]).join(" + ")} (${d.priority})`, detail: probs, tone: "info" };
    }
    case "call_started":
      return { text: `${d.agent} asked to ${KIND_VERB[d.kind] ?? d.kind}${d.domain && d.domain !== "-" ? ` (${d.domain})` : ""}`, tone: "neutral" };
    case "call_finished": {
      if (!d.ok) return { text: `${d.agent} failed`, detail: d.error, tone: "bad" };
      const s = d.summary ?? {};
      if (s.verdict) {
        const fixes = (s.fixes as string[]).join("; ");
        return {
          text: `${d.agent}: ${s.verdict.replace("_", " ")}${s.root_cause ? ` — ${s.root_cause}` : ""}`,
          detail: fixes ? `fix: ${fixes} · ${d.seconds}s` : `${d.seconds}s`,
          tone: s.verdict === "owner" ? "good" : "neutral",
        };
      }
      if (s.stance) {
        return {
          text: `${d.agent} ${s.stance.replace("_", " ")} ${s.claim_agent}'s fix`,
          detail: s.reason,
          tone: s.stance === "supports" ? "good" : s.stance === "contradicts" ? "warn" : "neutral",
        };
      }
      if ("approved" in s) {
        return {
          text: `Policy agent: ${s.approved ? "approved" : "not approved"}${s.needs_human ? ", a person must say yes" : ""}`,
          detail: (s.reasons as string[]).join("; "),
          tone: s.approved ? (s.needs_human ? "warn" : "good") : "bad",
        };
      }
      if ("similar_incidents" in s) {
        return {
          text: `History agent: ${s.similar_incidents} similar past incident(s)`,
          detail: `memory of ${s.memory_size}${s.agents_record ? ", agents' verified record attached" : ""}`,
          tone: "info",
        };
      }
      return { text: `${d.agent} answered`, detail: `${d.seconds}s`, tone: "neutral" };
    }
    case "plan":
      return {
        text: `${d.revised ? "Revised plan" : "Plan"}: ${d.kind} · ${pct(d.confidence)} sure · expected loss ${d.expected_loss}`,
        detail: (d.stages as string[][]).map((s, i) => `stage ${i + 1}: ${s.join("; ")}`).join(" | ") || d.root_cause,
        tone: "info",
      };
    case "second_look":
      return { text: `Second opinion requested (${d.domain})`, detail: d.reason, tone: "warn" };
    case "escalation":
      return { text: `Escalated to ${d.agent}`, detail: d.reason, tone: "warn" };
    case "pointer":
      return { text: `Pointer followed to ${d.domain}: asked ${d.agent}`, tone: "info" };
    case "decided":
      return {
        text: `Decision: ${d.kind}${d.needs_human ? " (a person must approve)" : ""}`,
        detail: `${d.agent_calls} agent calls · ${d.cost_units} cost units · ${(d.policy_reasons as string[]).join("; ")}`,
        tone: d.kind === "escalate" ? "warn" : "good",
      };
    case "approval_requested":
      return { text: `Waiting for a person to approve stage ${d.approval.stage}`, tone: "warn" };
    case "approval_decided":
      return {
        text: d.decision === "expired" ? `Approval for stage ${d.stage} expired` : `${d.operator} ${d.decision} stage ${d.stage}`,
        detail: d.comment,
        tone: d.decision === "approved" ? "good" : "bad",
      };
    case "stage_started":
      return {
        text: d.by === "automatic" ? `Running stage ${d.stage} on its own (earned automation)`
          : d.by ? `Running stage ${d.stage}, approved by ${d.by}` : `Running stage ${d.stage}`,
        detail: (d.actions as string[]).join("; "),
        tone: "info",
      };
    case "gateway_refused":
      return {
        text: `Execution gateway said no to stage ${d.stage} (${d.check}); ${d.then}`,
        detail: (d.reasons as string[]).join("; "),
        tone: "warn",
      };
    case "kill_switch": {
      const mode = d.mode as SwitchMode;
      return { text: `${d.operator} ${SWITCH_VERB[mode] ?? `set the kill switch to ${mode}`}`, detail: d.note, tone: SWITCH[mode]?.tone ?? "warn" };
    }
    case "stage_finished":
      return {
        text: `Stage ${d.stage} done: ${d.healthy === true ? "health checks pass" : d.healthy === false ? "still broken" : "not verified (dry run)"}`,
        tone: d.healthy === true ? "good" : d.healthy === false ? "bad" : "neutral",
      };
    case "recovered":
      return {
        text: "Service restarted: run recovered from its last saved step",
        detail: d.waiting_for_approval ? "still waiting for a person" : "continuing where it stopped",
        tone: "warn",
      };
    case "stage_interrupted":
      return { text: `Stage ${d.stage} was cut off by the restart`, detail: "not run again; the health check decides", tone: "warn" };
    case "remembered":
      return { text: "Verified outcome remembered by the history agent", detail: `owner: ${d.owner ?? "unknown"}`, tone: "info" };
    case "finished":
      return { text: `Finished: ${STATUS[d.status as RunStatus]?.label ?? d.status}`, detail: d.error ?? d.outcome, tone: d.status === "resolved" ? "good" : d.status === "failed" ? "bad" : "neutral" };
    default:
      return { text: e.event, tone: "neutral" };
  }
}

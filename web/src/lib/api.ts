// Typed client for the incident service (service/app.py). The types mirror its Pydantic models.

export const API_URL = (process.env.NEXT_PUBLIC_API_URL ?? "http://127.0.0.1:8000").replace(/\/$/, "");
export const API = `${API_URL}/api/v1`;

export type RunStatus =
  | "queued" | "investigating" | "awaiting_approval" | "executing" | "resolved" | "unresolved"
  | "escalated" | "planned" | "failed" | "cancelled";

export const TERMINAL: RunStatus[] = ["resolved", "unresolved", "escalated", "planned", "failed", "cancelled"];

export interface RunSummary {
  id: string;
  incident_id: string;
  title: string;
  priority: string;
  status: RunStatus;
  created_at: string;
  updated_at: string;
  decided_at: string | null;
  finished_at: string | null;
  plan_kind: "remediate" | "approve" | "escalate" | null;
  owner: string | null;
  confidence: number | null;
  expected_loss: number | null;
  agent_calls: number;
  cost_units: number;
  approvals: string[];
  outcome: string;
  error: string | null;
}

export interface PlannedAction {
  intent: string;
  target: string;
  params: Record<string, unknown>;
  risk: "low" | "medium" | "high";
  rationale: string;
  stage: number;
}

export interface Proposal {
  agent_id: string;
  domain: string;
  verdict: "owner" | "not_mine" | "unsure";
  root_cause: string;
  confidence: number;
  findings: { tool: string; fact: string }[];
  actions: PlannedAction[];
  points_to: string | null;
  reasoner: string;
}

export interface Review {
  reviewer: string;
  domain: string;
  claim_agent: string;
  claim_domain: string;
  stance: "supports" | "contradicts" | "cannot_tell";
  reason: string;
}

export interface PlanOption {
  label: string;
  actions: string[];
  p_fixed: number;
  expected_loss: number;
  chosen: boolean;
}

export interface Precedent {
  incident_id: string;
  similarity: number;
  owner: string | null;
  fix: string[];
  verified_by: string;
}

export interface RemediationPlan {
  kind: "remediate" | "approve" | "escalate";
  owner: string;
  team: string[];
  root_cause: string;
  confidence: number;
  evidence: string[];
  actions: PlannedAction[];
  expected_loss: number | null;
  options: PlanOption[];
  precedents: Precedent[];
  policy: { approved: boolean; needs_human: boolean; reasons: string[] } | null;
}

export interface AgentCall {
  agent_id: string;
  domain: string;
  kind: string;
  ok: boolean;
  seconds: number;
  cost_units: number;
  detail: string;
}

export interface Deliberation {
  incident_id: string;
  routing: {
    priority: string;
    owner_probs: Record<string, number>;
    team: string[];
    confident: boolean;
  };
  proposals: Proposal[];
  reviews: Review[];
  calls: AgentCall[];
  transfers: string[];
  escalations: string[];
  notes: string[];
}

export interface ExecutedStage {
  stage: number;
  decision: string;
  healthy: boolean | null;
  actions: PlannedAction[];
  outcomes: { intent: string; status: string; detail: string }[];
}

export interface RunDetail extends RunSummary {
  resolution: { deliberation: Deliberation; plan: RemediationPlan } | null;
  execution: ExecutedStage[];
}

export interface Approval {
  id: string;
  run_id: string;
  incident_id: string;
  stage: number;
  actions: PlannedAction[];
  stage_hash: string;
  root_cause: string;
  status: "pending" | "approved" | "rejected" | "expired" | "cancelled";
  created_at: string;
  expires_at: string;
  decided_at: string | null;
  operator: string | null;
  comment: string;
}

// Event payloads differ per event name (see lib/format.ts describe()), so they are loosely typed here.
// eslint-disable-next-line @typescript-eslint/no-explicit-any
export type EventData = Record<string, any>;

export interface RunEvent {
  id: number;
  at: string;
  run_id: string;
  event: string;
  data: EventData;
}

export interface Stats {
  runs: number;
  by_status: Partial<Record<RunStatus, number>>;
  /** runs not finished yet (queued, investigating, awaiting approval, executing), over all runs */
  active: number;
  pending_approvals: number;
  resolved_share: number | null;
  mean_minutes_to_plan: number | null;
  mean_minutes_to_resolve: number | null;
  agent_calls: number;
  cost_units: number;
}

export interface AgentInfo {
  agent_id: string;
  role: string;
  tier: string;
  domains: string[];
  model: string;
  cost_units: number;
  status: string;
  in_flight: number;
  successes: number;
  failures: number;
  latency_s: number | null;
}

export interface IncidentItem {
  incident_id: string;
  title: string;
  opened_at: string | null;
  priority: string;
  alerts: string[];
}

export interface Ready {
  ready: boolean;
  executor: string;
  gateway: SwitchMode | null; // the kill switch, when every stage goes through the execution gateway
  history: string;
  memory: number | null; // past incidents the history agent can recall (null: agents run as A2A servers)
  durable: boolean;
  agents: number;
  agents_available: number;
  incidents: number;
}

export type SwitchMode = "on" | "pause" | "freeze";

export interface GatewaySwitch {
  mode: SwitchMode;
  by: string | null;
  at: string | null;
  note: string;
}

/** The execution gateway (mcp_servers/gateway.py): what it lets run, and the switch that stops it. */
export interface GatewayStatus {
  backend: string;
  can_change: boolean;
  switch: GatewaySwitch;
  speed_limit: { window_s: number; max_automatic: number; max_per_target: number };
  earned_automation: string[]; // kinds of fix that earned the right to run without a person
  automation_source: string;
  protected: string[]; // what it never touches, whoever asks
  counts: { stages_run: number; stages_refused: number; audit_entries: number };
}

export interface AuditEntry {
  seq: number;
  at: string;
  tool: string; // execute_stage | set_kill_switch
  allowed: boolean;
  check: string; // the check that decided ("all checks passed", "kill switch", "ticket", ...)
  reasons: string[];
  run_id: string | null;
  incident_id?: string;
  stage?: number;
  actions?: string[];
  ticket?: "person" | "policy" | null;
  operator: string | null;
  healthy?: boolean | null;
  mode?: SwitchMode;
}

export interface AuditLog {
  chain_intact: boolean; // every entry still hashes to the next: nothing was changed or removed
  first_broken: number | null;
  entries: AuditEntry[]; // newest first
}

export interface SwitchResult {
  changed: boolean;
  switch: GatewaySwitch;
  reason: string;
}

export interface Page<T> {
  total: number;
  items: T[];
}

export class ApiError extends Error {
  constructor(public status: number, message: string) {
    super(message);
  }
}

async function call<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(`${API}${path}`, {
    ...init,
    headers: { "Content-Type": "application/json", ...(init?.headers ?? {}) },
    cache: "no-store",
  });
  if (!response.ok) {
    let message = response.statusText;
    try {
      const body = await response.json();
      message = typeof body.detail === "string" ? body.detail : JSON.stringify(body.detail);
    } catch {
      /* not JSON */
    }
    throw new ApiError(response.status, message);
  }
  return (await response.json()) as T;
}

export const api = {
  ready: () => call<Ready>("/ready"),
  stats: () => call<Stats>("/stats"),
  agents: () => call<AgentInfo[]>("/agents"),
  incidents: (q = "", limit = 8) => call<Page<IncidentItem>>(`/incidents?q=${encodeURIComponent(q)}&limit=${limit}`),
  runs: (limit = 25) => call<Page<RunSummary>>(`/runs?limit=${limit}`),
  run: (id: string) => call<RunDetail>(`/runs/${id}`),
  startRun: (incident_id: string) => call<RunSummary>("/runs", { method: "POST", body: JSON.stringify({ incident_id }) }),
  cancelRun: (id: string) => call<RunSummary>(`/runs/${id}/cancel`, { method: "POST" }),
  approvals: (status?: string) => call<Approval[]>(`/approvals${status ? `?status=${status}` : ""}`),
  decide: (id: string, body: { decision: "approve" | "reject"; operator: string; stage_hash: string; comment: string }) =>
    call<Approval>(`/approvals/${id}`, { method: "POST", body: JSON.stringify(body) }),
  gateway: () => call<GatewayStatus>("/gateway"),
  gatewayAudit: (limit = 50, runId?: string) =>
    call<AuditLog>(`/gateway/audit?limit=${limit}${runId ? `&run_id=${encodeURIComponent(runId)}` : ""}`),
  // the service turns this into an order signed with the gateway's key; the gateway checks it and writes it down
  setSwitch: (body: { mode: SwitchMode; operator: string; note: string }) =>
    call<SwitchResult>("/gateway/switch", { method: "POST", body: JSON.stringify(body) }),
};

// Every event name the service streams (EventSource needs one listener per named event).
export const EVENT_NAMES = [
  "run_created", "status", "history", "call_started", "call_finished", "routed", "plan", "second_look",
  "escalation", "pointer", "decided", "approval_requested", "approval_decided", "stage_started",
  "stage_finished", "stage_interrupted", "remembered", "recovered", "finished", "gateway_refused", "kill_switch",
] as const;

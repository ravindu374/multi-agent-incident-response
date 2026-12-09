"use client";

import clsx from "clsx";
import { CheckCircle2, Pause, Play, Snowflake, XCircle } from "lucide-react";
import Link from "next/link";
import { useCallback, useEffect, useState } from "react";

import { useFeed } from "@/components/Feed";
import { Card, Empty, StatTile } from "@/components/ui";
import { api, ApiError, type AuditEntry, type AuditLog, type GatewayStatus, type SwitchMode } from "@/lib/api";
import { ago, clock, SWITCH } from "@/lib/format";
import { savedOperator, saveOperator } from "@/lib/operator";

// events after which the gateway's numbers or log have changed
const CHANGES = new Set(["stage_finished", "gateway_refused", "kill_switch", "approval_decided"]);

const BUTTONS: { mode: SwitchMode; label: string; icon: typeof Play }[] = [
  { mode: "on", label: "On", icon: Play },
  { mode: "pause", label: "Pause automatic fixes", icon: Pause },
  { mode: "freeze", label: "Freeze everything", icon: Snowflake },
];

function SwitchCard({ status, onChanged }: { status: GatewayStatus; onChanged: () => void }) {
  const current = status.switch;
  const [operator, setOperator] = useState("");
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  const [confirmFreeze, setConfirmFreeze] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => setOperator(savedOperator()), []);
  useEffect(() => {
    if (!confirmFreeze) return;
    const timer = setTimeout(() => setConfirmFreeze(false), 5000);
    return () => clearTimeout(timer);
  }, [confirmFreeze]);

  async function flip(mode: SwitchMode) {
    if (!operator.trim()) {
      setError("Enter your name: every switch is recorded with who flipped it.");
      return;
    }
    if (mode === "freeze" && !confirmFreeze) {
      setConfirmFreeze(true); // freezing stops even approved fixes: ask for a second click
      return;
    }
    setBusy(true);
    setError(null);
    setConfirmFreeze(false);
    try {
      saveOperator(operator.trim());
      await api.setSwitch({ mode, operator: operator.trim(), note: note.trim() });
      setNote("");
      onChanged();
    } catch (e) {
      const code = e instanceof ApiError ? e.status : 0;
      setError(code === 409 ? `The gateway did not take the order: ${(e as Error).message}`
        : code === 503 ? `The gateway did not answer: ${(e as Error).message}`
        : `Could not reach the service: ${(e as Error).message}`);
    } finally {
      setBusy(false);
    }
  }

  const meta = SWITCH[current.mode];
  return (
    <Card title="Kill switch">
      <div className="space-y-4">
        <div className="flex flex-wrap items-center gap-3">
          <span className={clsx("rounded-full px-3 py-1 text-sm font-semibold", meta.className)}>{meta.label}</span>
          <span className="text-sm text-muted">{meta.help}</span>
        </div>
        <p className="text-xs text-faint">
          {current.by ? `Set by ${current.by} ${ago(current.at)}` : "Never switched"}
          {current.note && current.note !== "never switched" ? ` · “${current.note}”` : ""}
        </p>
        <div className="grid gap-2 sm:grid-cols-2">
          <label className="text-xs text-muted">
            Your name
            <input value={operator} onChange={(e) => setOperator(e.target.value)} maxLength={80}
              className="mt-1 w-full rounded-lg border border-line bg-panel-2 px-3 py-1.5 text-sm text-fg" />
          </label>
          <label className="text-xs text-muted">
            Why (optional, kept in the audit log)
            <input value={note} onChange={(e) => setNote(e.target.value)} maxLength={300}
              className="mt-1 w-full rounded-lg border border-line bg-panel-2 px-3 py-1.5 text-sm text-fg" />
          </label>
        </div>
        <div className="flex flex-wrap gap-2">
          {BUTTONS.map(({ mode, label, icon: Icon }) => {
            const active = current.mode === mode;
            return (
              <button key={mode} type="button" disabled={busy || active} onClick={() => flip(mode)}
                className={clsx("inline-flex items-center gap-2 rounded-lg border px-3 py-1.5 text-sm font-medium disabled:cursor-default",
                  active ? clsx("border-transparent", SWITCH[mode].className)
                    : mode === "freeze" && confirmFreeze ? "border-rose-500 bg-rose-600 text-white"
                    : "border-line text-fg hover:bg-panel-2 disabled:opacity-50")}
              >
                <Icon className="h-4 w-4" aria-hidden />
                {mode === "freeze" && confirmFreeze ? "Click again to freeze" : label}
              </button>
            );
          })}
        </div>
        {error && <p className="text-sm text-rose-600 dark:text-rose-400">{error}</p>}
        <p className="text-xs text-faint">
          The service sends your choice to the gateway as an order signed with its key; the gateway checks the
          signature, uses each order once, and writes it in the audit log below.
        </p>
      </div>
    </Card>
  );
}

function what(e: AuditEntry) {
  if (e.tool === "set_kill_switch") {
    return <span>Kill switch{e.mode ? ` → ${SWITCH[e.mode]?.label ?? e.mode}` : ""}</span>;
  }
  const run = e.run_id && e.run_id.startsWith("run_")
    ? <Link href={`/runs/${e.run_id}`} className="font-mono text-xs text-accent hover:underline">{e.incident_id}</Link>
    : <span className="font-mono text-xs text-faint">{e.incident_id ?? e.run_id}</span>;
  return <span>Stage {e.stage} of {run}</span>;
}

function who(e: AuditEntry): string {
  if (e.tool === "set_kill_switch") return e.operator ?? "–";
  if (e.ticket === "policy") return "automatic";
  return e.operator ?? "–";
}

function AuditTable({ log }: { log: AuditLog }) {
  return (
    <div className="space-y-3">
      <div className={clsx("flex items-center gap-2 rounded-lg px-3 py-2 text-sm",
        log.chain_intact ? "bg-emerald-500/10 text-emerald-700 dark:text-emerald-300" : "bg-rose-500/10 text-rose-700 dark:text-rose-300")}>
        {log.chain_intact ? <CheckCircle2 className="h-4 w-4" aria-hidden /> : <XCircle className="h-4 w-4" aria-hidden />}
        {log.chain_intact
          ? "Hash chain intact: no entry has been changed or removed since it was written."
          : `Hash chain broken at entry ${log.first_broken}: the log was edited behind the gateway's back.`}
      </div>
      {log.entries.length === 0 ? <Empty>Nothing written yet.</Empty> : (
        <div className="overflow-x-auto">
          <table className="w-full text-left text-sm">
            <thead className="text-xs uppercase tracking-wide text-muted">
              <tr>
                <th className="py-2 pr-3 font-medium">#</th>
                <th className="py-2 pr-3 font-medium">When</th>
                <th className="py-2 pr-3 font-medium">What</th>
                <th className="py-2 pr-3 font-medium">Decision</th>
                <th className="py-2 pr-3 font-medium">By</th>
                <th className="py-2 font-medium">Why</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-line">
              {log.entries.map((e) => {
                const why = e.reasons.join("; ") || e.check;
                return (
                  <tr key={e.seq} className="align-top">
                    <td className="py-2 pr-3 tabular-nums text-faint">{e.seq}</td>
                    <td className="py-2 pr-3 tabular-nums text-muted">{clock(e.at)}</td>
                    <td className="py-2 pr-3 text-fg">{what(e)}</td>
                    <td className="py-2 pr-3">
                      <span className={clsx("font-medium", e.allowed ? "text-emerald-600 dark:text-emerald-400" : "text-rose-600 dark:text-rose-400")}>
                        {e.allowed ? (e.tool === "set_kill_switch" ? "done" : "ran") : "refused"}
                      </span>
                      {!e.allowed && <span className="text-xs text-faint"> · {e.check}</span>}
                      {e.allowed && e.healthy != null && (
                        <span className="text-xs text-faint"> · {e.healthy ? "healthy after" : "still broken"}</span>
                      )}
                    </td>
                    <td className="py-2 pr-3 text-muted">{who(e)}</td>
                    <td className="max-w-[24rem] truncate py-2 text-xs text-muted" title={why}>{why}</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}

export default function GatewayPage() {
  const { events } = useFeed();
  const [status, setStatus] = useState<GatewayStatus | null>(null);
  const [log, setLog] = useState<AuditLog | null>(null);
  const [missing, setMissing] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(() => {
    Promise.all([api.gateway(), api.gatewayAudit(50)])
      .then(([s, l]) => { setStatus(s); setLog(l); setMissing(false); setError(null); })
      .catch((e) => {
        if (e instanceof ApiError && e.status === 404) setMissing(true);
        else setError((e as Error).message);
      });
  }, []);

  // refetch only when something the gateway did shows up in the live feed, not on every agent step
  const last = [...events].reverse().find((e) => CHANGES.has(e.event));
  const changed = last ? `${last.run_id}-${last.id}` : "";
  useEffect(load, [load, changed]);

  const minutesWindow = status ? Math.round(status.speed_limit.window_s / 60) : 0;
  return (
    <div className="mx-auto max-w-5xl space-y-6">
      <div>
        <h1 className="text-xl font-semibold text-fg">Execution gateway</h1>
        <p className="text-sm text-muted">
          The one place a fix can run. The agents only look; every stage comes here with a signed ticket (a
          person&apos;s approval, or the policy&apos;s for a kind of fix that earned it) and is checked, run and
          written down. The kill switch stops it.
        </p>
      </div>
      {error && <p className="text-sm text-rose-600 dark:text-rose-400">{error}</p>}
      {missing ? (
        <Card><Empty>This service runs without the execution gateway: start it with --executor gateway (the Docker setup does).</Empty></Card>
      ) : !status || !log ? (
        <Card><Empty>Loading…</Empty></Card>
      ) : (
        <>
          <SwitchCard status={status} onChanged={load} />
          <div className="grid gap-3 sm:grid-cols-3">
            <StatTile label="Stages run" value={status.counts.stages_run} hint={status.can_change ? "allowed and carried out" : "dry run: nothing changed"} />
            <StatTile label="Stages refused" value={status.counts.stages_refused} hint="stopped by a check" />
            <StatTile label="Audit entries" value={status.counts.audit_entries} hint="append-only, hash-chained" />
          </div>
          <div className="grid gap-6 md:grid-cols-2">
            <Card title="May run on its own">
              {status.earned_automation.length === 0 ? <Empty>Nothing yet: every fix waits for a person.</Empty> : (
                <div className="flex flex-wrap gap-1.5">
                  {status.earned_automation.map((intent) => (
                    <span key={intent} className="rounded bg-panel-2 px-2 py-0.5 font-mono text-xs text-fg">{intent}</span>
                  ))}
                </div>
              )}
              <p className="mt-3 text-xs text-faint">
                Kinds of fix used 20+ times with 95%+ verified to work, reversible and not high risk. From{" "}
                {status.automation_source}; reviewed in git, not changeable from here.
              </p>
            </Card>
            <Card title="Never touched">
              <ul className="space-y-1 text-sm">
                {status.protected.map((rule) => <li key={rule} className="text-fg">{rule}</li>)}
              </ul>
              <p className="mt-3 text-xs text-faint">Refused even with a person&apos;s approval (config/protected.json).</p>
            </Card>
          </div>
          <Card title="Speed limit">
            <p className="text-sm text-fg">
              At most {status.speed_limit.max_automatic} automatic actions per {minutesWindow} minutes, and{" "}
              {status.speed_limit.max_per_target} on any one component. Past that, a person is asked.
            </p>
          </Card>
          <Card title="Audit log (newest first)">
            <AuditTable log={log} />
          </Card>
        </>
      )}
    </div>
  );
}

"use client";

import { CheckCircle2, Pause, Play, Snowflake, XCircle } from "lucide-react";
import Link from "next/link";
import { useCallback, useEffect, useState } from "react";

import { useFeed } from "@/components/Feed";
import { Card, Chip, Empty, Meta, MetricStrip, PageHeader, Problem, Td, Th } from "@/components/ui";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { api, ApiError, type AuditEntry, type AuditLog, type GatewayStatus, type SwitchMode } from "@/lib/api";
import { ago, clock, SWITCH, TONE_TEXT } from "@/lib/format";
import { savedOperator, saveOperator } from "@/lib/operator";
import { cn } from "@/lib/utils";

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
      <div className="grid gap-8 lg:grid-cols-[1fr_26rem]">
        <div className="min-w-0">
          <div className={cn("font-display text-display font-extralight tracking-tight sm:text-hero", TONE_TEXT[meta.tone])}>
            {meta.label}
          </div>
          <p className="mt-4 max-w-prose text-fg">{meta.help}</p>
          <Meta className="mt-2 block">
            {current.by ? `Set by ${current.by} ${ago(current.at)}` : "Never switched"}
            {current.note && current.note !== "never switched" ? ` · “${current.note}”` : ""}
          </Meta>
        </div>
        <div className="space-y-4">
          <div className="space-y-2">
            <Label htmlFor="switch-operator">Your name</Label>
            <Input id="switch-operator" value={operator} onChange={(e) => setOperator(e.target.value)} maxLength={80} />
          </div>
          <div className="space-y-2">
            <Label htmlFor="switch-note">Why (optional, kept in the audit log)</Label>
            <Input id="switch-note" value={note} onChange={(e) => setNote(e.target.value)} maxLength={300} />
          </div>
          <div className="flex flex-wrap gap-2">
            {BUTTONS.map(({ mode, label, icon: Icon }) => {
              const active = current.mode === mode;
              const confirming = mode === "freeze" && confirmFreeze;
              return (
                <Button
                  key={mode} variant="outline" disabled={busy || active} onClick={() => flip(mode)}
                  aria-pressed={active}
                  className={cn(active && cn("border-transparent disabled:opacity-100", SWITCH[mode].className),
                    confirming && "border-transparent bg-bad text-panel hover:bg-bad/85")}
                >
                  <Icon aria-hidden />
                  {confirming ? "Click again to freeze" : label}
                </Button>
              );
            })}
          </div>
          {error && <Problem>{error}</Problem>}
          <p className="text-meta text-faint">
            The service sends your choice to the gateway as an order signed with its key; the gateway checks the
            signature, uses each order once, and writes it in the audit log below.
          </p>
        </div>
      </div>
    </Card>
  );
}

function what(e: AuditEntry) {
  if (e.tool === "set_kill_switch") {
    return <span>Kill switch{e.mode ? ` → ${SWITCH[e.mode]?.label ?? e.mode}` : ""}</span>;
  }
  const run = e.run_id && e.run_id.startsWith("run_")
    ? <Link href={`/runs/${e.run_id}`} className="font-mono text-meta text-accent underline-offset-4 hover:underline">{e.incident_id}</Link>
    : <span className="font-mono text-meta text-faint">{e.incident_id ?? e.run_id}</span>;
  return <span>Stage {e.stage} of {run}</span>;
}

function who(e: AuditEntry): string {
  if (e.tool === "set_kill_switch") return e.operator ?? "–";
  if (e.ticket === "policy") return "automatic";
  return e.operator ?? "–";
}

function AuditTable({ log }: { log: AuditLog }) {
  return (
    <>
      <div className={cn("flex items-center gap-2 border-b border-line px-4 py-2",
        log.chain_intact ? "bg-ok/15 text-ok" : "bg-bad/15 text-bad")}>
        {log.chain_intact ? <CheckCircle2 className="size-4 shrink-0" aria-hidden /> : <XCircle className="size-4 shrink-0" aria-hidden />}
        {log.chain_intact
          ? "Hash chain intact: no entry has been changed or removed since it was written."
          : `Hash chain broken at entry ${log.first_broken}: the log was edited behind the gateway's back.`}
      </div>
      {log.entries.length === 0 ? <div className="px-4"><Empty>Nothing written yet.</Empty></div> : (
        <div className="overflow-x-auto">
          <table className="w-full">
            <thead className="border-b border-line">
              <tr><Th>#</Th><Th>When</Th><Th>What</Th><Th>Decision</Th><Th>By</Th><Th>Why</Th></tr>
            </thead>
            <tbody className="divide-y divide-line">
              {log.entries.map((e) => {
                const why = e.reasons.join("; ") || e.check;
                return (
                  <tr key={e.seq}>
                    <Td className="tabular-nums text-faint">{e.seq}</Td>
                    <Td className="whitespace-nowrap tabular-nums text-muted">{clock(e.at)}</Td>
                    <Td className="text-fg">{what(e)}</Td>
                    <Td className="whitespace-nowrap">
                      <span className={cn("font-extrabold", e.allowed ? "text-ok" : "text-bad")}>
                        {e.allowed ? (e.tool === "set_kill_switch" ? "done" : "ran") : "refused"}
                      </span>
                      {!e.allowed && <Meta> · {e.check}</Meta>}
                      {e.allowed && e.healthy != null && <Meta> · {e.healthy ? "healthy after" : "still broken"}</Meta>}
                    </Td>
                    <Td className="text-muted">{who(e)}</Td>
                    <Td className="max-w-96 truncate text-meta leading-6 text-muted" title={why}>{why}</Td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
    </>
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
    <div className="mx-auto max-w-6xl space-y-8">
      <PageHeader
        title={<>Execution <strong className="font-extrabold">gateway</strong></>}
        description={
          <>
            The one place a fix can run. The agents only look; every stage comes here with a signed ticket (a
            person&apos;s approval, or the policy&apos;s for a kind of fix that earned it) and is checked, run and
            written down. The kill switch stops it.
          </>
        }
      />
      {error && <Problem>{error}</Problem>}
      {missing ? (
        <Card><Empty>This service runs without the execution gateway: start it with --executor gateway (the Docker setup does).</Empty></Card>
      ) : !status || !log ? (
        <Card><Empty>Loading…</Empty></Card>
      ) : (
        <>
          <SwitchCard status={status} onChanged={load} />
          <MetricStrip items={[
            { label: "Stages run", value: status.counts.stages_run, hint: status.can_change ? "allowed and carried out" : "dry run: nothing changed" },
            { label: "Stages refused", value: status.counts.stages_refused, hint: "stopped by a check" },
            { label: "Audit entries", value: status.counts.audit_entries, hint: "append-only, hash-chained" },
          ]} />
          <div className="grid items-start gap-6 lg:grid-cols-[1fr_24rem]">
            <Card title="May run on its own">
              {status.earned_automation.length === 0 ? <Empty>Nothing yet: every fix waits for a person.</Empty> : (
                <div className="flex flex-wrap gap-2">
                  {status.earned_automation.map((intent) => <Chip key={intent}>{intent}</Chip>)}
                </div>
              )}
              <p className="mt-4 max-w-prose text-meta text-faint">
                Kinds of fix used 20+ times with 95%+ verified to work, reversible and not high risk. From{" "}
                {status.automation_source}; reviewed in git, not changeable from here.
              </p>
              <p className="mt-4 max-w-prose border-t border-line pt-4 text-fg">
                <strong className="font-extrabold">Speed limit:</strong> at most {status.speed_limit.max_automatic} automatic
                actions per {minutesWindow} minutes, and {status.speed_limit.max_per_target} on any one component. Past
                that, a person is asked.
              </p>
            </Card>
            <Card title="Never touched">
              <ul className="-my-2 divide-y divide-line text-fg">
                {status.protected.map((rule) => <li key={rule} className="py-2">{rule}</li>)}
              </ul>
              <p className="mt-4 text-meta text-faint">Refused even with a person&apos;s approval (config/protected.json).</p>
            </Card>
          </div>
          <Card title="Audit log (newest first)" flush>
            <AuditTable log={log} />
          </Card>
        </>
      )}
    </div>
  );
}

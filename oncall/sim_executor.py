"""A pretend executor for demos and tests of the service (lab code: it reads ground truth).

It "runs" each approved stage (nothing is changed anywhere) and then answers the health check from the
answer key: healthy once a correct fix for the incident has been run (agent_eval.correct_fix). So the whole
loop can be shown and tested on synthetic incidents: investigate -> plan -> approve -> run -> verified ->
remembered. On the real sandbox, the executor is the MCP gateway and the health check is the oracle.
SimulatedChanges is the same pretend execution as a backend of the MCP execution gateway (Block 9b).
"""
from __future__ import annotations

import asyncio
from pathlib import Path

from agents.tools import RecordedEvidence
from controller.checks import evidence_text
from controller.plan import ActionOutcome, PlannedAction

from .agent_eval import correct_fix
from .evaluate import load_dataset


class SimulatedExecutor:
    name = "simulated (lab: health judged from the answer key)"
    can_change = True

    def __init__(self, data_dir: Path, delay_s: float = 0.4):
        self.truth = {r.incident_id: t for r, t in load_dataset(data_dir)}
        self.evidence = RecordedEvidence.from_incidents_file(Path(data_dir) / "incidents.jsonl")
        self.delay_s = delay_s
        self.ran: dict[str, list[PlannedAction]] = {}

    async def run_stage(self, run, report, stage, actions, grant=None):
        await asyncio.sleep(self.delay_s)  # a real executor takes time; so does this one, to look like it
        self.ran.setdefault(run.id, []).extend(actions)
        return [ActionOutcome(intent=a.intent, status="done", detail="simulated: nothing was changed") for a in actions]

    async def healthy(self, run, report):
        truth = self.truth.get(report.incident_id)
        if truth is None:
            return None  # not one of ours: cannot judge
        seen = evidence_text(self.evidence.bundles.get(report.incident_id), report)
        return any(correct_fix(a, truth, seen) for a in self.ran.get(run.id, []))


class SimulatedChanges:
    """The same pretend execution behind the execution gateway (mcp_servers/backends.ChangeBackend): the gateway
    remembers what ran (its ledger) and passes it in, so health holds across a restart of the gateway."""

    name = "simulated (lab: health judged from the answer key)"
    can_change = True

    def __init__(self, data_dir: Path, delay_s: float = 0.0):
        pairs = load_dataset(data_dir)
        self.truth, self.reports = {r.incident_id: t for r, t in pairs}, {r.incident_id: r for r, _ in pairs}
        self.evidence = RecordedEvidence.from_incidents_file(Path(data_dir) / "incidents.jsonl")
        self.delay_s = delay_s

    async def run(self, incident_id, actions):
        await asyncio.sleep(self.delay_s)
        return [ActionOutcome(intent=a.intent, status="done", detail="simulated: nothing was changed") for a in actions]

    async def healthy(self, incident_id, ran):
        truth = self.truth.get(incident_id)
        if truth is None:
            return None
        seen = evidence_text(self.evidence.bundles.get(incident_id), self.reports[incident_id])
        return any(correct_fix(a, truth, seen) for a in ran)

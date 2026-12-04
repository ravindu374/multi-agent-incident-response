"""A pretend executor for demos and tests of the service (lab code: it reads ground truth).

It "runs" each approved stage (nothing is changed anywhere) and then answers the health check from the
answer key: healthy once a correct fix for the incident has been run (agent_eval.correct_fix). So the whole
loop can be shown and tested on synthetic incidents: investigate -> plan -> approve -> run -> verified ->
remembered. On the real sandbox, the executor is the MCP gateway and the health check is the oracle.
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

    async def run_stage(self, run, report, stage, actions):
        await asyncio.sleep(self.delay_s)  # a real executor takes time; so does this one, to look like it
        self.ran.setdefault(run.id, []).extend(actions)
        return [ActionOutcome(intent=a.intent, status="done", detail="simulated: nothing was changed") for a in actions]

    async def healthy(self, run, report):
        truth = self.truth.get(report.incident_id)
        if truth is None:
            return None  # not one of ours: cannot judge
        seen = evidence_text(self.evidence.bundles.get(report.incident_id), report)
        return any(correct_fix(a, truth, seen) for a in self.ran.get(run.id, []))

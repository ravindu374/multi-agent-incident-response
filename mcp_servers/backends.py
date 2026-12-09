"""Where the evidence servers' answers come from: same tools, same answers' shapes, different source.

  RecordedBackend  the evidence recorded with each incident (synthetic data, or replayed sandbox captures)
  (later) a live backend that queries the running sandbox when the tool is called

and, for the execution gateway, what carries out a change (ChangeBackend):
  DryRunChanges    changes nothing (the checks, the ledger and the audit log still run)
  SimulatedChanges the lab's pretend executor: health judged from the answer key (oncall/sim_executor.py)
  (later) a live backend that runs the sandbox's actions (oncall/intents.py)

A backend answers one tool for one incident, or raises EvidenceUnavailable when there is nothing to show
(the server turns that into an MCP tool error, and the agent's client back into EvidenceUnavailable).
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Protocol

from agents.tools import EvidenceUnavailable, RecordedEvidence
from controller.cards import SHARED_TOOLS
from controller.contracts import IncidentReport, load_incidents
from controller.plan import ActionOutcome, PlannedAction


class Backend(Protocol):
    name: str

    def read(self, incident_id: str, tool: str) -> Any: ...


class RecordedBackend:
    name = "recorded"

    def __init__(self, evidence: RecordedEvidence, incidents: dict[str, IncidentReport]):
        self.evidence, self.incidents = evidence, incidents

    @classmethod
    def from_incidents_file(cls, path: Path) -> RecordedBackend:
        return cls(RecordedEvidence.from_incidents_file(path), {r.incident_id: r for r in load_incidents(path)})

    def read(self, incident_id: str, tool: str) -> Any:
        if tool not in SHARED_TOOLS:
            return self.evidence.call(incident_id, tool)  # the same look-up the agents did before MCP
        report = self.incidents.get(incident_id)
        if report is None:
            raise EvidenceUnavailable(f"no incident {incident_id}")
        value = report.logs if tool == "incident_logs" else report.recent_job_runs
        if not value:
            raise EvidenceUnavailable(f"{tool} returned nothing")
        return value


# -- what carries out a change, behind the execution gateway (mcp_servers/gateway.py) ----------------------

class ChangeBackend(Protocol):
    """Runs a stage the gateway let through, and says whether the platform is healthy afterwards.
    can_change False: nothing is changed, so nothing can be verified (healthy is None)."""

    name: str
    can_change: bool

    async def run(self, incident_id: str, actions: list[PlannedAction]) -> list[ActionOutcome]: ...

    async def healthy(self, incident_id: str, ran: list[PlannedAction]) -> bool | None: ...


class DryRunChanges:
    """Changes nothing: the gateway still checks and records everything, every action is reported skipped."""

    name = "dry run (nothing is changed)"
    can_change = False

    async def run(self, incident_id: str, actions: list[PlannedAction]) -> list[ActionOutcome]:
        return [ActionOutcome(intent=a.intent, status="skipped", detail="dry run: not executed") for a in actions]

    async def healthy(self, incident_id: str, ran: list[PlannedAction]) -> bool | None:
        return None

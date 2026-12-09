"""Block 7a - Incident runs: the controller in the background, its steps as a live event stream, and a
person's approval for plans that need one.

A Run is one incident going through the whole system:
    queued -> investigating   the controller: history, routing, agents (A2A), cross-check, plan, policy
       remediate  -> executing (stage by stage, health checked after each)  -> resolved | unresolved
       approve    -> awaiting_approval (one stage at a time: a person says yes or no) -> executing -> ...
       escalate   -> escalated (a person takes over from zero)
       a dry-run executor changes nothing -> planned (the plan is the result)
    any step -> failed (an error) | cancelled
Every step is a RunEvent numbered 1, 2, 3 ... per run and kept, so a browser that reconnects asks for
"everything after event 41" (SSE Last-Event-ID) and misses nothing.

An approval is bound to its stage's exact actions (stage_hash): a decision sent for other actions (the
plan changed, or the page was stale) is refused. A request nobody answers within `approval_timeout_s`
expires, and that stage does not run.

Every stage carries a Grant: who allowed it (a person's approval, or the policy agent for an automatic
stage). An executor behind the MCP execution gateway (service/gateway_executor.py) turns it into a signed
ticket, and the gateway may still refuse (StageRefused). Before an automatic stage, an executor that can
preview asks the gateway first: if only a person's yes is missing (automatic fixes paused, the speed limit,
a kind of fix without earned automation), the stage is offered to a person instead of failing.

Only verified outcomes are learned from: the executor's report (each action's status, health checked by
the executor) becomes Feedback (controller/memory.py) and goes to the history agent. A dry run verifies
nothing, so it teaches nothing.

State lives in this process (Block 7a). Making runs survive a restart is Block 8's job (LangGraph
checkpoints in PostgreSQL).
"""
from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import datetime, timedelta, timezone
from typing import Any, Literal, Protocol

from pydantic import BaseModel, Field
from pydantic_core import to_jsonable_python

from controller.contracts import IncidentReport
from controller.events import listening
from controller.memory import Feedback
from controller.pipeline import Controller, Resolution
from controller.plan import ActionOutcome, ExecutionReport, PlannedAction, RemediationPlan, stage_hash
from controller.router import priority_of

RunStatus = Literal["queued", "investigating", "awaiting_approval", "executing", "resolved", "unresolved",
                    "escalated", "planned", "failed", "cancelled"]
TERMINAL = frozenset({"resolved", "unresolved", "escalated", "planned", "failed", "cancelled"})


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(t: datetime | None) -> str | None:
    return None if t is None else t.isoformat(timespec="milliseconds")


# -- what the API shows -------------------------------------------------------------------------------

class RunEvent(BaseModel):
    id: int
    at: str
    run_id: str
    event: str
    data: dict[str, Any] = Field(default_factory=dict)


class Approval(BaseModel):
    id: str
    run_id: str
    incident_id: str
    stage: int
    actions: list[PlannedAction]
    stage_hash: str
    root_cause: str
    status: Literal["pending", "approved", "rejected", "expired", "cancelled"] = "pending"
    created_at: str
    expires_at: str
    decided_at: str | None = None
    operator: str | None = None
    comment: str = ""


class RunSummary(BaseModel):
    id: str
    incident_id: str
    title: str
    priority: str
    status: RunStatus = "queued"
    created_at: str
    updated_at: str
    decided_at: str | None = None
    finished_at: str | None = None
    plan_kind: str | None = None
    owner: str | None = None
    confidence: float | None = None
    expected_loss: float | None = None
    agent_calls: int = 0
    cost_units: float = 0.0
    approvals: list[str] = Field(default_factory=list)
    outcome: str = ""
    error: str | None = None


class RunDetail(RunSummary):
    resolution: dict[str, Any] | None = None  # the controller's full record (agents' answers, reviews, plan)
    execution: list[dict[str, Any]] = Field(default_factory=list)  # what was done, stage by stage


# -- the live feed ------------------------------------------------------------------------------------

class EventLog:
    """Numbered events with replay. follow(after) yields every event after `after`, then new ones as they
    come, None as a heartbeat while it is quiet, and stops once the log is closed and drained."""

    def __init__(self, keep: int | None = None):
        self.items: list[RunEvent] = []
        self.closed = False
        self.keep = keep
        self._next = 1
        self._changed = asyncio.Event()

    def publish(self, run_id: str, event: str, data: dict[str, Any]) -> RunEvent:
        item = RunEvent(id=self._next, at=_iso(_now()), run_id=run_id, event=event, data=to_jsonable_python(data))
        self._next += 1
        self.items.append(item)
        if self.keep and len(self.items) > self.keep:
            del self.items[: len(self.items) - self.keep]
        self._wake()
        return item

    def close(self) -> None:
        self.closed = True
        self._wake()

    def _wake(self) -> None:
        old, self._changed = self._changed, asyncio.Event()
        old.set()

    async def follow(self, after: int = 0, heartbeat_s: float = 15.0) -> AsyncIterator[RunEvent | None]:
        while True:
            changed = self._changed  # taken before reading, so nothing published meanwhile is missed
            for item in [e for e in self.items if e.id > after]:
                after = item.id
                yield item
            if self.closed:
                return
            try:
                await asyncio.wait_for(changed.wait(), heartbeat_s)
            except asyncio.TimeoutError:
                yield None


# -- who carries the plan out -------------------------------------------------------------------------

class Grant(BaseModel):
    """Who allowed a stage to run. Behind the execution gateway it becomes a signed ticket."""

    kind: Literal["person", "policy"]  # a person's approval, or the policy agent (an automatic stage)
    operator: str | None = None
    approval_id: str | None = None
    confidence: float | None = None  # policy: how sure the plan is
    priority: str | None = None  # policy: the incident's priority


class StageRefused(Exception):
    """The execution gateway refused a stage: nothing of it ran."""

    def __init__(self, check: str, reasons: list[str], a_person_may_allow: bool = False):
        super().__init__(f"{check}: {'; '.join(reasons)}")
        self.check, self.reasons, self.a_person_may_allow = check, list(reasons), a_person_may_allow


class Executor(Protocol):
    name: str
    can_change: bool  # False: a dry run, which changes nothing and so verifies nothing

    async def run_stage(self, run: RunSummary, report: IncidentReport, stage: int, actions: list[PlannedAction],
                        grant: Grant | None = None) -> list[ActionOutcome]: ...  # may raise StageRefused

    async def healthy(self, run: RunSummary, report: IncidentReport) -> bool | None: ...

    # optional: async def preview(run, report, stage, actions, grant) -> StageRefused | None
    # (the gateway's checks without running anything)


class DryRunExecutor:
    """Changes nothing: every action is reported as skipped, and health cannot be verified."""

    name = "dry run (nothing is changed)"
    can_change = False

    async def run_stage(self, run, report, stage, actions, grant=None):
        return [ActionOutcome(intent=a.intent, status="skipped", detail="dry run: not executed") for a in actions]

    async def healthy(self, run, report):
        return None


# -- the runs -------------------------------------------------------------------------------------------

class UnknownRun(KeyError):
    pass


class BadDecision(ValueError):
    """status: 404 unknown, 409 not pending / wrong actions, 410 expired."""

    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


class RunManager:
    def __init__(self, controller: Controller, executor: Executor | None = None, approval_timeout_s: float = 1800.0,
                 prepare: Callable[[], Awaitable[Any]] | None = None, feed_keep: int = 5000):
        """prepare: awaited before each run (e.g. an A2A heartbeat probe of the agents)."""
        self.controller, self.executor = controller, executor or DryRunExecutor()
        self.approval_timeout_s, self.prepare = approval_timeout_s, prepare
        self.runs: dict[str, RunSummary] = {}
        self.logs: dict[str, EventLog] = {}
        self.feed = EventLog(keep=feed_keep)  # every run's events, for the dashboard's overview
        self.approvals: dict[str, Approval] = {}
        self._reports: dict[str, IncidentReport] = {}
        self._resolutions: dict[str, Resolution] = {}
        self._execution: dict[str, list[dict[str, Any]]] = {}
        self._decisions: dict[str, asyncio.Future] = {}
        self._tasks: dict[str, asyncio.Task] = {}

    # -- starting and watching
    def start(self, report: IncidentReport) -> RunSummary:
        now = _iso(_now())
        run = RunSummary(id=f"run_{uuid.uuid4().hex[:12]}", incident_id=report.incident_id, title=report.title,
                         priority=priority_of(report), created_at=now, updated_at=now)
        self.runs[run.id], self._reports[run.id], self.logs[run.id] = run, report, EventLog()
        self._execution[run.id] = []
        self._publish(run, "run_created", incident_id=run.incident_id, title=run.title, priority=run.priority)
        self._changed(run)
        self._tasks[run.id] = asyncio.create_task(self._drive(run), name=run.id)
        return run

    def get(self, run_id: str) -> RunSummary:
        if run_id not in self.runs:
            raise UnknownRun(run_id)
        return self.runs[run_id]

    def detail(self, run_id: str) -> RunDetail:
        run = self.get(run_id)
        resolution = self._resolutions.get(run_id)
        record = None if resolution is None else resolution.model_dump(
            mode="json", exclude={"deliberation": {"routing": {"trust"}, "history": {"trust"}}})
        return RunDetail(**run.model_dump(), resolution=record, execution=self._execution[run_id])

    async def wait(self, run_id: str) -> RunSummary:
        """Until the run is over (for tests and scripts)."""
        task = self._tasks.get(run_id)
        if task is not None:
            await asyncio.gather(task, return_exceptions=True)
        return self.get(run_id)

    def cancel(self, run_id: str) -> RunSummary:
        run = self.get(run_id)
        task = self._tasks.get(run_id)
        if run.status not in TERMINAL and task is not None:
            task.cancel()
        return run

    # -- approvals
    def decide(self, approval_id: str, approve: bool, operator: str, stage_hash_: str, comment: str = "") -> Approval:
        approval = self.approvals.get(approval_id)
        if approval is None:
            raise BadDecision(404, f"no approval {approval_id}")
        if approval.status == "pending" and _now() > datetime.fromisoformat(approval.expires_at):
            self._expire(approval)
        if approval.status == "expired":
            raise BadDecision(410, "this approval request expired: the stage did not run")
        if approval.status != "pending":
            raise BadDecision(409, f"already {approval.status}")
        if stage_hash_ != approval.stage_hash:
            raise BadDecision(409, "these are not the actions awaiting approval (the plan changed or the page is stale)")
        approval.status = "approved" if approve else "rejected"
        approval.decided_at, approval.operator, approval.comment = _iso(_now()), operator, comment
        self._approval_changed(approval)
        future = self._decisions.pop(approval_id, None)
        if future is not None and not future.done():
            future.set_result(approval.status)
        run = self.runs[approval.run_id]
        self._publish(run, "approval_decided", approval_id=approval_id, stage=approval.stage,
                      decision=approval.status, operator=operator, comment=comment)
        return approval

    def _expire(self, approval: Approval) -> None:
        approval.status = "expired"
        self._approval_changed(approval)
        future = self._decisions.pop(approval.id, None)
        if future is not None and not future.done():
            future.set_result("expired")
        self._publish(self.runs[approval.run_id], "approval_decided", approval_id=approval.id, stage=approval.stage,
                      decision="expired", operator=None, comment="nobody answered in time")

    async def _ask(self, run: RunSummary, plan: RemediationPlan, stage: int, actions: list[PlannedAction]) -> str:
        created = _now()
        approval = Approval(id=f"apr_{uuid.uuid4().hex[:12]}", run_id=run.id, incident_id=run.incident_id, stage=stage,
                            actions=actions, stage_hash=stage_hash(actions), root_cause=plan.root_cause,
                            created_at=_iso(created),
                            expires_at=_iso(created + timedelta(seconds=self.approval_timeout_s)))
        self.approvals[approval.id] = approval
        self._approval_changed(approval)
        future = asyncio.get_running_loop().create_future()
        self._decisions[approval.id] = future
        run.approvals.append(approval.id)
        self._set(run, "awaiting_approval", stage=stage, approval_id=approval.id)
        self._publish(run, "approval_requested", approval=approval.model_dump(mode="json"),
                      precedents=[p.model_dump(mode="json") for p in plan.precedents])
        try:
            return await asyncio.wait_for(asyncio.shield(future), self.approval_timeout_s)
        except asyncio.TimeoutError:
            if approval.status == "pending":
                self._expire(approval)
            return approval.status

    # -- one run, start to end
    async def _drive(self, run: RunSummary) -> None:
        report = self._reports[run.id]
        try:
            self._set(run, "investigating")
            if self.prepare is not None:
                await self.prepare()
            with listening(lambda event, data: self._publish(run, event, **data)):
                resolution = await self.controller.handle(report)
            self._resolutions[run.id] = resolution
            plan, d = resolution.plan, resolution.deliberation
            run.plan_kind, run.owner, run.confidence = plan.kind, plan.owner, plan.confidence
            run.expected_loss, run.agent_calls, run.cost_units = plan.expected_loss, len(d.calls), d.cost_units
            run.decided_at = _iso(_now())
            if plan.kind == "escalate":
                return self._finish(run, "escalated", "acting looked worse than asking a person: a person takes over")
            if plan.policy is None or not plan.policy.approved:
                return self._finish(run, "escalated", "the policy agent did not approve the plan: a person takes over")
            outcomes, resolved = await self._execute(run, report, plan, ask=plan.kind == "approve")
            if resolved is None:
                return self._finish(run, "planned", f"{self.executor.name}: the plan is the result")
            await self._learn(run, report, resolution, outcomes, resolved)
            if resolved:
                return self._finish(run, "resolved", "the health checks pass again")
            return self._finish(run, "unresolved", "not fixed by the approved stages: handed to a person")
        except asyncio.CancelledError:
            for approval_id in run.approvals:
                approval = self.approvals[approval_id]
                if approval.status == "pending":
                    approval.status = "cancelled"
                    self._decisions.pop(approval_id, None)
            self._finish(run, "cancelled", "cancelled by an operator")
        except Exception as e:  # recorded and shown, never silently swallowed
            run.error = f"{type(e).__name__}: {e}"[:500]
            self._finish(run, "failed", "the run stopped with an error")

    async def _execute(self, run, report, plan: RemediationPlan, ask: bool):
        """Stage by stage, health checked after each; stop as soon as it is healthy. Returns one outcome per
        plan action, in plan order, and resolved (None when the executor cannot verify)."""
        done: list[tuple[PlannedAction, ActionOutcome]] = []
        resolved = False
        for n, stage in enumerate(plan.stages(), 1):
            if resolved:
                done += [(a, ActionOutcome(intent=a.intent, status="skipped", detail="already resolved")) for a in stage]
                continue
            asking = ask or await self._needs_person(run, report, plan, n, stage)
            grant = self.policy_grant(run, plan)
            if asking:
                decision = await self._ask(run, plan, n, stage)
                if decision != "approved":
                    done += [(a, ActionOutcome(intent=a.intent, status="rejected", detail=decision)) for a in stage]
                    self._record(run, n, stage, [o for _, o in done[-len(stage):]], healthy=None, decision=decision)
                    continue
                grant = self.grant_for(run, plan, n)
            self._set(run, "executing", stage=n)
            self._publish(run, "stage_started", stage=n, actions=[f"{a.intent} on {a.target} {a.params}" for a in stage],
                          by=grant.operator if grant.kind == "person" else "automatic")
            outcomes = await self._run_stage(run, report, n, stage, grant)
            done += list(zip(stage, outcomes))
            healthy = await self.executor.healthy(run, report)
            self._record(run, n, stage, outcomes, healthy, decision="approved" if asking else "automatic")
            self._publish(run, "stage_finished", stage=n, outcomes=[o.model_dump() for o in outcomes], healthy=healthy)
            resolved = bool(healthy)
        return done, (None if not self.executor.can_change else resolved)

    # -- who allowed a stage, and the gateway's answer
    @staticmethod
    def policy_grant(run: RunSummary, plan: RemediationPlan) -> Grant:
        return Grant(kind="policy", confidence=plan.confidence, priority=run.priority)

    def grant_for(self, run: RunSummary, plan: RemediationPlan, stage: int) -> Grant:
        """A person's grant if a person approved this stage, else the policy agent's."""
        for approval_id in reversed(run.approvals):
            approval = self.approvals.get(approval_id)
            if approval is not None and approval.stage == stage and approval.status == "approved":
                return Grant(kind="person", operator=approval.operator, approval_id=approval.id)
        return self.policy_grant(run, plan)

    async def _needs_person(self, run, report, plan: RemediationPlan, n: int, stage: list[PlannedAction]) -> bool:
        """Would the gateway refuse this automatic stage only because no person approved it? Then ask one."""
        preview = getattr(self.executor, "preview", None)
        if preview is None:
            return False
        refusal = await preview(run, report, n, stage, self.policy_grant(run, plan))
        if refusal is None or not refusal.a_person_may_allow:
            return False  # allowed, or refused whoever asks (the stage itself then records why)
        self._publish(run, "gateway_refused", stage=n, check=refusal.check, reasons=refusal.reasons,
                      then="a person is asked to approve the stage")
        return True

    async def _run_stage(self, run, report, n: int, stage: list[PlannedAction], grant: Grant) -> list[ActionOutcome]:
        try:
            return await self.executor.run_stage(run, report, n, stage, grant=grant)
        except StageRefused as refusal:
            self._publish(run, "gateway_refused", stage=n, check=refusal.check, reasons=refusal.reasons,
                          then="the stage did not run")
            return [ActionOutcome(intent=a.intent, status="rejected",
                                  detail=f"refused by the gateway ({refusal.check}): {'; '.join(refusal.reasons)}"[:500])
                    for a in stage]

    def _record(self, run, stage: int, actions, outcomes, healthy, decision: str) -> None:
        self._execution[run.id].append({"stage": stage, "decision": decision, "healthy": healthy,
                                        "actions": [a.model_dump(mode="json") for a in actions],
                                        "outcomes": [o.model_dump(mode="json") for o in outcomes]})

    async def _learn(self, run, report, resolution: Resolution, outcomes, resolved: bool) -> None:
        execution = ExecutionReport(incident_id=report.incident_id, outcomes=[o for _, o in outcomes],
                                    resolved=resolved, verified_at=_iso(_now()))
        feedback = Feedback.from_report(resolution.plan, execution)
        experience = await self.controller.remember(report, resolution, feedback)
        if self.controller.history != "off":
            self._publish(run, "remembered", owner=experience.owner,
                          labels={f"{p.agent_id}": p.label for p in experience.proposals if p.label})

    # -- bookkeeping
    def _publish(self, run: RunSummary, event: str, **data: Any) -> None:
        item = self.logs[run.id].publish(run.id, event, data)
        self._event_added(run, item)
        self.feed.publish(run.id, event, data)

    def _set(self, run: RunSummary, status: str, **data: Any) -> None:
        run.status, run.updated_at = status, _iso(_now())
        self._publish(run, "status", status=status, **data)
        self._changed(run)

    # hooks for a manager that keeps its state across restarts (service/durable.py); here they do nothing
    def _changed(self, run: RunSummary) -> None:
        pass

    def _approval_changed(self, approval: Approval) -> None:
        pass

    def _event_added(self, run: RunSummary, item: RunEvent) -> None:
        pass

    def _finish(self, run: RunSummary, status: str, outcome: str) -> None:
        run.outcome, run.finished_at = outcome, _iso(_now())
        self._set(run, status, outcome=outcome)
        self._publish(run, "finished", status=status, outcome=outcome, error=run.error)
        self.logs[run.id].close()

    def stats(self) -> dict[str, Any]:
        runs = list(self.runs.values())
        by_status: dict[str, int] = {}
        for r in runs:
            by_status[r.status] = by_status.get(r.status, 0) + 1
        verified = [r for r in runs if r.status in ("resolved", "unresolved")]

        def minutes(a: str | None, b: str | None) -> float | None:
            if not a or not b:
                return None
            return (datetime.fromisoformat(b) - datetime.fromisoformat(a)).total_seconds() / 60

        to_decide = [m for r in runs if (m := minutes(r.created_at, r.decided_at)) is not None]
        to_resolve = [m for r in runs if r.status == "resolved" and (m := minutes(r.created_at, r.finished_at)) is not None]
        return {"runs": len(runs), "by_status": by_status,
                "active": sum(r.status not in TERMINAL for r in runs),  # queued, investigating, waiting or executing
                "pending_approvals": sum(a.status == "pending" for a in self.approvals.values()),
                "resolved_share": (by_status.get("resolved", 0) / len(verified)) if verified else None,
                "mean_minutes_to_plan": sum(to_decide) / len(to_decide) if to_decide else None,
                "mean_minutes_to_resolve": sum(to_resolve) / len(to_resolve) if to_resolve else None,
                "agent_calls": sum(r.agent_calls for r in runs), "cost_units": round(sum(r.cost_units for r in runs), 2)}

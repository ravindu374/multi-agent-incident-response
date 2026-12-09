"""Block 8 - Durable runs: the incident workflow as a LangGraph graph, checkpointed after every step.

    history -> route -> deliberate -> plan -> policy --escalate / not approved--> close
                                                 \\--> next --> approve (a person: interrupt) --> execute --> next
                                                         \\-----------------------------------> execute --> next
                                                          \\ (resolved, or no stage left) --> learn --> close

An automatic stage goes to "approve" too when the execution gateway would refuse it without a person (Block 9b:
the next node previews it; automatic fixes paused, the speed limit, a kind of fix without earned automation).

Each node calls one step of the existing controller (controller/pipeline.py step_*): the routing, the agents
over A2A, the expected-loss optimizer and the policy agent are unchanged; LangGraph only decides what runs
next and saves the run's state after every node (checkpoints in state_dir/checkpoints.sqlite).

What that buys:
  restart     a run interrupted by a restart continues from its last finished node (recover()); a run
              waiting for a person is still waiting, and the person's decision resumes it
  approval    the approve node pauses the graph (LangGraph interrupt); a decision resumes it with
              Command(resume=...). Approvals stay bound to the stage's exact actions (stage_hash)
  no repeats  the execution ledger (service/store.py) writes "started" before the executor runs a stage and
              "done" after. A resumed run that finds "started" without "done" does not run those actions
              again; the health check alone decides what happened
Runs, approvals and events are kept in state_dir/runs.sqlite, so the API and the dashboard see them after
a restart. LangGraph cannot load on the Windows dev laptop (Windows Application Control blocks its compiled
dependency ormsgpack), so this runs in Docker (docker-compose.app.yml).

Needs Python 3.11+: before 3.11 asyncio cannot hand a context to a task, so LangGraph cannot give an async node
its run context and interrupt() in the approve node fails ("Called get_config outside of a runnable context").
"""
from __future__ import annotations

import sys

if sys.version_info < (3, 11):
    raise ImportError("durable runs need Python 3.11+ (LangGraph's interrupt() cannot find its run context in an "
                      f"async node on Python {sys.version_info.major}.{sys.version_info.minor})")

import asyncio  # noqa: E402  (after the version check, on purpose)
import uuid  # noqa: E402
from datetime import datetime, timedelta, timezone  # noqa: E402
from pathlib import Path  # noqa: E402
from typing import Any, TypedDict  # noqa: E402

from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver  # noqa: E402
from langgraph.graph import END, START, StateGraph  # noqa: E402
from langgraph.types import Command, interrupt  # noqa: E402

from controller.contracts import IncidentReport
from controller.events import listening
from controller.history import HistoryReport
from controller.memory import Feedback
from controller.orchestrator import AgentCall, Deliberation
from controller.pipeline import Controller, Resolution
from controller.plan import ActionOutcome, ExecutionReport, RemediationPlan
from controller.router import RoutingDecision, priority_of

from .runs import TERMINAL, Approval, EventLog, Executor, RunEvent, RunManager, RunSummary, _iso, _now, stage_hash
from .store import RunStore


class RunState(TypedDict, total=False):
    run_id: str
    incident: dict
    history: dict | None
    calls: list
    decision: dict
    deliberation: dict
    plan: dict
    stage: int  # index of the next stage to consider (0-based)
    results: list  # one record per stage handled: decision, outcomes, healthy
    resolved: bool
    answer: str  # the person's answer for the current stage
    ask: bool  # Block 9b: the gateway would refuse this automatic stage without a person's yes: ask one


def _stages(plan: dict) -> int:
    return len({a["stage"] for a in plan.get("actions", [])})


class DurableRunManager(RunManager):
    """The same API as RunManager; runs survive a restart. Call `await open()` before use, `close()` after."""

    durable = True

    def __init__(self, controller: Controller, executor: Executor | None = None, state_dir: Path | str = "state",
                 approval_timeout_s: float = 1800.0, prepare=None):
        super().__init__(controller, executor, approval_timeout_s, prepare)
        self.state_dir = Path(state_dir)
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.store = RunStore(self.state_dir / "runs.sqlite")
        self.graph = None
        self._saver_cm = None
        self._timers: dict[str, asyncio.Task] = {}
        self._closing = False

    # -- lifecycle
    async def open(self) -> DurableRunManager:
        self._saver_cm = AsyncSqliteSaver.from_conn_string(str(self.state_dir / "checkpoints.sqlite"))
        saver = await self._saver_cm.__aenter__()
        self.graph = build_graph(self).compile(checkpointer=saver)
        await self.recover()
        return self

    async def close(self) -> None:
        """Stop without changing any run's state (as a crash or a restart would): recover() picks them up."""
        self._closing = True
        for task in [*self._timers.values(), *self._tasks.values()]:
            task.cancel()
        await asyncio.gather(*self._timers.values(), *self._tasks.values(), return_exceptions=True)
        if self._saver_cm is not None:
            await self._saver_cm.__aexit__(None, None, None)
        self.store.close()

    def _config(self, run_id: str) -> dict:
        return {"configurable": {"thread_id": run_id}, "recursion_limit": 60}  # bounded: no endless loop

    # -- starting, deciding, cancelling (the API of RunManager)
    def start(self, report: IncidentReport) -> RunSummary:
        now = _iso(_now())
        run = RunSummary(id=f"run_{uuid.uuid4().hex[:12]}", incident_id=report.incident_id, title=report.title,
                         priority=priority_of(report), created_at=now, updated_at=now)
        self.runs[run.id], self._reports[run.id], self.logs[run.id] = run, report, EventLog()
        self._execution[run.id] = []
        self._publish(run, "run_created", incident_id=run.incident_id, title=run.title, priority=run.priority)
        self._changed(run)
        first: RunState = {"run_id": run.id, "incident": report.model_dump(mode="json"), "stage": 0, "results": []}
        self._tasks[run.id] = asyncio.create_task(self._advance(run, first), name=run.id)
        return run

    def decide(self, approval_id: str, approve: bool, operator: str, stage_hash_: str, comment: str = "") -> Approval:
        approval = super().decide(approval_id, approve, operator, stage_hash_, comment)  # checks + records it
        self._resume(approval)
        return approval

    def _expire(self, approval: Approval) -> None:
        was_pending = approval.status == "pending"
        super()._expire(approval)
        if was_pending:
            self._resume(approval)

    def _resume(self, approval: Approval) -> None:
        timer = self._timers.pop(approval.id, None)
        if timer is not None and timer is not asyncio.current_task():
            timer.cancel()
        run = self.runs[approval.run_id]
        self._tasks[run.id] = asyncio.create_task(self._advance(run, Command(resume=approval.status)), name=run.id)

    async def wait(self, run_id: str) -> RunSummary:
        """Until the run is over. A run paused for a person has no task meanwhile (its state is in the
        checkpoint), so this waits through the pause: use it once a decision or an expiry is on its way."""
        while self.get(run_id).status not in TERMINAL:
            task = self._tasks.get(run_id)
            if task is not None and not task.done():
                await asyncio.gather(task, return_exceptions=True)
            else:
                await asyncio.sleep(0.02)
        return self.get(run_id)

    def cancel(self, run_id: str) -> RunSummary:
        run = self.get(run_id)
        if run.status in TERMINAL:
            return run
        task = self._tasks.get(run_id)
        if task is not None and not task.done():
            task.cancel()  # _advance records the cancellation
        else:  # paused, waiting for a person: nothing is running
            self._cancel_approvals(run)
            self._finish(run, "cancelled", "cancelled by an operator")
        return run

    def _cancel_approvals(self, run: RunSummary) -> None:
        for approval_id in run.approvals:
            approval = self.approvals[approval_id]
            if approval.status == "pending":
                approval.status = "cancelled"
                self._approval_changed(approval)
                timer = self._timers.pop(approval_id, None)
                if timer is not None:
                    timer.cancel()

    async def _advance(self, run: RunSummary, value: Any) -> None:
        """Run the graph until it ends or pauses. value: the first state, a Command(resume=...), or None to
        continue from the last checkpoint after a restart."""
        try:
            if self.prepare is not None:
                await self.prepare()
            with listening(lambda event, data: self._publish(run, event, **data)):
                await self.graph.ainvoke(value, self._config(run.id), durability="sync")  # saved before the next step
        except asyncio.CancelledError:
            if self._closing:  # a shutdown: leave the run as it is, recover() continues it
                raise
            self._cancel_approvals(run)
            self._finish(run, "cancelled", "cancelled by an operator")
        except Exception as e:
            run.error = f"{type(e).__name__}: {e}"[:500]
            self._finish(run, "failed", "the run stopped with an error")

    # -- approvals inside the graph
    def approval_for(self, run: RunSummary, plan: RemediationPlan, stage: int, actions) -> Approval:
        """The approval request for this stage, made once: the approve node runs again when it is resumed."""
        for approval_id in run.approvals:
            approval = self.approvals[approval_id]
            if approval.stage == stage:
                return approval
        created = _now()
        approval = Approval(id=f"apr_{uuid.uuid4().hex[:12]}", run_id=run.id, incident_id=run.incident_id, stage=stage,
                            actions=actions, stage_hash=stage_hash(actions), root_cause=plan.root_cause,
                            created_at=_iso(created),
                            expires_at=_iso(created + timedelta(seconds=self.approval_timeout_s)))
        self.approvals[approval.id] = approval
        run.approvals.append(approval.id)
        self._approval_changed(approval)
        self._set(run, "awaiting_approval", stage=stage, approval_id=approval.id)
        self._publish(run, "approval_requested", approval=approval.model_dump(mode="json"),
                      precedents=[p.model_dump(mode="json") for p in plan.precedents])
        self._arm(approval)
        return approval

    def _arm(self, approval: Approval) -> None:
        async def expire_later():
            left = (datetime.fromisoformat(approval.expires_at) - datetime.now(timezone.utc)).total_seconds()
            await asyncio.sleep(max(0.0, left))
            if approval.status == "pending":
                self._expire(approval)

        self._timers[approval.id] = asyncio.create_task(expire_later())

    # -- after a restart
    async def recover(self) -> None:
        for data, resolution, execution in self.store.runs():
            run = RunSummary.model_validate(data)
            self.runs[run.id], self._execution[run.id] = run, execution
            if resolution is not None:
                self._resolutions[run.id] = Resolution.model_validate(resolution)
            log = EventLog()
            for item in self.store.events(run.id):
                log.items.append(RunEvent.model_validate(item))
            log._next = (log.items[-1].id + 1) if log.items else 1
            self.logs[run.id] = log
        for data in self.store.approvals():
            approval = Approval.model_validate(data)
            self.approvals[approval.id] = approval
        for run in list(self.runs.values()):
            if run.status in TERMINAL:
                self.logs[run.id].close()
                continue
            snapshot = await self.graph.aget_state(self._config(run.id))
            if not snapshot.values:  # stopped before the first checkpoint: nothing to continue from
                self._finish(run, "failed", "interrupted before its first step was saved: start it again")
                continue
            if snapshot.values.get("incident"):
                self._reports[run.id] = IncidentReport.model_validate(snapshot.values["incident"])
            pending = [self.approvals[a] for a in run.approvals if self.approvals[a].status == "pending"]
            self._publish(run, "recovered", status=run.status, waiting_for_approval=bool(pending))
            if pending:
                self._arm(pending[0])  # still waiting for a person (expires as planned, even across restarts)
            else:  # stopped mid-step: continue from the last checkpoint (the ledger stops any repeat)
                self._tasks[run.id] = asyncio.create_task(self._advance(run, None), name=run.id)

    # -- persistence hooks
    def _changed(self, run: RunSummary) -> None:
        resolution = self._resolutions.get(run.id)
        self.store.save_run(run.id, run.model_dump(mode="json"),
                            None if resolution is None else resolution.model_dump(mode="json"),
                            self._execution.get(run.id, []))

    def _approval_changed(self, approval: Approval) -> None:
        self.store.save_approval(approval.id, approval.run_id, approval.stage, approval.model_dump(mode="json"))

    def _event_added(self, run: RunSummary, item: RunEvent) -> None:
        self.store.add_event(run.id, item.id, item.model_dump(mode="json"))


def build_graph(m: DurableRunManager) -> StateGraph:
    c = m.controller

    def report_of(state: RunState) -> IncidentReport:
        return IncidentReport.model_validate(state["incident"])

    async def history(state: RunState) -> dict:
        found, calls = await c.step_history(report_of(state))
        return {"history": None if found is None else found.model_dump(mode="json"),
                "calls": [x.model_dump(mode="json") for x in calls]}

    async def route(state: RunState) -> dict:
        found = HistoryReport.model_validate(state["history"]) if state.get("history") else None
        return {"decision": c.step_route(report_of(state), found).model_dump(mode="json")}

    async def deliberate(state: RunState) -> dict:
        found = HistoryReport.model_validate(state["history"]) if state.get("history") else None
        d = await c.step_deliberate(report_of(state), RoutingDecision.model_validate(state["decision"]), found,
                                    [AgentCall.model_validate(x) for x in state.get("calls", [])])
        return {"deliberation": d.model_dump(mode="json")}

    async def plan_node(state: RunState) -> dict:
        d = Deliberation.model_validate(state["deliberation"])
        plan = await c.step_plan(report_of(state), d)
        return {"plan": plan.model_dump(mode="json"), "deliberation": d.model_dump(mode="json")}

    async def policy(state: RunState) -> dict:
        d = Deliberation.model_validate(state["deliberation"])
        plan = await c.step_policy(RemediationPlan.model_validate(state["plan"]), d)
        run = m.runs[state["run_id"]]
        m._resolutions[run.id] = Resolution(deliberation=d, plan=plan)
        run.plan_kind, run.owner, run.confidence = plan.kind, plan.owner, plan.confidence
        run.expected_loss, run.agent_calls, run.cost_units = plan.expected_loss, len(d.calls), d.cost_units
        run.decided_at = _iso(_now())
        m._changed(run)
        return {"plan": plan.model_dump(mode="json"), "deliberation": d.model_dump(mode="json")}

    def after_policy(state: RunState) -> str:
        plan = state["plan"]
        approved = bool(plan.get("policy") and plan["policy"]["approved"])
        return "close" if plan["kind"] == "escalate" or not approved else "next"

    async def next_node(state: RunState) -> dict:
        n, plan = state.get("stage", 0), state["plan"]
        if state.get("resolved") or n >= _stages(plan) or plan["kind"] == "approve":
            return {"ask": False}
        p = RemediationPlan.model_validate(plan)  # an automatic stage: would the gateway let it run alone?
        return {"ask": await m._needs_person(m.runs[state["run_id"]], report_of(state), p, n + 1, p.stages()[n])}

    def after_next(state: RunState) -> str:
        if state.get("resolved") or state.get("stage", 0) >= _stages(state["plan"]):
            return "learn"
        return "approve" if state["plan"]["kind"] == "approve" or state.get("ask") else "execute"

    async def approve(state: RunState) -> dict:
        run, plan, n = m.runs[state["run_id"]], RemediationPlan.model_validate(state["plan"]), state.get("stage", 0)
        actions = plan.stages()[n]
        approval = m.approval_for(run, plan, n + 1, actions)
        answer = interrupt({"approval_id": approval.id, "stage": n + 1})  # the graph pauses here
        if answer == "approved":
            return {"answer": "approved"}
        record = {"stage": n + 1, "decision": answer, "healthy": None,
                  "actions": [a.model_dump(mode="json") for a in actions],
                  "outcomes": [ActionOutcome(intent=a.intent, status="rejected", detail=answer).model_dump() for a in actions]}
        results = [*state.get("results", []), record]
        m._execution[run.id] = results
        m._changed(run)
        return {"answer": answer, "results": results, "stage": n + 1, "ask": False}

    def after_approve(state: RunState) -> str:
        return "execute" if state.get("answer") == "approved" else "next"

    async def execute(state: RunState) -> dict:
        run, plan, n = m.runs[state["run_id"]], RemediationPlan.model_validate(state["plan"]), state.get("stage", 0)
        report, actions = report_of(state), plan.stages()[n]
        grant = m.grant_for(run, plan, n + 1)  # a person's, if one approved this stage; else the policy agent's
        key = f"{run.id}:{n + 1}:{stage_hash(actions)}"
        ledger = m.store.execution(key)
        if ledger is not None and ledger[0] == "done":  # finished before a restart: never again
            outcomes = [ActionOutcome.model_validate(o) for o in ledger[1]]
        elif ledger is not None:  # started but never finished: the service stopped in the middle
            outcomes = [ActionOutcome(intent=a.intent, status="failed",
                                      detail="interrupted mid-stage: not run again (unknown; the health check decides)")
                        for a in actions]
            m._publish(run, "stage_interrupted", stage=n + 1)
        else:
            m._set(run, "executing", stage=n + 1)
            m._publish(run, "stage_started", stage=n + 1, actions=[f"{a.intent} on {a.target} {a.params}" for a in actions],
                       by=grant.operator if grant.kind == "person" else "automatic")
            m.store.execution_started(key)
            outcomes = await m._run_stage(run, report, n + 1, actions, grant)  # a gateway refusal: rejected
            m.store.execution_done(key, [o.model_dump() for o in outcomes])
        healthy = await m.executor.healthy(run, report)
        record = {"stage": n + 1, "decision": "approved" if grant.kind == "person" else "automatic", "healthy": healthy,
                  "actions": [a.model_dump(mode="json") for a in actions], "outcomes": [o.model_dump() for o in outcomes]}
        results = [*state.get("results", []), record]
        m._execution[run.id] = results
        m._changed(run)
        m._publish(run, "stage_finished", stage=n + 1, outcomes=[o.model_dump() for o in outcomes], healthy=healthy)
        return {"results": results, "stage": n + 1, "resolved": bool(healthy), "answer": "", "ask": False}

    async def learn(state: RunState) -> dict:
        if not m.executor.can_change:
            return {}  # a dry run verified nothing: nothing to learn
        run, plan, report = m.runs[state["run_id"]], RemediationPlan.model_validate(state["plan"]), report_of(state)
        done = {r["stage"]: r["outcomes"] for r in state.get("results", [])}
        outcomes = []
        for n, stage in enumerate(plan.stages(), 1):
            outcomes += ([ActionOutcome.model_validate(o) for o in done[n]] if n in done else
                         [ActionOutcome(intent=a.intent, status="skipped", detail="already resolved") for a in stage])
        execution = ExecutionReport(incident_id=report.incident_id, outcomes=outcomes,
                                    resolved=bool(state.get("resolved")), verified_at=_iso(_now()))
        resolution = Resolution(deliberation=Deliberation.model_validate(state["deliberation"]), plan=plan)
        experience = await c.remember(report, resolution, Feedback.from_report(plan, execution))
        if c.history != "off":
            m._publish(run, "remembered", owner=experience.owner,
                       labels={p.agent_id: p.label for p in experience.proposals if p.label})
        return {}

    async def close(state: RunState) -> dict:
        run, plan = m.runs[state["run_id"]], state.get("plan") or {}
        approved = bool(plan.get("policy") and plan["policy"]["approved"])
        if plan.get("kind") == "escalate":
            m._finish(run, "escalated", "acting looked worse than asking a person: a person takes over")
        elif not approved:
            m._finish(run, "escalated", "the policy agent did not approve the plan: a person takes over")
        elif not m.executor.can_change:
            m._finish(run, "planned", f"{m.executor.name}: the plan is the result")
        elif state.get("resolved"):
            m._finish(run, "resolved", "the health checks pass again")
        else:
            m._finish(run, "unresolved", "not fixed by the approved stages: handed to a person")
        return {}

    g = StateGraph(RunState)
    for name, fn in (("history", history), ("route", route), ("deliberate", deliberate), ("plan", plan_node),
                     ("policy", policy), ("next", next_node), ("approve", approve), ("execute", execute),
                     ("learn", learn), ("close", close)):
        g.add_node(name, fn)
    g.add_edge(START, "history")
    g.add_edge("history", "route")
    g.add_edge("route", "deliberate")
    g.add_edge("deliberate", "plan")
    g.add_edge("plan", "policy")
    g.add_conditional_edges("policy", after_policy, {"close": "close", "next": "next"})
    g.add_conditional_edges("next", after_next, {"learn": "learn", "approve": "approve", "execute": "execute"})
    g.add_conditional_edges("approve", after_approve, {"execute": "execute", "next": "next"})
    g.add_edge("execute", "next")
    g.add_edge("learn", "close")
    g.add_edge("close", END)
    return g

"""Block 8: durable runs (LangGraph, checkpointed): every service test again, plus restarts.

LangGraph cannot load on the Windows dev laptop (Windows Application Control blocks its compiled dependency
ormsgpack), so these run in Docker:  docker compose -f docker-compose.app.yml run --rm service python -m unittest
"""
import asyncio
import unittest
import uuid
from pathlib import Path

import httpx

from controller.plan import ActionOutcome
from oncall.sim_executor import SimulatedExecutor
from service.app import create_app
from service.runs import DryRunExecutor
from service.wiring import build_local
from tests import test_gateway as gw
from tests import test_service as base

try:
    from service.durable import DurableRunManager

    LANGGRAPH, WHY = True, ""
except ImportError as e:  # the Windows laptop (LangGraph blocked) or Python < 3.11
    LANGGRAPH, WHY = False, f"durable runs are unavailable here ({e}); run these in Docker"


class Opening:
    """An HTTP client that opens the durable manager first (httpx's ASGI transport skips the app's lifespan)."""

    def __init__(self, app):
        self.app = app

    async def __aenter__(self):
        await self.app.state.manager.open()
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app), base_url="http://test")
        return await self.client.__aenter__()

    async def __aexit__(self, *exc):
        await self.client.__aexit__(*exc)
        await self.app.state.manager.close()


class DurableMixin:
    def service(self, dry_run: bool = False, memory: bool = False, timeout: float = 1800.0):
        folder = str(Path(self.tmp.name) / f"memory-{uuid.uuid4().hex[:6]}") if memory else None
        controller, incidents = build_local(self.data / "incidents.jsonl", memory=folder)
        executor = DryRunExecutor() if dry_run else SimulatedExecutor(self.data, delay_s=0)
        manager = DurableRunManager(controller, executor, state_dir=Path(self.tmp.name) / f"state-{uuid.uuid4().hex[:6]}",
                                    approval_timeout_s=timeout)
        return manager, create_app(manager, incidents)

    @staticmethod
    def client(app):
        return Opening(app)


@unittest.skipUnless(LANGGRAPH, WHY)
class DurableBasicsTest(DurableMixin, base.BasicsTest):
    pass


@unittest.skipUnless(LANGGRAPH, WHY)
class DurableAutomaticPlanTest(DurableMixin, base.AutomaticPlanTest):
    pass


@unittest.skipUnless(LANGGRAPH, WHY)
class DurableApprovalTest(DurableMixin, base.ApprovalTest):
    pass


class StuckExecutor(SimulatedExecutor):
    """Applies a stage's actions, then hangs before reporting back: the service dies in between."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.calls, self.hang = 0, True

    async def run_stage(self, run, report, stage, actions, grant=None):
        self.calls += 1
        self.ran.setdefault(run.id, []).extend(actions)  # the change took effect on the platform
        if self.hang:
            await asyncio.sleep(3600)
        return [ActionOutcome(intent=a.intent, status="done") for a in actions]


@unittest.skipUnless(LANGGRAPH, WHY)
class RestartTest(base.ServiceCase):
    def manager(self, state: Path, executor):
        controller, incidents = build_local(self.data / "incidents.jsonl")
        return DurableRunManager(controller, executor, state_dir=state), incidents

    def state(self) -> Path:
        return Path(self.tmp.name) / f"state-{uuid.uuid4().hex[:6]}"

    def test_a_run_waiting_for_a_person_survives_a_restart(self):
        state, executor = self.state(), SimulatedExecutor(self.data, delay_s=0)

        async def main():
            a, incidents = self.manager(state, executor)
            await a.open()
            run = a.start(incidents[self.fault["D1"]])
            await base.until(lambda: a.get(run.id).status == "awaiting_approval")
            approval = next(x for x in a.approvals.values() if x.run_id == run.id)
            steps_before = len(a.logs[run.id].items)
            await a.close()  # the service stops: a restart, a crash

            b, _ = self.manager(state, executor)
            await b.open()
            self.assertEqual(b.get(run.id).status, "awaiting_approval")
            self.assertEqual(b.approvals[approval.id].status, "pending")
            self.assertGreater(len(b.logs[run.id].items), steps_before)  # the old steps, then "recovered"
            b.decide(approval.id, True, "ravindu", approval.stage_hash)
            await b.wait(run.id)
            self.assertEqual(b.get(run.id).status, "resolved")
            self.assertEqual(len(executor.ran[run.id]), 1)  # the approved fix ran once
            ids = [e.id for e in b.logs[run.id].items]
            self.assertEqual(ids, list(range(1, len(ids) + 1)))  # one unbroken feed across the restart
            await b.close()

        asyncio.run(main())

    def test_a_stage_cut_off_mid_run_is_never_run_again(self):
        state, executor = self.state(), StuckExecutor(self.data, delay_s=0)

        async def main():
            a, incidents = self.manager(state, executor)
            await a.open()
            run = a.start(incidents[self.fault["N1"]])
            await base.until(lambda: executor.calls == 1)  # inside the executor: the ledger says "started"
            await a.close()  # the service dies before the executor reports back
            executor.hang = False

            b, _ = self.manager(state, executor)
            await b.open()  # continues from the last checkpoint: the execute step again
            await b.wait(run.id)
            self.assertEqual(executor.calls, 1)  # NOT run a second time
            self.assertEqual(b.get(run.id).status, "resolved")  # it had taken effect: the health check says so
            names = [e.event for e in b.logs[run.id].items]
            self.assertIn("recovered", names)
            self.assertIn("stage_interrupted", names)
            await b.close()

        asyncio.run(main())

    def test_finished_runs_are_still_listed_after_a_restart(self):
        state, executor = self.state(), SimulatedExecutor(self.data, delay_s=0)

        async def main():
            a, incidents = self.manager(state, executor)
            await a.open()
            run = a.start(incidents[self.fault["N1"]])
            await a.wait(run.id)
            await a.close()
            b, _ = self.manager(state, executor)
            await b.open()
            self.assertEqual(b.get(run.id).status, "resolved")
            self.assertIsNotNone(b.detail(run.id).resolution)
            self.assertTrue(b.logs[run.id].closed)
            self.assertNotIn("recovered", [e.event for e in b.logs[run.id].items])  # nothing to continue
            await b.close()

        asyncio.run(main())



class DurableGatewayMixin:
    """Block 9b: the gateway tests again, on durable runs (an automatic stage the gateway would refuse goes to
    the approve node; a person's approval becomes a person's ticket)."""

    def manager_for(self, controller, executor, timeout):
        return DurableRunManager(controller, executor, state_dir=Path(self.tmp.name) / f"state-{uuid.uuid4().hex[:6]}",
                                 approval_timeout_s=timeout)

    @staticmethod
    def client(app):
        return Opening(app)


@unittest.skipUnless(LANGGRAPH and gw.MCP, WHY or "the MCP SDK is not installed")
class DurableGatewayServiceTest(DurableGatewayMixin, gw.GatewayServiceTest):
    pass


if __name__ == "__main__":
    unittest.main()

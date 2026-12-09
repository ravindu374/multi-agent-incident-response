"""Block 7a: the incident service over HTTP: runs in the background, a live event stream with replay, and
human approval bound to the exact actions (in-process agents, the lab's simulated executor)."""
import asyncio
import json
import tempfile
import unittest
import uuid
from pathlib import Path

import httpx

from oncall.memory_eval import build_memory
from oncall.sim_executor import SimulatedExecutor
from oncall.synth import generate
from oncall.synth.generate import write_dataset
from service.app import create_app
from service.runs import TERMINAL, DryRunExecutor, EventLog, RunManager
from service.wiring import build_local

API = "/api/v1"


def parse_sse(text: str) -> list[dict]:
    events = []
    for block in text.split("\n\n"):
        fields = dict(line.split(": ", 1) for line in block.splitlines() if ": " in line and not line.startswith(":"))
        if "data" in fields:
            events.append({"id": int(fields["id"]), "event": fields["event"], **json.loads(fields["data"])})
    return events


async def until(check, timeout: float = 15.0):
    deadline = asyncio.get_running_loop().time() + timeout
    while not check():
        if asyncio.get_running_loop().time() > deadline:
            raise AssertionError("timed out waiting")
        await asyncio.sleep(0.02)


class ServiceCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        incidents, truths, manifest = generate(per_fault=2, seed=53)
        cls.data = Path(cls.tmp.name) / "data"
        write_dataset(cls.data, incidents, truths, manifest)
        cls.fault = {}
        for t in truths:
            cls.fault.setdefault(t["fault_id"], t["incident_id"])

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def service(self, dry_run: bool = False, memory: bool = False, timeout: float = 1800.0):
        folder = str(Path(self.tmp.name) / f"memory-{uuid.uuid4().hex[:6]}") if memory else None
        controller, incidents = build_local(self.data / "incidents.jsonl", memory=folder)
        executor = DryRunExecutor() if dry_run else SimulatedExecutor(self.data, delay_s=0)
        manager = RunManager(controller, executor, approval_timeout_s=timeout)
        return manager, create_app(manager, incidents)

    @staticmethod
    def client(app) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")

    @staticmethod
    def store(manager):
        return manager.controller.orchestrator.link.history_agent.store


class BasicsTest(ServiceCase):
    def test_health_ready_and_the_incidents_without_any_answer_key(self):
        manager, app = self.service()

        async def main():
            async with self.client(app) as c:
                self.assertEqual((await c.get(f"{API}/health")).json(), {"status": "ok"})
                ready = (await c.get(f"{API}/ready")).json()
                self.assertTrue(ready["ready"])
                self.assertIn("simulated", ready["executor"])
                page = (await c.get(f"{API}/incidents", params={"limit": 3})).json()
                self.assertEqual((page["total"], len(page["items"])), (28, 3))
                self.assertEqual(set(page["items"][0]), {"incident_id", "title", "opened_at", "priority", "alerts"})
                self.assertEqual(len((await c.get(f"{API}/agents")).json()), 11)

        asyncio.run(main())

    def test_bad_requests(self):
        manager, app = self.service()

        async def main():
            async with self.client(app) as c:
                self.assertEqual((await c.post(f"{API}/runs", json={"incident_id": "nope"})).status_code, 404)
                self.assertEqual((await c.post(f"{API}/runs", json={})).status_code, 422)
                self.assertEqual((await c.get(f"{API}/runs/nope")).status_code, 404)
                self.assertEqual((await c.get(f"{API}/runs/nope/events")).status_code, 404)
                self.assertEqual((await c.post(f"{API}/approvals/nope", json={
                    "decision": "approve", "operator": "me", "stage_hash": "x"})).status_code, 404)

        asyncio.run(main())

    def test_the_event_log_replays_then_follows(self):
        async def main():
            log, seen = EventLog(), []
            log.publish("r", "a", {})
            log.publish("r", "b", {})

            async def reader():
                async for item in log.follow(after=1, heartbeat_s=5):
                    seen.append(item.event)

            task = asyncio.create_task(reader())
            await asyncio.sleep(0.01)
            log.publish("r", "c", {})
            log.close()
            await asyncio.wait_for(task, 2)
            self.assertEqual(seen, ["b", "c"])  # after event 1: replay b, then the new c, then the end

        asyncio.run(main())


class AutomaticPlanTest(ServiceCase):
    def test_a_run_streams_its_steps_and_ends_verified(self):
        manager, app = self.service(memory=True)

        async def main():
            async with self.client(app) as c:
                r = await c.post(f"{API}/runs", json={"incident_id": self.fault["N1"]})
                self.assertEqual(r.status_code, 202)
                run_id = r.json()["id"]
                self.assertEqual(r.headers["location"], f"{API}/runs/{run_id}")
                await manager.wait(run_id)
                run = (await c.get(f"{API}/runs/{run_id}")).json()
                self.assertEqual((run["status"], run["plan_kind"]), ("resolved", "remediate"))
                self.assertTrue(run["execution"][0]["healthy"])
                self.assertIsNotNone(run["resolution"]["plan"])
                self.assertNotIn("trust", run["resolution"]["deliberation"]["routing"])  # internals stay out

                events = parse_sse((await c.get(f"{API}/runs/{run_id}/events")).text)
                names = [e["event"] for e in events]
                for step in ("run_created", "routed", "call_started", "call_finished", "plan", "decided",
                             "stage_started", "stage_finished", "remembered", "finished"):
                    self.assertIn(step, names)
                self.assertEqual([e["id"] for e in events], list(range(1, len(events) + 1)))
                self.assertEqual({e["run_id"] for e in events}, {run_id})
                later = parse_sse((await c.get(f"{API}/runs/{run_id}/events", params={"after": 5})).text)
                self.assertEqual(later[0]["id"], 6)
                resumed = parse_sse((await c.get(f"{API}/runs/{run_id}/events", headers={"Last-Event-ID": "7"})).text)
                self.assertEqual(resumed[0]["id"], 8)  # a reconnecting browser misses nothing
                self.assertEqual(len(self.store(manager)), 1)  # the verified outcome was remembered
                stats = (await c.get(f"{API}/stats")).json()
                self.assertEqual((stats["runs"], stats["by_status"], stats["resolved_share"]), (1, {"resolved": 1}, 1.0))
                self.assertEqual(stats["active"], 0)  # finished runs are not active

        asyncio.run(main())

    def test_a_dry_run_changes_nothing_and_teaches_nothing(self):
        manager, app = self.service(dry_run=True, memory=True)

        async def main():
            async with self.client(app) as c:
                run_id = (await c.post(f"{API}/runs", json={"incident_id": self.fault["N1"]})).json()["id"]
                run = (await manager.wait(run_id))
                self.assertEqual(run.status, "planned")
                detail = (await c.get(f"{API}/runs/{run_id}")).json()
                self.assertEqual({o["status"] for s in detail["execution"] for o in s["outcomes"]}, {"skipped"})
                self.assertEqual(len(self.store(manager)), 0)

        asyncio.run(main())

    def test_runs_side_by_side_keep_their_own_steps(self):
        manager, app = self.service()

        async def main():
            async with self.client(app) as c:
                a = (await c.post(f"{API}/runs", json={"incident_id": self.fault["N1"]})).json()["id"]
                b = (await c.post(f"{API}/runs", json={"incident_id": self.fault["N2"]})).json()["id"]
                await asyncio.gather(manager.wait(a), manager.wait(b))
                for run_id in (a, b):
                    events = parse_sse((await c.get(f"{API}/runs/{run_id}/events")).text)
                    self.assertEqual({e["run_id"] for e in events}, {run_id})
                self.assertEqual({e.run_id for e in manager.feed.items}, {a, b})

        asyncio.run(main())


class ApprovalTest(ServiceCase):
    """D1 (a renamed field) is fixed by a high-risk field mapping: the plan waits for a person."""

    async def start_and_wait_for_the_request(self, c, manager):
        run_id = (await c.post(f"{API}/runs", json={"incident_id": self.fault["D1"]})).json()["id"]
        await until(lambda: manager.get(run_id).status == "awaiting_approval" or manager.get(run_id).status in TERMINAL)
        self.assertEqual(manager.get(run_id).status, "awaiting_approval")
        pending = (await c.get(f"{API}/approvals", params={"status": "pending"})).json()
        self.assertEqual(len(pending), 1)
        return run_id, pending[0]

    def decision(self, approval, decision="approve", stage_hash=None):
        return {"decision": decision, "operator": "ravindu", "comment": "checked the source sample",
                "stage_hash": stage_hash or approval["stage_hash"]}

    def test_a_person_approves_the_exact_actions_and_the_fix_runs(self):
        manager, app = self.service(memory=True)

        async def main():
            async with self.client(app) as c:
                run_id, approval = await self.start_and_wait_for_the_request(c, manager)
                self.assertEqual(approval["actions"][0]["intent"], "map_schema_fields")
                stats = (await c.get(f"{API}/stats")).json()
                self.assertEqual((stats["active"], stats["pending_approvals"]), (1, 1))  # waiting for a person is active
                stale = await c.post(f"{API}/approvals/{approval['id']}", json=self.decision(approval, stage_hash="old"))
                self.assertEqual(stale.status_code, 409)  # approving other actions than the ones waiting: refused
                ok = await c.post(f"{API}/approvals/{approval['id']}", json=self.decision(approval))
                self.assertEqual((ok.status_code, ok.json()["status"], ok.json()["operator"]), (200, "approved", "ravindu"))
                run = await manager.wait(run_id)
                self.assertEqual(run.status, "resolved")
                self.assertEqual((await c.get(f"{API}/stats")).json()["active"], 0)
                again = await c.post(f"{API}/approvals/{approval['id']}", json=self.decision(approval))
                self.assertEqual(again.status_code, 409)
                names = [e["event"] for e in parse_sse((await c.get(f"{API}/runs/{run_id}/events")).text)]
                self.assertLess(names.index("approval_requested"), names.index("approval_decided"))
                self.assertLess(names.index("approval_decided"), names.index("stage_started"))
                self.assertEqual(len(self.store(manager)), 1)

        asyncio.run(main())

    def test_a_rejected_stage_never_runs(self):
        manager, app = self.service()

        async def main():
            async with self.client(app) as c:
                run_id, approval = await self.start_and_wait_for_the_request(c, manager)
                await c.post(f"{API}/approvals/{approval['id']}", json=self.decision(approval, "reject"))
                run = await manager.wait(run_id)
                self.assertEqual(run.status, "unresolved")
                self.assertNotIn(run_id, manager.executor.ran)  # nothing was executed
                detail = (await c.get(f"{API}/runs/{run_id}")).json()
                self.assertEqual(detail["execution"][0]["decision"], "rejected")

        asyncio.run(main())

    def test_an_unanswered_request_expires(self):
        manager, app = self.service(timeout=1.0)  # long enough to see the request on a slow machine

        async def main():
            async with self.client(app) as c:
                run_id, approval = await self.start_and_wait_for_the_request(c, manager)
                run = await manager.wait(run_id)
                self.assertEqual(run.status, "unresolved")
                late = await c.post(f"{API}/approvals/{approval['id']}", json=self.decision(approval))
                self.assertEqual(late.status_code, 410)
                self.assertEqual(manager.approvals[approval["id"]].status, "expired")

        asyncio.run(main())

    def test_cancelling_a_waiting_run(self):
        manager, app = self.service()

        async def main():
            async with self.client(app) as c:
                run_id, approval = await self.start_and_wait_for_the_request(c, manager)
                self.assertEqual((await c.post(f"{API}/runs/{run_id}/cancel")).status_code, 202)
                run = await manager.wait(run_id)
                self.assertEqual(run.status, "cancelled")
                self.assertEqual(manager.approvals[approval["id"]].status, "cancelled")
                self.assertEqual((await c.post(f"{API}/runs/{run_id}/cancel")).status_code, 409)

        asyncio.run(main())


class SeedMemoryTest(ServiceCase):
    """A fresh memory (a new Docker volume) starts from a memory learned earlier, and keeps its own outcomes."""

    def test_a_fresh_memory_starts_from_the_seed_and_keeps_what_it_verified_itself(self):
        seed, _ = build_memory(self.data, split="train")
        seed_dir = Path(self.tmp.name) / f"seed-{uuid.uuid4().hex[:6]}"
        seed.save(seed_dir)
        folder = str(Path(self.tmp.name) / f"memory-{uuid.uuid4().hex[:6]}")

        controller, incidents = build_local(self.data / "incidents.jsonl", memory=folder, seed_memory=str(seed_dir))
        manager = RunManager(controller, SimulatedExecutor(self.data, delay_s=0))
        app = create_app(manager, incidents)
        self.assertEqual(len(self.store(manager)), len(seed))
        self.assertTrue((Path(folder) / "store.json").exists())  # saved at once, not only after a run
        query = next(r.incident_id for r in incidents.values() if seed.similar(r, k=1, min_score=0.85))

        async def main():
            async with self.client(app) as c:
                self.assertEqual((await c.get(f"{API}/ready")).json()["memory"], len(seed))
                run_id = (await c.post(f"{API}/runs", json={"incident_id": query})).json()["id"]
                while manager.get(run_id).status not in TERMINAL:  # approve every stage it asks about
                    await until(lambda: manager.get(run_id).status in TERMINAL or
                                any(a.run_id == run_id and a.status == "pending" for a in manager.approvals.values()))
                    for a in (await c.get(f"{API}/approvals", params={"status": "pending"})).json():
                        await c.post(f"{API}/approvals/{a['id']}", json={
                            "decision": "approve", "operator": "ravindu", "comment": "", "stage_hash": a["stage_hash"]})
                    await asyncio.sleep(0.02)
                events = parse_sse((await c.get(f"{API}/runs/{run_id}/events")).text)
                found = [e["data"]["summary"]["similar_incidents"] for e in events
                         if e["event"] == "call_finished" and "similar_incidents" in e["data"].get("summary", {})]
                self.assertGreaterEqual(found[0], 1)  # the history agent recalled seeded incidents
                self.assertIn("remembered", [e["event"] for e in events])

        asyncio.run(main())
        after = {e.incident_id: e for e in self.store(manager).experiences}
        self.assertEqual(len(after), len(seed) + (query not in {e.incident_id for e in seed.experiences}))

        # restart with the same seed: nothing doubled, and the outcome verified here is not replaced
        again, _ = build_local(self.data / "incidents.jsonl", memory=folder, seed_memory=str(seed_dir))
        kept = {e.incident_id: e for e in again.orchestrator.link.history_agent.store.experiences}
        self.assertEqual(set(kept), set(after))
        self.assertEqual(kept[query].recorded_at, after[query].recorded_at)

    def test_a_seed_needs_a_memory_to_fill(self):
        with self.assertRaises(ValueError):
            build_local(self.data / "incidents.jsonl", seed_memory=str(Path(self.tmp.name) / "any"))


if __name__ == "__main__":
    unittest.main()

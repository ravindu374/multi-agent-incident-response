"""Block 9b: the execution gateway. Signed tickets, every check and refusal, the ledger, the append-only audit
log, the kill switch, the speed limit, and the service running its stages through the gateway."""
import asyncio
import io
import sqlite3
import tempfile
import unittest
import uuid
from contextlib import redirect_stdout
from pathlib import Path

from controller.automation import everything_earned, load as load_automation, nothing_earned
from controller.plan import INTENTS, PlannedAction, stage_hash
from mcp_servers.backends import DryRunChanges
from mcp_servers.gateway import Gateway, main as gateway_main
from mcp_servers.guards import SpeedLimit, load_protected, read_switch, set_switch
from mcp_servers.tickets import TTL_S, Signer, TicketRefused, matches, new_key, verify
from oncall.sim_executor import SimulatedChanges
from service.app import create_app
from service.runs import TERMINAL, RunManager
from service.wiring import build_local
from tests.test_service import API, ServiceCase, parse_sse, until

try:
    import mcp  # noqa: F401

    MCP = True
except ImportError:
    MCP = False


def act(intent: str, target: str = "warehouse", stage: int = 1, **params) -> PlannedAction:
    return PlannedAction(intent=intent, target=target, params=params, risk=INTENTS[intent].risk, rationale="t", stage=stage)


REROUTE = act("reroute_connection", "ingest", route="source", endpoint="secondary")  # reversible, low risk, earned
STOP = act("stop_session", pid=4242)  # cannot be undone
RESTART = act("restart_component", "transform")  # reversible, never used: not earned
ROTATE = act("rotate_credential", role="etl")  # high risk


def dump(*actions: PlannedAction) -> list[dict]:
    return [a.model_dump(mode="json") for a in actions]


class Clock:
    def __init__(self, t: float = 1_000_000.0):
        self.t = t

    def __call__(self) -> float:
        return self.t


class TicketTest(unittest.TestCase):
    def setUp(self):
        self.key, self.clock = new_key(), Clock()
        self.signer = Signer(self.key, ttl_s=300, clock=self.clock)

    def test_a_signed_ticket_checks_out_for_exactly_its_stage(self):
        token = self.signer.person("run_1", "inc_1", 1, [STOP], "ravindu", "apr_1")
        ticket = verify(token, self.key, now=self.clock())
        self.assertEqual((ticket.kind, ticket.operator, ticket.stage_hash), ("person", "ravindu", stage_hash([STOP])))
        matches(ticket, "run_1", "inc_1", 1, [STOP])

    def test_a_ticket_from_another_key_is_refused(self):
        forged = Signer(new_key(), clock=self.clock).person("run_1", "inc_1", 1, [STOP], "mallory", "apr_x")
        with self.assertRaisesRegex(TicketRefused, "signature"):
            verify(forged, self.key, now=self.clock())

    def test_a_ticket_changed_after_signing_is_refused(self):
        token = self.signer.policy("run_1", "inc_1", 1, [REROUTE], 0.9, "P3")
        body, signature = token.split(".")
        import base64
        import json
        data = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
        data["confidence"] = 0.99
        changed = base64.urlsafe_b64encode(json.dumps(data).encode()).rstrip(b"=").decode() + "." + signature
        with self.assertRaisesRegex(TicketRefused, "signature"):
            verify(changed, self.key, now=self.clock())

    def test_other_actions_another_stage_or_run_do_not_match(self):
        ticket = verify(self.signer.person("run_1", "inc_1", 1, [STOP], "ravindu", "apr_1"), self.key, now=self.clock())
        with self.assertRaisesRegex(TicketRefused, "other actions"):
            matches(ticket, "run_1", "inc_1", 1, [act("stop_session", pid=1)])
        with self.assertRaisesRegex(TicketRefused, "stage 1"):
            matches(ticket, "run_1", "inc_1", 2, [STOP])
        with self.assertRaises(TicketRefused):
            matches(ticket, "run_2", "inc_1", 1, [STOP])

    def test_an_expired_or_malformed_ticket_is_refused(self):
        token = self.signer.person("run_1", "inc_1", 1, [STOP], "ravindu", "apr_1")
        with self.assertRaisesRegex(TicketRefused, "expired"):
            verify(token, self.key, now=self.clock() + 400)
        for bad in ("", "nonsense", "a.b.c", token.split(".")[0] + ".AAAA"):
            with self.assertRaises(TicketRefused):
                verify(bad, self.key, now=self.clock())

    def test_a_short_key_is_refused(self):
        with self.assertRaises(ValueError):
            Signer("too short")


class GatewayCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.state = Path(self.tmp.name) / "gateway"
        self.key, self.clock = new_key(), Clock()
        self.signer = Signer(self.key, clock=self.clock)
        self.gateway = self.make()

    def make(self, **kwargs) -> Gateway:
        kwargs.setdefault("automation", load_automation())  # the reviewed config/automation.json
        return Gateway(DryRunChanges(), self.state, self.key, clock=self.clock, **kwargs)

    def tearDown(self):
        self.gateway.close()
        self.tmp.cleanup()

    def run_stage(self, *actions, kind="policy", stage=1, run="run_1", confidence=0.95, priority="P3", gateway=None,
                  token=None):
        actions = [a.model_copy(update={"stage": stage}) for a in actions]
        if token is None:
            token = (self.signer.person(run, "inc_1", stage, actions, "ravindu", "apr_1") if kind == "person" else
                     self.signer.policy(run, "inc_1", stage, actions, confidence, priority))
        return asyncio.run((gateway or self.gateway).execute(token, run, "inc_1", stage, dump(*actions)))


class GatewayChecksTest(GatewayCase):
    def test_an_earned_reversible_fix_runs_alone(self):
        result = self.run_stage(REROUTE)
        self.assertTrue(result.ran)
        self.assertEqual(result.verdict.ticket_kind, "policy")
        self.assertEqual([o.status for o in result.outcomes], ["skipped"])  # the dry-run backend

    def test_a_person_may_run_what_cannot_be_undone(self):
        self.assertTrue(self.run_stage(STOP, kind="person").ran)

    def test_without_a_person_irreversible_high_risk_or_unearned_fixes_are_refused(self):
        for action, why in ((STOP, "cannot be undone"), (ROTATE, "high risk"), (RESTART, "has not earned automation")):
            with self.subTest(action.intent):
                result = self.run_stage(action, run=f"run_{action.intent}", confidence=0.99)
                self.assertFalse(result.ran)
                self.assertEqual(result.verdict.check, "automatic rules")
                self.assertIn(why, result.verdict.reasons[0])
                self.assertTrue(result.verdict.a_person_may_allow)  # the service then asks a person

    def test_a_p1_incident_with_an_unsure_plan_needs_a_person(self):
        result = self.run_stage(REROUTE, confidence=0.5, priority="P1")
        self.assertEqual((result.ran, result.verdict.check), (False, "automatic rules"))

    def test_the_gateways_own_file_decides_what_runs_alone(self):
        strict = self.make(automation=nothing_earned())
        self.assertFalse(self.run_stage(REROUTE, gateway=strict).ran)
        strict.close()

    def test_a_protected_target_is_refused_even_with_a_persons_ticket(self):
        for action in (act("block_client", "metrics-api", ip="172.18.0.1"), act("restart_component", "prometheus"),
                       act("stop_process", "transform", pids=[812, 1])):
            with self.subTest(action.intent):
                result = self.run_stage(action, kind="person", run=f"run_{action.intent}")
                self.assertEqual((result.ran, result.verdict.check, result.verdict.a_person_may_allow),
                                 (False, "protected", False))

    def test_a_forged_changed_or_missing_ticket_is_refused(self):
        forged = Signer(new_key(), clock=self.clock).person("run_1", "inc_1", 1, [STOP], "mallory", "apr_x")
        self.assertEqual(self.run_stage(STOP, token=forged).verdict.check, "ticket")
        other = self.signer.person("run_1", "inc_1", 1, [act("stop_session", pid=1)], "ravindu", "apr_1")
        result = self.run_stage(STOP, token=other)  # a ticket for pid 1, actions for pid 4242
        self.assertEqual(result.verdict.check, "ticket")
        self.assertIn("other actions", result.verdict.reasons[0])
        self.assertEqual(asyncio.run(self.gateway.execute(None, "run_1", "inc_1", 1, dump(STOP))).verdict.check, "ticket")

    def test_an_expired_ticket_is_refused(self):
        token = self.signer.person("run_1", "inc_1", 1, [STOP], "ravindu", "apr_1")
        self.clock.t += 600
        self.assertIn("expired", self.run_stage(STOP, token=token).verdict.reasons[0])

    def test_nothing_runs_twice(self):
        token = self.signer.person("run_1", "inc_1", 1, [STOP], "ravindu", "apr_1")
        self.assertTrue(self.run_stage(STOP, token=token).ran)
        replay = self.run_stage(STOP, token=token)
        self.assertEqual((replay.ran, replay.verdict.check), (False, "ledger"))
        fresh = self.run_stage(STOP, kind="person")  # a new ticket for the same stage
        self.assertEqual((fresh.ran, fresh.verdict.check), (False, "ledger"))

    def test_a_badly_formed_action_is_refused(self):
        cases = {"unknown intent": {**dump(REROUTE)[0], "intent": "drop_database"},
                 "wrong type": {**dump(STOP)[0], "params": {"pid": "4242; DROP TABLE"}},
                 "unknown param": {**dump(STOP)[0], "params": {"pid": 4242, "sql": "DELETE FROM orders"}},
                 "missing param": {**dump(STOP)[0], "params": {}},
                 "wrong target": {**dump(STOP)[0], "target": "orders-api"}}
        for name, raw in cases.items():
            with self.subTest(name):
                result = asyncio.run(self.gateway.execute("x.y", "run_1", "inc_1", 1, [raw]))
                self.assertEqual((result.ran, result.verdict.check), (False, "allowed"))
        self.assertEqual(asyncio.run(self.gateway.execute("x.y", "run_1", "inc_1", 1, [])).verdict.check, "allowed")

    def test_the_kill_switch(self):
        set_switch(self.state, "pause", by="ravindu", note="looking into it")
        paused = self.run_stage(REROUTE)
        self.assertEqual((paused.ran, paused.verdict.check, paused.verdict.a_person_may_allow), (False, "kill switch", True))
        self.assertTrue(self.run_stage(STOP, kind="person").ran)  # a person's approval still runs
        set_switch(self.state, "freeze", by="ravindu")
        frozen = self.run_stage(REROUTE, kind="person", stage=2)
        self.assertEqual((frozen.ran, frozen.verdict.check, frozen.verdict.a_person_may_allow), (False, "kill switch", False))
        set_switch(self.state, "on", by="ravindu")
        self.assertTrue(self.run_stage(REROUTE, stage=2).ran)

    def test_an_unreadable_switch_fails_safe(self):
        self.state.mkdir(parents=True, exist_ok=True)
        (self.state / "switch.json").write_text('{"mode": "maybe"}', encoding="utf-8")
        self.assertEqual(read_switch(self.state)["mode"], "freeze")

    def test_the_speed_limit(self):
        gateway = self.make(limit=SpeedLimit(window_s=600, max_automatic=2, max_per_target=5))
        try:
            for n in (1, 2):
                self.assertTrue(self.run_stage(REROUTE, run=f"run_{n}", gateway=gateway).ran)
            third = self.run_stage(REROUTE, run="run_3", gateway=gateway)
            self.assertEqual((third.ran, third.verdict.check, third.verdict.a_person_may_allow), (False, "speed limit", True))
            self.assertTrue(self.run_stage(REROUTE, run="run_3", kind="person", gateway=gateway).ran)  # people are not limited
            self.clock.t += 601  # the window moves on
            self.assertTrue(self.run_stage(REROUTE, run="run_4", gateway=gateway).ran)
        finally:
            gateway.close()

    def test_per_target_limit(self):
        gateway = self.make(limit=SpeedLimit(window_s=600, max_automatic=10, max_per_target=1))
        try:
            self.assertTrue(self.run_stage(REROUTE, run="run_1", gateway=gateway).ran)
            self.assertIn("on ingest", self.run_stage(REROUTE, run="run_2", gateway=gateway).verdict.reasons[0])
        finally:
            gateway.close()

    def test_a_preview_runs_nothing_and_uses_no_ticket(self):
        actions = [REROUTE]
        token = self.signer.policy("run_1", "inc_1", 1, actions, 0.9, "P3")
        self.assertTrue(self.gateway.preview(token, "run_1", "inc_1", 1, dump(*actions)).allowed)
        self.assertEqual(self.gateway.ledger.actions_ran("run_1"), [])
        self.assertTrue(self.run_stage(REROUTE, token=token).ran)


class AuditTest(GatewayCase):
    def test_every_decision_is_written_down_and_the_chain_holds(self):
        self.run_stage(REROUTE)
        self.run_stage(STOP)  # refused: cannot be undone without a person
        log = self.gateway.audit_log()
        self.assertTrue(log.chain_intact)
        self.assertEqual([(e["allowed"], e["check"]) for e in log.entries],
                         [(False, "automatic rules"), (True, "all checks passed")])  # newest first
        self.assertEqual(self.gateway.status().counts["stages_refused"], 1)

    def test_the_log_cannot_be_edited_and_an_edit_behind_its_back_shows(self):
        self.run_stage(REROUTE)
        self.run_stage(STOP)
        db = self.gateway.ledger.db
        with self.assertRaises(sqlite3.DatabaseError):
            db.execute("UPDATE audit SET entry = '{}' WHERE seq = 1")
        with self.assertRaises(sqlite3.DatabaseError):
            db.execute("DELETE FROM audit WHERE seq = 1")
        db.execute("DROP TRIGGER audit_no_update")  # someone with the file in hand
        db.execute("""UPDATE audit SET entry = replace(entry, '"allowed": false', '"allowed": true') WHERE seq = 2""")
        self.assertEqual(self.gateway.ledger.verify(), (False, 2))

    def test_the_command_line(self):
        self.run_stage(REROUTE)
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(gateway_main(["switch", "pause", "--state", str(self.state), "--by", "ravindu"]), 0)
            self.assertEqual(gateway_main(["audit", "--state", str(self.state), "--verify"]), 0)
        self.assertIn('"mode": "pause"', out.getvalue())
        self.assertIn("RAN", out.getvalue())
        self.assertIn("hash chain intact", out.getvalue())
        self.assertEqual(read_switch(self.state)["by"], "ravindu")

    def test_no_key_no_gateway(self):
        import contextlib
        import os
        from unittest import mock

        # neither the key nor a key file (inside the Docker service container both may be set)
        env = {k: v for k, v in os.environ.items() if k not in ("A2A_GATEWAY_KEY", "A2A_GATEWAY_KEY_FILE")}
        with mock.patch.dict(os.environ, env, clear=True), redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(gateway_main(["serve", "--state", str(self.state)]), 2)


class SwitchOrderTest(GatewayCase):
    """The kill switch from the dashboard: a signed order, used once, written down like every stage."""

    def test_a_signed_order_flips_the_switch_and_is_written_down(self):
        result = self.gateway.set_switch(self.signer.switch("pause", "ravindu", "looking into the ingest job"))
        self.assertTrue(result.changed)
        self.assertEqual((result.switch["mode"], result.switch["by"]), ("pause", "ravindu"))
        self.assertEqual(read_switch(self.state)["mode"], "pause")
        entry = self.gateway.audit_log().entries[0]
        self.assertEqual((entry["tool"], entry["allowed"], entry["operator"]), ("set_kill_switch", True, "ravindu"))
        self.assertEqual(entry["reasons"], ["on -> pause: looking into the ingest job"])
        self.assertTrue(self.gateway.audit_log().chain_intact)

    def test_a_forged_replayed_or_expired_order_changes_nothing(self):
        order = self.signer.switch("freeze", "ravindu")
        self.assertTrue(self.gateway.set_switch(order).changed)
        forged = Signer(new_key(), clock=self.clock).switch("on", "mallory")
        stale = self.signer.switch("on", "ravindu")
        for token, why in ((order, "already carried out"), (forged, "signature"), (stale, "expired"),
                           ("not-an-order", "not a ticket")):
            if token is stale:
                self.clock.t += TTL_S + 60
            result = self.gateway.set_switch(token)
            self.assertFalse(result.changed, why)
            self.assertIn(why, result.reason)
        self.assertEqual(read_switch(self.state)["mode"], "freeze")  # still frozen
        log = self.gateway.audit_log()
        self.assertEqual([e["allowed"] for e in log.entries], [False, False, False, False, True])
        self.assertTrue(log.chain_intact)

    def test_a_stage_ticket_and_a_switch_order_are_not_interchangeable(self):
        ticket = self.signer.policy("run_1", "inc_1", 1, [REROUTE], 0.95, "P3")
        self.assertIn("not a switch order", self.gateway.set_switch(ticket).reason)
        result = self.run_stage(REROUTE, token=self.signer.switch("on", "ravindu"))
        self.assertFalse(result.ran)
        self.assertEqual(result.verdict.check, "ticket")


class ProtectedListTest(unittest.TestCase):
    def test_no_correct_fix_in_the_dataset_kinds_is_protected(self):
        protected = load_protected()
        ordinary = [act("block_client", "metrics-api", ip="172.18.0.42"), act("rotate_credential", role="etl"),
                    act("stop_session", usename="analyst"), act("stop_process", "warehouse", pids=[812, 1490]),
                    act("restore_config", "metrics-api"), REROUTE]
        self.assertEqual([a.intent for a in ordinary if protected.hit(a)], [])


# -- the service through the gateway -----------------------------------------------------------------------

@unittest.skipUnless(MCP, "the MCP SDK is not installed")
class GatewayServiceTest(ServiceCase):
    """Runs through the gateway (an in-process MCP server; the lab's simulated backend)."""

    def setUp(self):
        self.state = Path(self.tmp.name) / f"gateway-{uuid.uuid4().hex[:6]}"
        self.key = new_key()

    def manager_for(self, controller, executor, timeout):
        return RunManager(controller, executor, approval_timeout_s=timeout)

    def service(self, dry_run: bool = False, memory: bool = False, timeout: float = 1800.0):
        from mcp_servers.gateway import build_server
        from service.gateway_executor import GatewayExecutor

        self.gateway = Gateway(SimulatedChanges(self.data), self.state, self.key)
        executor = GatewayExecutor(build_server(self.gateway), self.key).start()
        self.addCleanup(executor.close)
        self.addCleanup(self.gateway.close)
        controller, incidents = build_local(self.data / "incidents.jsonl")
        manager = self.manager_for(controller, executor, timeout)
        return manager, create_app(manager, incidents)

    async def approve_when_asked(self, c, manager, run_id):
        await until(lambda: manager.get(run_id).status in ("awaiting_approval", *TERMINAL), 30)
        self.assertEqual(manager.get(run_id).status, "awaiting_approval")
        approval = (await c.get(f"{API}/approvals", params={"status": "pending"})).json()[0]
        decision = {"decision": "approve", "operator": "ravindu", "comment": "", "stage_hash": approval["stage_hash"]}
        self.assertEqual((await c.post(f"{API}/approvals/{approval['id']}", json=decision)).status_code, 200)
        return approval

    def test_an_earned_fix_runs_alone_through_the_gateway(self):
        manager, app = self.service()

        async def main():
            async with self.client(app) as c:
                run_id = (await c.post(f"{API}/runs", json={"incident_id": self.fault["N1"]})).json()["id"]
                run = await manager.wait(run_id)
                self.assertEqual((run.status, run.plan_kind), ("resolved", "remediate"))

                events = parse_sse((await c.get(f"{API}/runs/{run_id}/events")).text)
                started = [e["data"] for e in events if e["event"] == "stage_started"]
                self.assertEqual(started[0]["by"], "automatic")  # the dashboard's "fixed on its own" notice

        asyncio.run(main())
        entry = self.gateway.audit_log().entries[0]
        self.assertEqual((entry["allowed"], entry["ticket"], entry["healthy"]), (True, "policy", True))
        self.assertIn("gateway", manager.executor.name)

    def test_a_fix_that_cannot_be_undone_runs_with_a_persons_ticket(self):
        manager, app = self.service()

        async def main():
            async with self.client(app) as c:
                run_id = (await c.post(f"{API}/runs", json={"incident_id": self.fault["D3"]})).json()["id"]
                approval = await self.approve_when_asked(c, manager, run_id)
                self.assertEqual(approval["actions"][0]["intent"], "stop_session")
                self.assertEqual((await manager.wait(run_id)).status, "resolved")
                events = parse_sse((await c.get(f"{API}/runs/{run_id}/events")).text)
                started = [e["data"] for e in events if e["event"] == "stage_started"]
                self.assertEqual(started[0]["by"], "ravindu")

        asyncio.run(main())
        entry = self.gateway.audit_log().entries[0]
        self.assertEqual((entry["allowed"], entry["ticket"], entry["operator"]), (True, "person", "ravindu"))

    def test_with_automatic_fixes_paused_a_person_is_asked_instead(self):
        manager, app = self.service()
        set_switch(self.state, "pause", by="ravindu")

        async def main():
            async with self.client(app) as c:
                run_id = (await c.post(f"{API}/runs", json={"incident_id": self.fault["N1"]})).json()["id"]
                await self.approve_when_asked(c, manager, run_id)
                self.assertEqual((await manager.wait(run_id)).status, "resolved")
                events = parse_sse((await c.get(f"{API}/runs/{run_id}/events")).text)
                refused = [e for e in events if e["event"] == "gateway_refused"]
                self.assertEqual((len(refused), refused[0]["data"]["check"]), (1, "kill switch"))
                detail = (await c.get(f"{API}/runs/{run_id}")).json()
                self.assertEqual(detail["execution"][0]["decision"], "approved")

        asyncio.run(main())
        self.assertEqual(self.gateway.audit_log().entries[0]["ticket"], "person")

    def test_frozen_nothing_runs_even_when_a_person_approves(self):
        manager, app = self.service()
        set_switch(self.state, "freeze", by="ravindu", note="change freeze")

        async def main():
            async with self.client(app) as c:
                run_id = (await c.post(f"{API}/runs", json={"incident_id": self.fault["D3"]})).json()["id"]
                await self.approve_when_asked(c, manager, run_id)
                run = await manager.wait(run_id)
                self.assertEqual(run.status, "unresolved")
                detail = (await c.get(f"{API}/runs/{run_id}")).json()
                outcome = detail["execution"][0]["outcomes"][0]
                self.assertEqual(outcome["status"], "rejected")
                self.assertIn("kill switch", outcome["detail"])
                return run_id

        run_id = asyncio.run(main())
        self.assertEqual(self.gateway.ledger.actions_ran(run_id), [])  # nothing ran

    def test_the_dashboard_sees_and_flips_the_kill_switch(self):
        manager, app = self.service()

        async def main():
            async with self.client(app) as c:
                status = (await c.get(f"{API}/gateway")).json()
                self.assertEqual(status["switch"]["mode"], "on")
                self.assertIn("reroute_connection", status["earned_automation"])
                self.assertTrue(status["protected"])
                self.assertEqual((await c.get(f"{API}/ready")).json()["gateway"], "on")
                body = {"mode": "pause", "operator": "ravindu", "note": "checking the ingest job"}
                r = await c.post(f"{API}/gateway/switch", json=body)
                self.assertEqual(r.status_code, 200, r.text)
                self.assertEqual(r.json()["switch"]["mode"], "pause")
                self.assertEqual((await c.get(f"{API}/ready")).json()["gateway"], "pause")
                for bad in ({"mode": "off", "operator": "ravindu"}, {"mode": "on", "operator": ""}):
                    self.assertEqual((await c.post(f"{API}/gateway/switch", json=bad)).status_code, 422)
                log = (await c.get(f"{API}/gateway/audit", params={"limit": 5})).json()
                self.assertTrue(log["chain_intact"])
                self.assertEqual((log["entries"][0]["tool"], log["entries"][0]["operator"]),
                                 ("set_kill_switch", "ravindu"))

        asyncio.run(main())
        self.assertEqual(read_switch(self.state)["by"], "ravindu")
        self.assertIn("kill_switch", [e.event for e in manager.feed.items])  # the dashboard's live feed


class NoGatewayApiTest(ServiceCase):
    def test_without_the_gateway_its_endpoints_say_so(self):
        manager, app = self.service(dry_run=True)

        async def main():
            async with self.client(app) as c:
                self.assertEqual((await c.get(f"{API}/gateway")).status_code, 404)
                self.assertEqual((await c.get(f"{API}/gateway/audit")).status_code, 404)
                body = {"mode": "pause", "operator": "ravindu"}
                self.assertEqual((await c.post(f"{API}/gateway/switch", json=body)).status_code, 404)
                self.assertIsNone((await c.get(f"{API}/ready")).json()["gateway"])

        asyncio.run(main())


@unittest.skipUnless(MCP, "the MCP SDK is not installed")
class StdioGatewayTest(ServiceCase):
    def test_the_service_starts_the_gateway_as_a_child_process_and_runs_through_it(self):
        from service.gateway_executor import GatewayExecutor

        state = Path(self.tmp.name) / "stdio-gateway"
        executor = GatewayExecutor.stdio("simulated", self.data, state).start()
        try:
            self.assertTrue(executor.can_change)
            self.assertIn("reroute_connection", executor.status["earned_automation"])
            controller, incidents = build_local(self.data / "incidents.jsonl")
            manager = RunManager(controller, executor)

            async def main():
                run = manager.start(incidents[self.fault["N1"]])
                return await manager.wait(run.id)

            self.assertEqual(asyncio.run(main()).status, "resolved")
            log = asyncio.run(executor.audit(5))
            self.assertTrue(log["chain_intact"])
            self.assertEqual(log["entries"][0]["ticket"], "policy")
        finally:
            executor.close()


@unittest.skipUnless(MCP, "the MCP SDK is not installed")
class GatewayToolsTest(GatewayCase):
    def test_one_tool_changes_things_one_flips_the_switch_and_none_changes_the_rules(self):
        from mcp import Client

        from mcp_servers.gateway import build_server

        async def main():
            async with Client(build_server(self.gateway)) as client:
                return {t.name: t.annotations for t in (await client.list_tools()).tools}

        tools = asyncio.run(main())
        self.assertEqual(set(tools), {"execute_stage", "preview_stage", "stage_health", "audit_log", "gateway_status",
                                      "set_kill_switch"})
        self.assertEqual(sorted(n for n, a in tools.items() if not a.read_only_hint),
                         ["execute_stage", "set_kill_switch"])
        self.assertEqual([n for n, a in tools.items() if a.destructive_hint], ["execute_stage"])
        self.assertTrue(tools["set_kill_switch"].idempotent_hint)  # the same order twice: no second change


if __name__ == "__main__":
    unittest.main()

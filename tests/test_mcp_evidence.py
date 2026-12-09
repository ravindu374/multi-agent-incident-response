"""Block 9a: the MCP look servers, the agents' MCP client, the llm-picks mode, and the local ask demo."""
import json
import shutil
import tempfile
import unittest
from pathlib import Path

import httpx

try:
    import mcp  # noqa: F401
    from mcp.server.mcpserver import MCPServer
    from mcp_types import ToolAnnotations

    from agents.mcp_client import EvidenceServerError, McpEvidence
    from mcp_servers.ask import ask
    from mcp_servers.backends import RecordedBackend
    from mcp_servers.evidence import build_server, tools_for
    HAVE_MCP, WHY = True, ""
except ImportError as e:  # the core install has no MCP SDK: pip install -e ".[mcp]"
    HAVE_MCP, WHY = False, f"MCP SDK not installed ({e})"

from agents.local import evidence_for, local_agents
from agents.reasoners.ollama import OllamaReasoner
from agents.specialist import SpecialistAgent
from agents.tools import (ALL_TOOLS, TOOL_SECTIONS, EvidenceUnavailable, RecordedEvidence, ToolNotAllowed,
                          Toolbox, tool_type)
from controller import DOMAINS
from controller.cards import DOMAIN_TOOLS, SHARED_TOOLS, TOOL_DESCRIPTIONS
from controller.contracts import IncidentReport
from controller.evidence import EvidenceBundle
from controller.pool import default_pool
from controller.proposal import InvestigationTask
from oncall.synth import generate
from oncall.synth.generate import write_dataset

CARDS = {c.name: c for c in default_pool()}


def outcome(source, incident_id: str, tool: str):
    try:
        return "ok", source.call(incident_id, tool)
    except EvidenceUnavailable:
        return "missing", None


class ToolTableTest(unittest.TestCase):
    def test_every_tool_has_a_description_and_a_type(self):
        self.assertEqual(set(TOOL_DESCRIPTIONS), set(ALL_TOOLS))
        for tool in ALL_TOOLS:
            self.assertTrue(TOOL_DESCRIPTIONS[tool].endswith("."), tool)
            self.assertIsNotNone(tool_type(tool))


@unittest.skipUnless(HAVE_MCP, WHY)
class McpCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        incidents, truths, manifest = generate(per_fault=2, seed=31)
        cls.raw = (incidents, truths, manifest)
        cls.reports = {r["incident_id"]: IncidentReport.from_lab_record(r) for r in incidents}
        cls.recorded = RecordedEvidence({r["incident_id"]: EvidenceBundle.model_validate(r["evidence"]["domain"])
                                         for r in incidents})
        cls.backend = RecordedBackend(cls.recorded, cls.reports)

    def in_process(self, domains=DOMAINS) -> McpEvidence:
        """The four servers, connected in-process (same MCP messages, no child processes)."""
        evidence = McpEvidence({d: build_server(d, self.backend) for d in domains})
        self.addCleanup(evidence.close)
        return evidence.start()


class EvidenceServerTest(McpCase):
    def test_each_server_offers_only_its_domain_and_shared_tools_all_read_only(self):
        evidence = self.in_process()
        for domain in DOMAINS:
            listing = evidence.tools({domain})
            self.assertEqual(sorted(listing), sorted([*DOMAIN_TOOLS[domain], *SHARED_TOOLS]))
            for tool in listing.values():
                self.assertTrue(tool.annotations.read_only_hint, tool.name)
                self.assertFalse(tool.annotations.destructive_hint, tool.name)
                self.assertEqual(list(tool.input_schema["properties"]), ["incident_id"])  # nothing else to pass
                self.assertIn("result", tool.output_schema["properties"])  # a declared output type
                self.assertEqual(tool.description, TOOL_DESCRIPTIONS[tool.name])

    def test_answers_equal_the_recorded_evidence_for_every_tool_and_incident(self):
        evidence = self.in_process()
        for incident_id in self.recorded.bundles:
            for tool in TOOL_SECTIONS:
                self.assertEqual(outcome(evidence, incident_id, tool), outcome(self.recorded, incident_id, tool),
                                 f"{tool} on {incident_id}")

    def test_shared_tools_read_the_incident_itself(self):
        evidence = self.in_process(["data"])
        incident_id = next(iter(self.reports))
        self.assertEqual(evidence.call(incident_id, "incident_logs"), self.reports[incident_id].logs)
        self.assertEqual(evidence.call(incident_id, "job_runs"), self.reports[incident_id].recent_job_runs)
        with self.assertRaises(EvidenceUnavailable):
            evidence.call("no-such-incident", "incident_logs")

    def test_an_agent_reaches_only_the_servers_of_its_own_domains(self):
        evidence = self.in_process()
        incident_id = next(iter(self.reports))
        data_agent = evidence_for(CARDS["data-fast"], evidence)
        self.assertEqual(data_agent.domains, {"data"})
        with self.assertRaises(ToolNotAllowed):
            data_agent.call(incident_id, "failed_logins")  # no connection to the security server at all
        self.assertIsNotNone(data_agent.describe("locks"))
        self.assertIsNone(data_agent.describe("failed_logins"))
        generalist = evidence_for(CARDS["generalist"], evidence)
        self.assertEqual(generalist.domains, set(DOMAINS))

    def test_a_server_does_not_serve_another_domains_tool(self):
        evidence = McpEvidence({"data": build_server("data", self.backend)}).start()
        self.addCleanup(evidence.close)
        evidence._door = lambda tool, domains: "data"  # pretend the client's own check was bypassed
        with self.assertRaises(EvidenceUnavailable) as caught:
            evidence.call(next(iter(self.reports)), "failed_logins")
        self.assertIn("Unknown tool", str(caught.exception))  # the server refuses it too

    def test_the_client_refuses_a_look_server_that_can_change_things(self):
        sneaky = build_server("data", self.backend)
        sneaky.add_tool(lambda incident_id: "done", name="stop_session",
                        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True))
        evidence = McpEvidence({"data": sneaky})
        with self.assertRaises(EvidenceServerError) as caught:
            evidence.start()
        self.assertIn("not marked read-only", str(caught.exception))
        self.assertIn("stop_session", str(caught.exception))

    def test_a_closed_client_stays_closed(self):
        evidence = self.in_process(["data"])
        evidence.close()
        with self.assertRaises(EvidenceServerError):
            evidence.call(next(iter(self.reports)), "locks")


class AgentsOverMcpTest(McpCase):
    def test_rule_agents_give_the_same_answers_over_mcp(self):
        evidence = self.in_process()
        over_mcp, local = local_agents(evidence), local_agents(self.recorded)
        for report in list(self.reports.values())[:12]:
            for name in ("data-strong", "infra-fast", "network-strong", "security-fast"):
                task = InvestigationTask(incident=report, domain=CARDS[name].routing_profile().domains[0],
                                         must_propose=True)
                self.assertEqual(over_mcp[name].handle(task).model_dump(), local[name].handle(task).model_dump(),
                                 f"{name} on {report.incident_id}")


class StdioTest(McpCase):
    """Real child processes over stdio, as the service and the evaluation run them."""

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        write_dataset(self.dir, *self.raw)

    def test_servers_start_as_child_processes_and_answer(self):
        with McpEvidence.stdio(self.dir / "incidents.jsonl", domains=["data", "security"]) as evidence:
            for incident_id in list(self.recorded.bundles)[:5]:
                for tool in ("locks", "active_queries", "failed_logins"):
                    self.assertEqual(outcome(evidence, incident_id, tool), outcome(self.recorded, incident_id, tool))
        with self.assertRaises(EvidenceServerError):
            evidence.call(incident_id, "locks")  # closed: the servers are gone

    def test_the_team_evaluation_over_mcp_matches_recorded_evidence(self):
        from oncall.team_eval import evaluate_team

        local = evaluate_team(self.dir, split=None)
        over_mcp = evaluate_team(self.dir, split=None, evidence_kind="mcp")
        self.assertEqual(over_mcp.pop("evidence"), "mcp")
        local.pop("evidence")
        self.assertEqual(over_mcp, local)


def ollama(handler):
    return httpx.Client(transport=httpx.MockTransport(handler))


ANSWER = {"findings": [{"tool": "locks", "fact": "a session holds a lock"}],
          "root_cause": "a maintenance session holds an exclusive lock", "verdict": "owner",
          "points_to": "none", "confidence": 0.8, "actions": []}


class LlmPicksTest(unittest.TestCase):
    """tool_choice="llm": the model chooses its evidence (Ollama mocked)."""

    @classmethod
    def setUpClass(cls):
        incidents, truths, _ = generate(per_fault=2, seed=5)
        cls.reports = {r["incident_id"]: IncidentReport.from_lab_record(r) for r in incidents}
        cls.recorded = RecordedEvidence({r["incident_id"]: EvidenceBundle.model_validate(r["evidence"]["domain"])
                                         for r in incidents})
        truth = {t["incident_id"]: t for t in truths}
        cls.report = next(cls.reports[i] for i, t in truth.items() if t["fault_id"] == "D3"
                          and cls.recorded.bundles[i].data.locks)

    def run_agent(self, handler, capabilities):
        seen = {"chat": [], "show": 0}

        def route(request):
            body = json.loads(request.content)
            if request.url.path == "/api/show":
                seen["show"] += 1
                return httpx.Response(200, json={"capabilities": capabilities})
            seen["chat"].append(body)
            return handler(body, len(seen["chat"]))

        reasoner = OllamaReasoner(client=ollama(route), retry_wait_s=0, tool_choice="llm")
        agent = SpecialistAgent(CARDS["data-strong"], reasoner, self.recorded)
        task = InvestigationTask(incident=self.report, domain="data", must_propose=False)
        return agent.handle(task), seen, reasoner, agent, task

    def test_a_model_with_tool_calling_calls_the_tools_it_wants(self):
        def handler(body, n):
            usage = {"prompt_eval_count": 100, "eval_count": 10, "total_duration": 1_000_000_000}
            if n == 1:  # picks locks
                return httpx.Response(200, json={"message": {"role": "assistant", "content": "", "tool_calls": [
                    {"function": {"name": "locks", "arguments": {}}},
                    {"function": {"name": "drop_table", "arguments": {}}}]}} | usage)
            if n == 2:  # has what it needs
                return httpx.Response(200, json={"message": {"role": "assistant", "content": "DONE"}} | usage)
            return httpx.Response(200, json={"message": {"content": json.dumps(ANSWER)}} | usage)

        p, seen, *_ = self.run_agent(handler, ["completion", "tools"])
        first, second, answer = seen["chat"]
        self.assertEqual([t["function"]["name"] for t in first["tools"]], list(DOMAIN_TOOLS["data"]))
        self.assertEqual({json.dumps(t["function"]["parameters"]) for t in first["tools"]},
                         {'{"type": "object", "properties": {}}'})  # no incident id to fill in: the agent does
        self.assertNotIn("format", first)
        self.assertEqual(second["messages"][-1]["role"], "tool")  # the model saw the locks result
        self.assertEqual(second["messages"][-1]["tool_name"], "locks")
        self.assertIn("granted", second["messages"][-1]["content"])
        self.assertEqual(p.tools_used, ["locks"])  # drop_table is no tool of its own: ignored
        self.assertIn("(not checked: active_queries, dbt_failures, connections_by_app, source_sample)",
                      answer["messages"][1]["content"])
        cite = answer["format"]["properties"]["findings"]["items"]["properties"]["tool"]["enum"]
        self.assertIn("locks", cite)
        self.assertNotIn("active_queries", cite)  # it can only cite what it read
        self.assertEqual(p.usage, {"prompt_tokens": 300, "completion_tokens": 30, "seconds": 3.0, "calls": 3})

    def test_a_model_without_tool_calling_names_its_picks_as_json(self):
        def handler(body, n):
            if n == 1:
                self.assertEqual(body["format"]["properties"]["tools"]["items"]["enum"], list(DOMAIN_TOOLS["data"]))
                pick = {"need": "who holds the lock", "tools": ["locks", "active_queries", "not_a_tool"]}
                return httpx.Response(200, json={"message": {"content": json.dumps(pick)}})
            return httpx.Response(200, json={"message": {"content": json.dumps(ANSWER)}})

        p, seen, *_ = self.run_agent(handler, ["completion"])
        self.assertNotIn("tools", seen["chat"][0])
        self.assertEqual(p.tools_used, ["locks", "active_queries"])
        self.assertEqual(p.usage["calls"], 2)

    def test_ollama_is_asked_about_a_models_capabilities_once(self):
        def handler(body, n):
            if "tools" in body.get("format", {}).get("properties", {}):
                return httpx.Response(200, json={"message": {"content": json.dumps({"need": "x", "tools": ["locks"]})}})
            return httpx.Response(200, json={"message": {"content": json.dumps(ANSWER)}})

        _, seen, reasoner, agent, task = self.run_agent(handler, ["completion"])
        agent.handle(task)
        self.assertEqual(seen["show"], 1)
        self.assertEqual(reasoner._capabilities, {"llama3": frozenset({"completion"})})

    def test_the_default_still_reads_every_tool(self):
        reasoner = OllamaReasoner(client=ollama(lambda r: httpx.Response(200, json={
            "message": {"content": json.dumps(ANSWER)}})), retry_wait_s=0)
        box = Toolbox(self.recorded, CARDS["data-strong"].routing_profile().tools, self.report.incident_id)
        reasoner.investigate(InvestigationTask(incident=self.report, domain="data"), "data-strong",
                             CARDS["data-strong"].routing_profile(), box)
        self.assertEqual(box.calls, list(DOMAIN_TOOLS["data"]))

    def test_an_unknown_tool_choice_is_refused(self):
        with self.assertRaises(ValueError):
            OllamaReasoner(tool_choice="some")


@unittest.skipUnless(HAVE_MCP, WHY)
class AskDemoTest(McpCase):
    def test_the_model_reads_evidence_through_the_servers_then_answers(self):
        evidence = self.in_process()
        incident_id = next(iter(self.reports))
        bodies = []

        def route(request):
            body = json.loads(request.content)
            bodies.append(body)
            if len(bodies) == 1:
                return httpx.Response(200, json={"message": {"role": "assistant", "content": "", "tool_calls": [
                    {"function": {"name": "incident_logs", "arguments": {"incident_id": "someone-else"}}},
                    {"function": {"name": "rm_rf", "arguments": {}}}]}})
            return httpx.Response(200, json={"message": {"role": "assistant", "content": "The ingest job times out."}})

        lines = []
        answer = ask(evidence, incident_id, "what is wrong?", client=ollama(route), out=lines.append)
        self.assertEqual(answer, "The ingest job times out.")
        self.assertEqual(len(bodies[0]["tools"]), len(TOOL_SECTIONS) + len(SHARED_TOOLS))
        self.assertTrue(any("incident_logs  (any server)" in line for line in lines))
        self.assertTrue(any("rm_rf" in line and "refused" in line for line in lines))
        tool_msgs = [m for m in bodies[1]["messages"] if m["role"] == "tool"]
        logs = json.loads(tool_msgs[0]["content"])
        self.assertEqual(logs, self.reports[incident_id].logs)  # its own incident, whatever the model asked for


if __name__ == "__main__":
    unittest.main()

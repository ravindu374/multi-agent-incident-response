"""Block 9c: MCP over HTTP, as the Docker containers talk: a real server on a local port, a token on every
request, /healthz open for Docker's health check, the evidence container and the gateway container."""
import asyncio
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import uuid
from pathlib import Path

import httpx

try:
    import mcp  # noqa: F401
    import uvicorn

    from agents.mcp_client import EvidenceServerError, McpEvidence
    from mcp_servers.evidence import build_server as evidence_server
    from mcp_servers.gateway import Gateway, build_server as gateway_server
    from mcp_servers.http import build_app
    from service.gateway_executor import GatewayError, GatewayExecutor
    HAVE_MCP, WHY = True, ""
except ImportError as e:  # the core install has no MCP SDK: pip install -e ".[mcp]"
    HAVE_MCP, WHY = False, f"MCP SDK not installed ({e})"

from agents.tools import TOOL_SECTIONS
from mcp_servers.http import BearerToken, MissingSecret, secret_from_env  # standard library only
from controller import DOMAINS
from mcp_servers.tickets import new_key
from oncall.sim_executor import SimulatedChanges
from service.runs import RunManager
from service.wiring import build_local
from tests.test_mcp_evidence import McpCase, outcome
from tests.test_service import ServiceCase

TOKEN = "test-token-" + uuid.uuid4().hex
INITIALIZE = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
              "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                         "clientInfo": {"name": "probe", "version": "0"}}}
MCP_HEADERS = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}


class Served:
    """An ASGI app on a free local port in a background thread: a real HTTP server, as in Docker."""

    def __init__(self, app):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            self.port = s.getsockname()[1]
        self.server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=self.port, log_level="warning"))
        self.thread = threading.Thread(target=self.server.run, daemon=True)
        self.url = f"http://127.0.0.1:{self.port}"

    def start(self) -> "Served":
        self.thread.start()
        deadline = time.monotonic() + 20
        while not self.server.started:
            if time.monotonic() > deadline or not self.thread.is_alive():
                raise RuntimeError("the test server did not start")
            time.sleep(0.05)
        return self

    def stop(self) -> None:
        self.server.should_exit = True
        self.thread.join(15)


class SecretsTest(unittest.TestCase):
    def test_a_secret_comes_from_the_variable_or_the_file_it_names(self):
        from unittest import mock

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "token"
            path.write_text("from-the-file-0123456789\n", encoding="utf-8")
            with mock.patch.dict(os.environ, {"A2A_TEST_SECRET_FILE": str(path)}, clear=False):
                self.assertEqual(secret_from_env("A2A_TEST_SECRET"), "from-the-file-0123456789")
            with mock.patch.dict(os.environ, {"A2A_TEST_SECRET": "in-the-variable"}, clear=False):
                self.assertEqual(secret_from_env("A2A_TEST_SECRET"), "in-the-variable")
            self.assertIsNone(secret_from_env("A2A_TEST_SECRET", required=False))
            with self.assertRaises(MissingSecret):
                secret_from_env("A2A_TEST_SECRET")

    def test_an_unreadable_secret_file_says_what_to_do(self):
        from unittest import mock

        with tempfile.TemporaryDirectory() as tmp:  # Docker mounts an empty folder when the file was never made
            folder = Path(tmp) / "evidence_token"
            folder.mkdir()
            for path in (folder, Path(tmp) / "missing"):
                with mock.patch.dict(os.environ, {"A2A_TEST_SECRET_FILE": str(path)}, clear=False):
                    with self.assertRaises(MissingSecret) as caught:
                        secret_from_env("A2A_TEST_SECRET")
                    self.assertIn("make_secrets.py", str(caught.exception))

    def test_make_secrets_keeps_files_and_replaces_dockers_empty_folders(self):
        script = Path(__file__).resolve().parent.parent / "docker" / "make_secrets.py"

        def make(folder: Path) -> subprocess.CompletedProcess:
            return subprocess.run([sys.executable, str(script), "--dir", str(folder)], capture_output=True, text=True)

        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "secrets"
            self.assertEqual(make(folder).returncode, 0)
            key = (folder / "gateway_key").read_text(encoding="utf-8")
            self.assertGreaterEqual(len(key.strip()), 32)
            (folder / "evidence_token").unlink()
            (folder / "evidence_token").mkdir()  # what `docker compose up` leaves before the secrets exist
            self.assertEqual(make(folder).returncode, 0)
            self.assertTrue((folder / "evidence_token").is_file())
            self.assertEqual((folder / "gateway_key").read_text(encoding="utf-8"), key)  # never overwritten
            (folder / "gateway_token").unlink()
            (folder / "gateway_token").mkdir()
            (folder / "gateway_token" / "something").write_text("x", encoding="utf-8")
            self.assertEqual(make(folder).returncode, 1)  # a folder with files in it is not touched

    def test_a_short_token_is_refused(self):
        with self.assertRaises(ValueError):
            BearerToken(None, "short")


@unittest.skipUnless(HAVE_MCP, WHY)
class EvidenceOverHttpTest(McpCase):
    """The evidence container: all four look servers in one process, each at /mcp/<domain>."""

    def setUp(self):
        app = build_app({f"/mcp/{d}": evidence_server(d, self.backend) for d in DOMAINS}, TOKEN)
        self.served = Served(app).start()
        self.addCleanup(self.served.stop)

    def test_only_the_health_check_is_open_without_the_token(self):
        with httpx.Client(base_url=self.served.url, timeout=10) as c:
            self.assertEqual(c.get("/healthz").text, "ok")
            for auth in (None, "Bearer wrong-token-wrong-token", TOKEN, f"Basic {TOKEN}"):
                headers = {**MCP_HEADERS, **({"Authorization": auth} if auth else {})}
                r = c.post("/mcp/data", json=INITIALIZE, headers=headers)
                self.assertEqual(r.status_code, 401, auth)
            r = c.post("/mcp/data", json=INITIALIZE, headers={**MCP_HEADERS, "Authorization": f"Bearer {TOKEN}"})
            self.assertEqual(r.status_code, 200, r.text)

    def test_a_request_for_another_host_name_is_refused(self):
        # DNS rebinding: a web page cannot point a name it controls at this server and talk to it
        with httpx.Client(base_url=self.served.url, timeout=10) as c:
            r = c.post("/mcp/data", json=INITIALIZE,
                       headers={**MCP_HEADERS, "Authorization": f"Bearer {TOKEN}", "Host": "evil.example"})
            self.assertIn(r.status_code, (400, 403, 421))

    def test_the_agents_read_the_same_evidence_over_http(self):
        evidence = McpEvidence.http(f"{self.served.url}/mcp", TOKEN).start()
        self.addCleanup(evidence.close)
        for incident_id in list(self.recorded.bundles)[:4]:
            for tool in TOOL_SECTIONS:
                self.assertEqual(outcome(evidence, incident_id, tool), outcome(self.recorded, incident_id, tool),
                                 f"{tool} on {incident_id}")

    def test_without_the_token_the_agents_cannot_connect(self):
        evidence = McpEvidence.http(f"{self.served.url}/mcp", "wrong-token-wrong-token", domains=["data"])
        self.addCleanup(evidence.close)
        with self.assertRaises(EvidenceServerError):
            evidence.start()


@unittest.skipUnless(HAVE_MCP, WHY)
class GatewayOverHttpTest(ServiceCase):
    """The gateway container: the service holds the key and signs; the gateway checks, runs and writes down."""

    def setUp(self):
        self.key = new_key()
        self.gateway = Gateway(SimulatedChanges(self.data), Path(self.tmp.name) / f"gw-{uuid.uuid4().hex[:6]}",
                               self.key)
        self.addCleanup(self.gateway.close)
        self.served = Served(build_app({"/mcp": gateway_server(self.gateway)}, TOKEN)).start()
        self.addCleanup(self.served.stop)

    def executor(self, token: str = TOKEN, key: str | None = None) -> GatewayExecutor:
        executor = GatewayExecutor.http(f"{self.served.url}/mcp", token, key or self.key, start_timeout_s=20)
        self.addCleanup(executor.close)
        return executor

    def test_the_service_runs_a_fix_and_flips_the_switch_through_the_container(self):
        executor = self.executor().start()
        self.assertTrue(executor.can_change)
        controller, incidents = build_local(self.data / "incidents.jsonl")
        manager = RunManager(controller, executor)

        async def main():
            run = manager.start(incidents[self.fault["N1"]])
            return await manager.wait(run.id)

        self.assertEqual(asyncio.run(main()).status, "resolved")
        result = asyncio.run(executor.set_switch("pause", "ravindu", "checking"))
        self.assertTrue(result["changed"])
        self.assertEqual(executor.status["switch"]["mode"], "pause")
        log = asyncio.run(executor.audit(5))
        self.assertTrue(log["chain_intact"])
        self.assertEqual([e.get("tool") for e in log["entries"][:2]], ["set_kill_switch", "execute_stage"])
        self.assertEqual(log["entries"][1]["ticket"], "policy")

    def test_without_the_token_the_service_cannot_reach_the_gateway(self):
        with self.assertRaises(GatewayError):
            self.executor(token="wrong-token-wrong-token").start()

    def test_orders_signed_with_another_key_change_nothing(self):
        executor = self.executor(key=new_key()).start()  # reaches the gateway, but its signatures are wrong
        result = asyncio.run(executor.set_switch("freeze", "mallory"))
        self.assertFalse(result["changed"])
        self.assertIn("signature", result["reason"])
        self.assertEqual(executor.status["switch"]["mode"], "on")


if __name__ == "__main__":
    unittest.main()

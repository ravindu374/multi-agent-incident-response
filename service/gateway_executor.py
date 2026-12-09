"""Block 9b - The executor that hands every stage to the MCP execution gateway (mcp_servers/gateway.py).

It holds the key that signs tickets, and turns each stage's Grant into one: a person's approval becomes a
"person" ticket (their name, the approval id), an automatic stage a "policy" ticket (the plan's confidence
and the incident's priority, which the gateway checks against its own rules). The gateway decides; this
executor only carries the stage there and reports the answer. A refusal raises StageRefused, and the run
manager then asks a person (when a person's yes is all that is missing) or records the stage as rejected.

On the laptop the gateway runs as a child process over stdio: no port, nothing else can reach it. The key is
made here (or read from A2A_GATEWAY_KEY) and handed to the child in its environment, never on its command
line. In Docker (Block 9c, GatewayExecutor.http) it is its own container on an internal network, reached
over HTTP with a token; both containers read the same key from a Docker secret. set_switch() sends the
dashboard's kill-switch choice as an order signed with that key.
The agents never see this executor or the gateway: they only look (agents/mcp_client.py).
"""
from __future__ import annotations

import asyncio
import atexit
import sys
import threading
from pathlib import Path
from typing import Any

from agents.mcp_client import BackgroundLoop, HttpTarget, client_target, require_mcp
from mcp_servers.tickets import KEY_ENV, Signer, key_from_env, new_key

from .runs import Grant, StageRefused

PROJECT_ROOT = Path(__file__).resolve().parent.parent


class GatewayError(ConnectionError):
    """The gateway could not be reached or did not answer: the stage's outcome is unknown, the run fails."""


class GatewayExecutor:
    def __init__(self, target: Any, key: str, timeout_s: float = 60.0, start_timeout_s: float = 60.0):
        """target: what mcp.Client connects to (StdioServerParameters, or an MCPServer object in tests)."""
        self.target, self.signer = target, Signer(key)
        self.timeout_s, self.start_timeout_s = timeout_s, start_timeout_s
        self.status: dict[str, Any] = {}
        self._loop: BackgroundLoop | None = None
        self._client = None
        self._closing: asyncio.Event | None = None
        self._holder: asyncio.Future | None = None
        self._lock = threading.Lock()
        self._health: dict[str, bool | None] = {}  # run id -> health reported with its last stage

    @classmethod
    def stdio(cls, backend: str = "dryrun", data: Path | None = None, state: Path = Path("state/gateway"),
              key: str | None = None, python: str | None = None, extra: list[str] | None = None,
              **kwargs) -> GatewayExecutor:
        """Start the gateway as a child process with the key in its environment."""
        require_mcp()
        from mcp.client.stdio import StdioServerParameters

        key = key or key_from_env() or new_key()
        args = ["-m", "mcp_servers.gateway", "serve", "--backend", backend, "--state", str(Path(state).resolve())]
        if data is not None:
            args += ["--data", str(Path(data).resolve())]
        target = StdioServerParameters(command=python or sys.executable, args=[*args, *(extra or [])],
                                       cwd=str(PROJECT_ROOT), env={KEY_ENV: key})
        return cls(target, key, **kwargs)

    @classmethod
    def http(cls, url: str, token: str, key: str, **kwargs) -> GatewayExecutor:
        """The gateway in its own container (Docker, Block 9c): MCP over HTTP with a bearer token. The key that
        signs tickets is the one the gateway container was given (a Docker secret both containers mount)."""
        require_mcp()
        return cls(HttpTarget(url, token), key, **kwargs)

    # -- lifecycle
    @property
    def name(self) -> str:
        return f"execution gateway over MCP ({self.status.get('backend', 'not started')})"

    @property
    def can_change(self) -> bool:
        return bool(self.status.get("can_change"))

    def start(self) -> GatewayExecutor:
        with self._lock:
            if self._loop is not None:
                return self
            self._loop = BackgroundLoop("mcp-gateway")
            atexit.register(self.close)
            try:
                self._loop.run(self._open(), self.start_timeout_s)
            except BaseException:
                self._close_locked()
                raise
            return self

    def close(self) -> None:
        with self._lock:
            self._close_locked()

    def _close_locked(self) -> None:
        loop, self._loop = self._loop, None
        if loop is None:
            return

        async def shut():
            if self._closing is not None:
                self._closing.set()
            if self._holder is not None:
                await asyncio.wait([self._holder], timeout=10)

        try:
            loop.run(shut(), 15)
        except Exception:  # noqa: BLE001 - closing: nothing left to save
            pass
        loop.stop()
        self._client = None

    async def _open(self) -> None:
        self._closing = asyncio.Event()
        ready = asyncio.get_running_loop().create_future()
        self._holder = asyncio.ensure_future(self._hold(ready))
        await ready

    async def _hold(self, ready: asyncio.Future) -> None:
        """Keep the connection open until close() (the MCP client's context lives in one task)."""
        from mcp import Client

        try:
            async with Client(client_target(self.target), read_timeout_seconds=self.timeout_s) as client:
                tools = {t.name: t for t in (await client.list_tools()).tools}
                if "execute_stage" not in tools:
                    raise GatewayError("this server is not the execution gateway (no execute_stage tool)")
                self.status = (await client.call_tool("gateway_status", {})).structured_content or {}
                self._client = client
                ready.set_result(None)
                await self._closing.wait()
        except Exception as exc:  # noqa: BLE001 - reported to start()
            if not ready.done():
                ready.set_exception(exc if isinstance(exc, GatewayError) else
                                    GatewayError(f"could not start the execution gateway: {type(exc).__name__}: {exc}"))
        finally:
            self._client = None

    async def _call(self, tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
        self.start()
        if self._loop is None or self._client is None:
            raise GatewayError("the execution gateway is not connected")
        try:
            result = await self._loop.submit(self._client.call_tool(tool, arguments), self.timeout_s + 5)
        except Exception as exc:  # noqa: BLE001 - transport failure: the outcome is unknown
            raise GatewayError(f"{tool} on the execution gateway failed: {type(exc).__name__}: {exc}") from exc
        if result.is_error:
            text = " ".join(getattr(block, "text", "") for block in result.content).strip()
            raise GatewayError(f"the execution gateway rejected the call to {tool}: {text}")
        return result.structured_content or {}

    # -- the Executor protocol (service/runs.py)
    def _ticket(self, run, report, stage: int, actions, grant: Grant | None) -> str:
        if grant is not None and grant.kind == "person":
            return self.signer.person(run.id, report.incident_id, stage, actions, grant.operator or "unknown",
                                      grant.approval_id or "unknown")
        confidence = grant.confidence if grant is not None and grant.confidence is not None else 0.0
        priority = grant.priority if grant is not None and grant.priority else run.priority
        return self.signer.policy(run.id, report.incident_id, stage, actions, confidence, priority)

    def _arguments(self, run, report, stage: int, actions, grant: Grant | None) -> dict[str, Any]:
        return {"ticket": self._ticket(run, report, stage, actions, grant), "run_id": run.id,
                "incident_id": report.incident_id, "stage": stage,
                "actions": [a.model_dump(mode="json") for a in actions]}

    async def preview(self, run, report, stage: int, actions, grant: Grant | None = None) -> StageRefused | None:
        verdict = await self._call("preview_stage", self._arguments(run, report, stage, actions, grant))
        if verdict.get("allowed"):
            return None
        return StageRefused(verdict.get("check", "?"), verdict.get("reasons") or [], bool(verdict.get("a_person_may_allow")))

    async def run_stage(self, run, report, stage: int, actions, grant: Grant | None = None):
        from controller.plan import ActionOutcome

        result = await self._call("execute_stage", self._arguments(run, report, stage, actions, grant))
        verdict = result.get("verdict") or {}
        if not result.get("ran"):
            raise StageRefused(verdict.get("check", "?"), verdict.get("reasons") or [],
                               bool(verdict.get("a_person_may_allow")))
        self._health[run.id] = result.get("healthy")
        return [ActionOutcome.model_validate(o) for o in result.get("outcomes") or []]

    async def healthy(self, run, report) -> bool | None:
        if run.id in self._health:
            return self._health.pop(run.id)
        answer = await self._call("stage_health", {"run_id": run.id, "incident_id": report.incident_id})
        return answer.get("healthy")

    async def refresh(self) -> dict[str, Any]:
        """The gateway's status now (kill switch, what may run alone, counts)."""
        self.status = await self._call("gateway_status", {})
        return self.status

    async def set_switch(self, mode: str, by: str, note: str = "") -> dict[str, Any]:
        """Flip the kill switch with a signed order (the dashboard's buttons)."""
        result = await self._call("set_kill_switch", {"order": self.signer.switch(mode, by, note)})
        await self.refresh()
        return result

    async def audit(self, limit: int = 20, run_id: str | None = None) -> dict[str, Any]:
        arguments: dict[str, Any] = {"limit": limit}
        if run_id:
            arguments["run_id"] = run_id
        return await self._call("audit_log", arguments)

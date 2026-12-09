"""Evidence over MCP: the agents' EvidenceSource, answered by the evidence servers (mcp_servers/evidence.py).

One connection ("door") per domain server. An agent gets a view holding only the doors of the domains its
Agent Card covers (scoped): the data agent has no connection to the security server at all, and each
server serves only its own domain's tools. Two locks on two sides, on top of the Toolbox's card check.

The agents are synchronous code (they run in worker threads); the MCP client is async. McpEvidence runs
its connections on one private event loop on a background thread, and a tool call from an agent's thread
waits for its answer there.

Answers are typed again on arrival (agents.tools.tool_type), so an agent gets exactly the objects
RecordedEvidence would give it (tests/test_mcp_evidence.py checks every tool on every incident).

The client refuses a server that offers a tool not marked read-only: a look server that could change
something is a wrong server, whatever its tools are called.

Two ways to reach the servers: as child processes over stdio (the laptop: McpEvidence.stdio), or over HTTP
with a bearer token (Docker, Block 9c: McpEvidence.http, the evidence container on an internal network).
"""
from __future__ import annotations

import asyncio
import atexit
import sys
import threading
from concurrent.futures import TimeoutError as FutureTimeout
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Iterable

from pydantic import TypeAdapter

from controller import DOMAINS

from .tools import TOOL_DOMAIN, EvidenceUnavailable, ToolNotAllowed, tool_type

PROJECT_ROOT = Path(__file__).resolve().parent.parent


class McpUnavailable(ImportError):
    """The MCP SDK is not installed for the Python running this (e.g. a conda base env, not the project venv)."""


def require_mcp() -> None:
    try:
        import mcp  # noqa: F401
    except ImportError as exc:
        raise McpUnavailable(
            f"--evidence mcp needs the MCP SDK, which is not installed for this Python ({sys.executable}). "
            "Run with the project's virtual environment (.venv\\Scripts\\python.exe -m ... on Windows), or "
            "install it into this one: python -m pip install -e \".[mcp]\"") from exc


class HttpTarget:
    """An MCP server reached over the streamable HTTP transport with a bearer token (mcp_servers/http.py).
    Each connection gets its own HTTP client; the token never shows in repr()."""

    def __init__(self, url: str, token: str, timeout_s: float = 30.0):
        self.url, self._token, self.timeout_s = url, token, timeout_s

    def __repr__(self) -> str:
        return f"HttpTarget({self.url!r})"

    @asynccontextmanager
    async def connect(self):
        import httpx2
        from mcp.client.streamable_http import streamable_http_client

        headers = {"Authorization": f"Bearer {self._token}"}
        async with httpx2.AsyncClient(headers=headers, timeout=httpx2.Timeout(self.timeout_s, read=300.0)) as http:
            async with streamable_http_client(self.url, http_client=http) as streams:
                yield streams


def client_target(target: Any) -> Any:
    """What mcp.Client is given for a target: an HttpTarget becomes a fresh HTTP connection."""
    return target.connect() if isinstance(target, HttpTarget) else target


class EvidenceServerError(ConnectionError):
    """An evidence server could not be reached, did not answer, or is not a read-only server. The agent's
    task fails (the controller records it and asks the domain's fallback agent), unlike missing evidence."""


def _find(exc: BaseException, kind: type[BaseException]) -> BaseException | None:
    """exc itself, or the first `kind` inside an exception group (the MCP client's task groups wrap errors)."""
    if isinstance(exc, kind):
        return exc
    for inner in getattr(exc, "exceptions", ()):
        found = _find(inner, kind)
        if found is not None:
            return found
    return None


class BackgroundLoop:
    """A private asyncio event loop on a daemon thread; run() is called from other threads, and an async caller
    on another loop awaits submit() (service/gateway_executor.py)."""

    def __init__(self, name: str = "mcp-evidence"):
        self.loop = asyncio.new_event_loop()
        self.thread = threading.Thread(target=self.loop.run_forever, name=name, daemon=True)
        self.thread.start()

    def run(self, coro, timeout: float):
        if threading.current_thread() is self.thread:
            raise RuntimeError("a blocking MCP call from the MCP loop's own thread would wait forever")
        future = asyncio.run_coroutine_threadsafe(coro, self.loop)
        try:
            return future.result(timeout)
        except FutureTimeout:
            future.cancel()
            raise

    async def submit(self, coro, timeout: float):
        """Await a coroutine that runs on this loop, from another event loop, without blocking that loop."""
        future = asyncio.run_coroutine_threadsafe(coro, self.loop)
        try:
            return await asyncio.wait_for(asyncio.wrap_future(future), timeout)
        except asyncio.TimeoutError:
            future.cancel()
            raise

    def stop(self) -> None:
        self.loop.call_soon_threadsafe(self.loop.stop)
        self.thread.join(5)
        if not self.thread.is_alive():
            self.loop.close()


class McpEvidence:
    """EvidenceSource over MCP. targets: domain -> what mcp.Client connects to (StdioServerParameters to start
    the server as a child process, a URL, or an MCPServer object for in-process tests)."""

    def __init__(self, targets: dict[str, Any], timeout_s: float = 30.0, start_timeout_s: float = 60.0):
        unknown = set(targets) - set(DOMAINS)
        if unknown:
            raise ValueError(f"unknown domain(s) {sorted(unknown)}")
        self.targets, self.timeout_s, self.start_timeout_s = dict(targets), timeout_s, start_timeout_s
        self.domains = tuple(d for d in DOMAINS if d in self.targets)
        self._loop: BackgroundLoop | None = None
        self._closed = False  # once closed, stays closed (a late call must not start the servers again)
        self._lock = threading.Lock()
        self._clients: dict[str, Any] = {}
        self._tools: dict[str, dict[str, Any]] = {}  # domain -> tool name -> the server's tool listing
        self._closing: asyncio.Event | None = None
        self._holders: list[asyncio.Future] = []
        self._adapters: dict[str, TypeAdapter] = {}

    @classmethod
    def stdio(cls, incidents: Path, domains: Iterable[str] = DOMAINS, python: str | None = None,
              **kwargs) -> McpEvidence:
        """Start one evidence server per domain as a child process, talking over its stdin/stdout (a private
        pipe: no port, nothing else can connect)."""
        require_mcp()
        from mcp.client.stdio import StdioServerParameters

        incidents = str(Path(incidents).resolve())
        return cls({d: StdioServerParameters(command=python or sys.executable, cwd=str(PROJECT_ROOT),
                                             args=["-m", "mcp_servers.evidence", "--domain", d, "--incidents", incidents])
                    for d in domains}, **kwargs)

    @classmethod
    def http(cls, base_url: str, token: str, domains: Iterable[str] = DOMAINS, **kwargs) -> McpEvidence:
        """The evidence servers of one container over HTTP: each domain at <base_url>/<domain>."""
        require_mcp()
        base = base_url.rstrip("/")
        return cls({d: HttpTarget(f"{base}/{d}", token) for d in domains}, **kwargs)

    # -- lifecycle --------------------------------------------------------------------------------------

    def start(self) -> McpEvidence:
        """Connect to every server (started on first use if not before). Raises EvidenceServerError."""
        with self._lock:
            if self._loop is not None:
                return self
            if self._closed:
                raise EvidenceServerError("the evidence client is closed")
            self._loop = BackgroundLoop()
            atexit.register(self.close)
            try:
                self._loop.run(self._open_all(), self.start_timeout_s)
            except BaseException as exc:
                self._close_locked()
                if isinstance(exc, FutureTimeout):
                    raise EvidenceServerError(f"the evidence servers did not start in {self.start_timeout_s:.0f} s") from exc
                raise
            return self

    def close(self) -> None:
        with self._lock:
            self._closed = True
            self._close_locked()

    def _close_locked(self) -> None:
        loop, self._loop = self._loop, None
        if loop is None:
            return

        async def shut():
            if self._closing is not None:
                self._closing.set()
            if self._holders:
                await asyncio.wait(self._holders, timeout=10)

        try:
            loop.run(shut(), 15)
        except Exception:  # noqa: BLE001 - closing: nothing left to save
            pass
        loop.stop()
        self._clients.clear()
        self._holders.clear()

    def __enter__(self) -> McpEvidence:
        return self.start()

    def __exit__(self, *exc) -> None:
        self.close()

    async def _open_all(self) -> None:
        self._closing = asyncio.Event()
        readies = []
        for domain, target in self.targets.items():
            ready = asyncio.get_running_loop().create_future()
            self._holders.append(asyncio.ensure_future(self._hold(domain, target, ready)))
            readies.append(ready)
        await asyncio.gather(*readies)

    async def _hold(self, domain: str, target: Any, ready: asyncio.Future) -> None:
        """Keep one door open until close(): the MCP client's context must be entered and left in one task."""
        from mcp import Client

        try:
            async with Client(client_target(target), read_timeout_seconds=self.timeout_s) as client:
                listing = (await client.list_tools()).tools
                writable = [t.name for t in listing if not (t.annotations and t.annotations.read_only_hint)]
                if writable:
                    raise EvidenceServerError(f"the {domain} evidence server offers tools not marked read-only: "
                                              f"{writable}; refusing it")
                self._tools[domain] = {t.name: t for t in listing}
                self._clients[domain] = client
                ready.set_result(None)
                await self._closing.wait()
        except Exception as exc:  # noqa: BLE001 - reported to start(), or the door just closes
            if not ready.done():
                ours = _find(exc, EvidenceServerError)
                ready.set_exception(ours or EvidenceServerError(
                    f"could not connect to the {domain} evidence server: {type(exc).__name__}: {exc}"))
        finally:
            self._clients.pop(domain, None)

    # -- what agents use --------------------------------------------------------------------------------

    def scoped(self, tools: Iterable[str]) -> McpEvidenceView:
        """A view with only the doors of the domains these tools belong to (an agent's card)."""
        return McpEvidenceView(self, {TOOL_DOMAIN[t] for t in tools if t in TOOL_DOMAIN})

    def call(self, incident_id: str, tool: str) -> Any:
        return self._call(incident_id, tool, set(self.domains))

    def describe(self, tool: str) -> str | None:
        return self._describe(tool, set(self.domains))

    def tools(self, domains: set[str] | None = None) -> dict[str, Any]:
        """Every tool the connected servers offer (name -> the server's listing)."""
        self.start()
        out: dict[str, Any] = {}
        for d in self.domains:
            if domains is None or d in domains:
                out.update(self._tools.get(d, {}))
        return out

    def _door(self, tool: str, domains: set[str]) -> str:
        self.start()
        domain = TOOL_DOMAIN.get(tool)
        if domain is None:  # a shared tool (logs, job runs): every door serves it
            domain = next((d for d in self.domains if d in domains), None)
        if domain is None or domain not in domains or domain not in self.targets:
            raise ToolNotAllowed(f"no connection to an evidence server that serves {tool!r}")
        if domain not in self._clients:
            raise EvidenceServerError(f"the {domain} evidence server is not connected")
        if tool not in self._tools[domain]:
            raise ToolNotAllowed(f"the {domain} evidence server does not serve {tool!r}")
        return domain

    def _call(self, incident_id: str, tool: str, domains: set[str]) -> Any:
        domain = self._door(tool, domains)
        loop = self._loop
        if loop is None:
            raise EvidenceServerError("the evidence client is closed")
        try:
            result = loop.run(self._clients[domain].call_tool(tool, {"incident_id": incident_id}), self.timeout_s + 5)
        except FutureTimeout as exc:
            raise EvidenceServerError(f"{tool} on the {domain} evidence server timed out") from exc
        except Exception as exc:  # noqa: BLE001 - the transport failed: the agent's task fails
            raise EvidenceServerError(f"{tool} on the {domain} evidence server failed: {type(exc).__name__}: {exc}") from exc
        if result.is_error:  # the server's answer for "nothing to show" (or a bad incident id)
            text = " ".join(getattr(block, "text", "") for block in result.content).strip()
            raise EvidenceUnavailable(text or f"{tool} returned nothing")
        if tool not in self._adapters:
            self._adapters[tool] = TypeAdapter(tool_type(tool))
        return self._adapters[tool].validate_python((result.structured_content or {}).get("result"))

    def _describe(self, tool: str, domains: set[str]) -> str | None:
        try:
            domain = self._door(tool, domains)
        except (ToolNotAllowed, EvidenceServerError):
            return None
        return self._tools[domain][tool].description


class McpEvidenceView:
    """One agent's share of the connections: only its own domains' doors."""

    def __init__(self, parent: McpEvidence, domains: set[str]):
        self.parent, self.domains = parent, set(domains)

    def call(self, incident_id: str, tool: str) -> Any:
        return self.parent._call(incident_id, tool, self.domains)

    def describe(self, tool: str) -> str | None:
        return self.parent._describe(tool, self.domains)

    def scoped(self, tools: Iterable[str]) -> McpEvidenceView:
        return McpEvidenceView(self.parent, self.domains & {TOOL_DOMAIN[t] for t in tools if t in TOOL_DOMAIN})

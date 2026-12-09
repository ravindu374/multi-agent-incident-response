"""Read-only evidence tools. An agent may only call the tools listed on its own Agent Card.

Where the answers come from is pluggable:
  RecordedEvidence  the evidence bundle stored with each incident (synthetic data, or replayed
                    sandbox captures). Tool calls are dictionary look-ups.
  McpEvidence       the same tools served by MCP evidence servers, one per domain (agents/mcp_client.py,
                    mcp_servers/evidence.py). Same names, same return types.
  (later) live tools querying the running sandbox, with the same names and return shapes.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Protocol

from controller.cards import DOMAIN_TOOLS, SHARED_TOOLS, TOOL_DESCRIPTIONS
from controller.contracts import JobRunIn
from controller.evidence import EvidenceBundle, load_evidence_bundles

TOOL_SECTIONS = {tool: path for tools in DOMAIN_TOOLS.values() for tool, path in tools.items()}
TOOL_DOMAIN = {tool: domain for domain, tools in DOMAIN_TOOLS.items() for tool in tools}  # shared tools: none


def tool_type(tool: str) -> Any:
    """The Python type a tool returns (e.g. list[LockInfo]): read off the evidence bundle's fields, so a
    tool answer that crossed a wire (MCP) can be turned back into exactly what RecordedEvidence returns."""
    if tool == "incident_logs":
        return dict[str, str]
    if tool == "job_runs":
        return list[JobRunIn]
    section, field = TOOL_SECTIONS[tool].split(".")
    return EvidenceBundle.model_fields[section].annotation.model_fields[field].annotation


def describe_tool(tool: str) -> str:
    return TOOL_DESCRIPTIONS.get(tool, "")


ALL_TOOLS = (*TOOL_SECTIONS, *SHARED_TOOLS)


class ToolNotAllowed(PermissionError):
    pass


class EvidenceUnavailable(LookupError):
    """The tool ran but returned nothing (evidence missing for this incident)."""


class EvidenceSource(Protocol):
    def call(self, incident_id: str, tool: str) -> Any: ...


class RecordedEvidence:
    def __init__(self, bundles: dict[str, EvidenceBundle]):
        self.bundles = bundles

    @classmethod
    def from_incidents_file(cls, path: Path) -> RecordedEvidence:
        return cls(load_evidence_bundles(path))

    def call(self, incident_id: str, tool: str) -> Any:
        if tool not in TOOL_SECTIONS:
            raise KeyError(f"unknown tool {tool!r}")
        bundle = self.bundles.get(incident_id)
        if bundle is None:
            raise EvidenceUnavailable(f"no evidence recorded for {incident_id}")
        section, field = TOOL_SECTIONS[tool].split(".")
        value = getattr(getattr(bundle, section), field)
        if value in ([], {}, None):
            raise EvidenceUnavailable(f"{tool} returned nothing")
        return value


EVIDENCE_KINDS = ("recorded", "mcp")


def open_evidence(kind: str, incidents: Path, tools: list[str] | None = None, url: str | None = None,
                  token: str | None = None) -> EvidenceSource:
    """recorded: read the bundles in this process. mcp: one MCP evidence server per domain, started as child
    processes over stdio (agents/mcp_client.py), or, with url (+ token), the evidence container over HTTP
    (Docker: <url>/<domain>); close_evidence() it when done. tools: only the servers of these tools' domains
    (default: all four)."""
    if kind == "recorded":
        return RecordedEvidence.from_incidents_file(incidents)
    if kind == "mcp":
        from controller import DOMAINS

        from .mcp_client import McpEvidence

        wanted = {TOOL_DOMAIN[t] for t in tools if t in TOOL_DOMAIN} if tools is not None else set(DOMAINS)
        domains = [d for d in DOMAINS if d in wanted]
        if url:
            return McpEvidence.http(url, token or "", domains=domains).start()
        return McpEvidence.stdio(incidents, domains=domains).start()
    raise ValueError(f"unknown evidence source {kind!r}; choose from {EVIDENCE_KINDS}")


def close_evidence(evidence: EvidenceSource) -> None:
    close = getattr(evidence, "close", None)
    if close is not None:
        close()


class Toolbox:
    """The tools one agent is allowed to use, with a log of what it called."""

    def __init__(self, source: EvidenceSource, allowed: list[str], incident_id: str):
        self.source, self.allowed, self.incident_id = source, set(allowed), incident_id
        self.calls: list[str] = []
        self.results: dict[str, Any] = {}  # what the agent saw (used to check its proposal is grounded)

    def call(self, tool: str) -> Any:
        if tool not in self.allowed:
            raise ToolNotAllowed(f"tool {tool!r} is not on this agent's card")
        self.calls.append(tool)
        value = self.source.call(self.incident_id, tool)
        self.results[tool] = value
        return value

    def try_call(self, tool: str) -> Any | None:
        """Call a tool; None if it is not allowed or returned nothing (the reasoner then knows less)."""
        try:
            return self.call(tool)
        except (ToolNotAllowed, EvidenceUnavailable):
            return None

    def describe(self, tool: str) -> str:
        """What a tool returns, as its server publishes it (an MCP tools/list) or, for recorded evidence, from
        the shared table."""
        describe = getattr(self.source, "describe", None)
        return (describe(tool) if describe else None) or describe_tool(tool)

"""The "look" server: one domain's read-only evidence tools, over MCP.

One program, started once per domain (`--domain data`, ...). A stdio connection reaches exactly one
server, and each agent is handed only the servers of the domains on its Agent Card, so the data agent
holds no connection to the security server at all. Each server publishes only its own domain's tools,
plus the two every agent may read (the incident's logs and job runs).

Every tool
  - takes the incident id and nothing else,
  - is marked read-only, idempotent and closed-world (MCP tool annotations; the agents' client refuses a
    server that offers anything else, agents/mcp_client.py),
  - declares its exact output type: {"result": <the evidence>} with the schema of controller/evidence.py,
  - answers with an MCP tool error when the evidence is missing (the agent then knows less, as before).

    python -m mcp_servers.evidence --domain data --incidents data/synthetic/dev100/incidents.jsonl
    python -m mcp_servers.evidence --http --port 8000 --incidents ...     # Docker (Block 9c): every domain in
                                                                          # one process, each at /mcp/<domain>,
                                                                          # every request with A2A_EVIDENCE_TOKEN
"""
# No `from __future__ import annotations` here: the MCP SDK reads the tool functions' types at runtime.
import argparse
import re
from pathlib import Path
from typing import Annotated, Any, Callable

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp_types import ToolAnnotations
from pydantic import BaseModel, Field, create_model

from agents.tools import EvidenceUnavailable, describe_tool, tool_type
from controller import DOMAINS
from controller.cards import DOMAIN_TOOLS, SHARED_TOOLS

from .backends import Backend, RecordedBackend

VERSION = "0.1.0"
TOKEN_ENV = "A2A_EVIDENCE_TOKEN"
READ_ONLY = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)
IncidentId = Annotated[str, Field(description="The incident to read evidence for, e.g. syn-7-00001",
                                  min_length=1, max_length=100)]

INSTRUCTIONS = ("Read-only evidence about one incident on a data platform (orders API -> ingest job -> Postgres "
                "warehouse -> dbt transform -> dashboard API), for the {domain} domain. Every tool takes the "
                "incident id and changes nothing.")


def tools_for(domain: str) -> list[str]:
    return [*DOMAIN_TOOLS[domain], *SHARED_TOOLS]


def _title(tool: str) -> str:
    return tool.replace("_", " ").capitalize()


def _tool(tool: str, backend: Backend) -> Callable[..., BaseModel]:
    """The function behind one tool, typed so the SDK publishes its exact input and output schemas."""
    result_model = create_model(re.sub(r"(?:^|_)(\w)", lambda m: m.group(1).upper(), tool) + "Result",
                                result=(tool_type(tool), Field(description=describe_tool(tool))))

    def read(incident_id: IncidentId) -> Any:
        try:
            return result_model(result=backend.read(incident_id, tool))
        except EvidenceUnavailable as exc:
            raise ToolError(str(exc)) from exc

    read.__annotations__["return"] = result_model
    read.__name__ = read.__qualname__ = tool
    return read


def build_server(domain: str, backend: Backend) -> MCPServer:
    if domain not in DOMAIN_TOOLS:
        raise ValueError(f"unknown domain {domain!r}; choose from {list(DOMAIN_TOOLS)}")
    server = MCPServer(f"a2a-oncall-{domain}-evidence", title=f"On-call {domain} evidence (read-only)",
                       version=VERSION, instructions=INSTRUCTIONS.format(domain=domain), log_level="WARNING")
    for tool in tools_for(domain):
        server.add_tool(_tool(tool, backend), name=tool, title=_title(tool), description=describe_tool(tool),
                        annotations=READ_ONLY, structured_output=True)
    return server


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m mcp_servers.evidence", description=__doc__.split("\n\n")[0])
    p.add_argument("--domain", choices=DOMAINS, help="the one domain this server answers for (stdio)")
    p.add_argument("--incidents", type=Path, required=True, help="incidents with their recorded evidence")
    p.add_argument("--http", action="store_true",
                   help=f"serve every domain over HTTP, each at /mcp/<domain> (Docker); needs {TOKEN_ENV}")
    p.add_argument("--host", default="0.0.0.0")
    p.add_argument("--port", type=int, default=8000)
    p.add_argument("--allowed-host", action="append", default=[], help="a Host header to accept (repeatable)")
    args = p.parse_args(argv)
    backend = RecordedBackend.from_incidents_file(args.incidents)
    if not args.http:
        if args.domain is None:
            p.error("--domain is needed over stdio (one server per domain); --http serves them all")
        build_server(args.domain, backend).run("stdio")
        return 0
    from .http import MissingSecret, secret_from_env, serve

    try:
        token = secret_from_env(TOKEN_ENV)
    except MissingSecret as exc:
        p.error(str(exc))
    domains = [args.domain] if args.domain else list(DOMAINS)
    serve({f"/mcp/{d}": build_server(d, backend) for d in domains}, token, args.host, args.port,
          [h if ":" in h else f"{h}:*" for h in args.allowed_host])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

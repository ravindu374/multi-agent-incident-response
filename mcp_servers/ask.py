"""Ask a local Ollama model about an incident; it reads the evidence through the MCP look servers itself.

    python -m mcp_servers.ask syn-8-00001 "What is wrong, and what would fix it?" \
        --incidents data/synthetic/dev100/incidents.jsonl --model qwen2.5:3b

The model sees the tools the evidence servers publish (MCP tools/list), decides which to call, and each call
is printed as it happens. The incident is fixed by the command line: the model's tool calls carry no
arguments, so it cannot read about another incident. Everything stays on this machine (Ollama + child
processes over stdio), and the model can only look: no server it is given can change anything, and nothing
it suggests is run.

Needs a model with Ollama tool calling (qwen2.5:3b has it; llama3 does not).
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any, Callable

import httpx

from agents.tools import TOOL_DOMAIN, EvidenceUnavailable

SYSTEM = ("You are an on-call assistant for a data platform (orders API -> ingest job -> Postgres warehouse -> "
          "dbt transform -> dashboard API). You are looking at incident {incident}. Read its evidence with the "
          "tools before you answer; call the ones that can show the cause. Then answer briefly: what is wrong, "
          "the evidence that shows it, and the fix you would propose (nothing will be run).")
MAX_RESULT_CHARS = 4000  # per tool result, so a long log cannot fill a small model's context


def _summary(value: Any) -> str:
    if isinstance(value, (list, dict)):
        return f"{len(value)} item{'s' if len(value) != 1 else ''}"
    return type(value).__name__


def ask(evidence, incident_id: str, question: str, model: str = "qwen2.5:3b",
        base_url: str = "http://localhost:11434", client: httpx.Client | None = None, max_rounds: int = 4,
        out: Callable[[str], None] = print, timeout_s: float = 180.0) -> str:
    """Run the tool loop; returns the model's answer. evidence: an McpEvidence (started)."""
    post = client.post if client else httpx.post
    listing = evidence.tools()
    specs = [{"type": "function", "function": {"name": t.name, "description": t.description or "",
                                               "parameters": {"type": "object", "properties": {}}}}
             for t in listing.values()]
    out(f"{model} may call {len(specs)} read-only tools from {len(evidence.domains)} MCP server(s): "
        f"{', '.join(listing)}")
    messages = [{"role": "system", "content": SYSTEM.format(incident=incident_id)},
                {"role": "user", "content": question}]
    for round_no in range(max_rounds + 1):
        body = {"model": model, "stream": False, "messages": messages, "options": {"temperature": 0}}
        if round_no < max_rounds:  # the last round has no tools: the model must answer
            body["tools"] = specs
        resp = post(f"{base_url.rstrip('/')}/api/chat", json=body, timeout=timeout_s)
        resp.raise_for_status()
        message = resp.json()["message"]
        calls = [c.get("function", {}).get("name") for c in message.get("tool_calls") or []]
        if not calls:
            answer = (message.get("content") or "").strip()
            out(f"\nanswer:\n{answer}")
            return answer
        messages.append({"role": "assistant", "content": message.get("content") or "",
                         "tool_calls": message.get("tool_calls")})
        for name in calls:
            server = TOOL_DOMAIN.get(name, "any")
            if name not in listing:
                result, shown = f"no such tool: {name}", "refused: not a tool of these servers"
            else:
                try:
                    value = evidence.call(incident_id, name)
                    result = json.dumps(_plain(value), default=str)[:MAX_RESULT_CHARS]
                    shown = _summary(value)
                except EvidenceUnavailable as exc:
                    result, shown = f"NO DATA: {exc}", "no data"
            out(f"  -> {name}  ({server} server)  <- {shown}")
            messages.append({"role": "tool", "tool_name": name, "content": result})
    raise RuntimeError("unreachable: the last round has no tools")


def _plain(value: Any) -> Any:
    if hasattr(value, "model_dump"):
        return value.model_dump(exclude_none=True)
    if isinstance(value, list):
        return [_plain(v) for v in value]
    if isinstance(value, dict):
        return {k: _plain(v) for k, v in value.items()}
    return value


def main(argv: list[str] | None = None) -> int:
    from agents.mcp_client import McpEvidence

    p = argparse.ArgumentParser(prog="python -m mcp_servers.ask", description=__doc__.split("\n\n")[0])
    p.add_argument("incident", help="the incident id, e.g. syn-8-00001")
    p.add_argument("question", nargs="?", default="What is wrong, and what would fix it?")
    p.add_argument("--incidents", type=Path, default=Path("data/synthetic/dev100/incidents.jsonl"))
    p.add_argument("--model", default="qwen2.5:3b", help="an Ollama model with tool calling")
    p.add_argument("--ollama", default="http://localhost:11434")
    p.add_argument("--domains", default="network,data,infra,security",
                   help="the look servers to start (comma-separated domains)")
    args = p.parse_args(argv)
    with McpEvidence.stdio(args.incidents, domains=args.domains.split(",")) as evidence:
        ask(evidence, args.incident, args.question, model=args.model, base_url=args.ollama)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

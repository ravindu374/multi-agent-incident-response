"""What happens during an incident, as it happens: emit(event, **data), for a live execution feed.

The controller and the orchestrator call emit() at each step (an agent asked, an answer back, the routing,
the plan, the policy decision). Nobody listens by default (the CLI, the evaluations, the tests): emit()
then does nothing. A caller that wants the steps runs the incident inside `listening(callback)`. The
callback belongs to the asyncio task that set it (contextvars), so incidents running side by side in one
process never see each other's steps. A listener that raises is ignored: a broken live feed must never
break an incident.
"""
from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

Listener = Callable[[str, dict[str, Any]], None]
_listener: ContextVar[Listener | None] = ContextVar("a2a_oncall_listener", default=None)


def emit(event: str, /, **data: Any) -> None:
    listener = _listener.get()
    if listener is None:
        return
    try:
        listener(event, data)
    except Exception:  # the feed is for people watching; the incident goes on without it
        pass


@contextmanager
def listening(listener: Listener) -> Iterator[None]:
    token = _listener.set(listener)
    try:
        yield
    finally:
        _listener.reset(token)


def summarize(result: Any) -> dict[str, Any]:
    """A short, display-ready summary of an agent's answer (never the agent's full reasoning)."""
    name = type(result).__name__
    if name == "Proposal":
        return {"verdict": result.verdict, "domain": result.domain, "root_cause": result.root_cause[:300],
                "fixes": [f"{a.intent} on {a.target} {a.params}" for a in result.actions]}
    if name == "Review":
        return {"stance": result.stance, "claim_agent": result.claim_agent, "reason": result.reason[:300]}
    if name == "PolicyDecision":
        return {"approved": result.approved, "needs_human": result.needs_human, "reasons": result.reasons}
    if name == "HistoryReport":
        return {"similar_incidents": len(result.cases), "memory_size": result.memory_size,
                "agents_record": result.trust is not None}
    if name == "RememberAck":
        return {"remembered": result.incident_id, "memory_size": result.memory_size}
    return {}

"""In-process link to the expert agents: the orchestrator's rounds without HTTP.

Same agents, same checks, same Proposal/Review objects as over A2A (tests/test_a2a_server.py shows the
two paths give identical proposals); only the transport differs. Used by tests, by `python -m oncall
eval-team`, and for quick runs when no agent servers are running.
"""
from __future__ import annotations

import asyncio
from pathlib import Path

from controller.cards import SERVICE_ROLES, AgentCard
from controller.history import HistoryQuery, HistoryReport, RememberAck, RememberRequest
from controller.plan import PolicyDecision
from controller.policy import PolicyRequest
from controller.pool import default_pool
from controller.proposal import InvestigationTask, Proposal, Review

from .history_agent import HistoryAgent
from .policy_agent import PolicyAgent
from .reasoners.ollama import OllamaReasoner
from .reasoners.rules import RuleReasoner
from .specialist import SpecialistAgent
from .tools import EvidenceSource, RecordedEvidence


class LocalLink:
    def __init__(self, agents: dict[str, SpecialistAgent], history: HistoryAgent | None = None,
                 evidence: EvidenceSource | None = None):
        """evidence: the agents' shared evidence source, kept so its owner can close it (MCP servers)."""
        self.agents, self.history_agent, self.evidence = agents, history, evidence

    async def investigate(self, card: AgentCard, task: InvestigationTask) -> Proposal:
        return await asyncio.to_thread(self.agents[card.name].handle, task)

    async def review(self, card: AgentCard, task: InvestigationTask) -> Review:
        return await asyncio.to_thread(self.agents[card.name].review, task)

    async def review_plan(self, card: AgentCard, request: PolicyRequest) -> PolicyDecision:
        return PolicyAgent(card).decide(request)

    async def history(self, card: AgentCard, query: HistoryQuery) -> HistoryReport:
        if self.history_agent is None:
            raise ConnectionError("no history agent in this in-process link")
        return self.history_agent.lookup(query)

    async def remember(self, card: AgentCard, request: RememberRequest) -> RememberAck:
        if self.history_agent is None:
            raise ConnectionError("no history agent in this in-process link")
        return self.history_agent.remember(request)


def evidence_for(card: AgentCard, evidence: EvidenceSource) -> EvidenceSource:
    """The agent's share of the evidence: over MCP, only the servers of the domains on its card."""
    scoped = getattr(evidence, "scoped", None)
    return scoped(card.routing_profile().tools) if scoped else evidence


def local_agents(evidence: EvidenceSource, reasoner: str = "rules", model: str | None = None,
                 cards: list[AgentCard] | None = None, tool_choice: str = "all") -> dict[str, SpecialistAgent]:
    """Every investigating agent of the pool (all but the policy and history agents), sharing one evidence source.
    tool_choice (Ollama only): "all" = the agent reads every tool of the domain; "llm" = the model picks."""
    brain = OllamaReasoner(model=model, tool_choice=tool_choice) if reasoner == "ollama" else RuleReasoner()
    return {c.name: SpecialistAgent(c, brain, evidence_for(c, evidence)) for c in (cards or default_pool())
            if c.routing_profile().role not in SERVICE_ROLES}


def local_link(incidents: Path, reasoner: str = "rules", model: str | None = None) -> LocalLink:
    return LocalLink(local_agents(RecordedEvidence.from_incidents_file(incidents), reasoner, model))

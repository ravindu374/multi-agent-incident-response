"""The policy agent: approves, rejects or escalates a RemediationPlan (rules in controller/policy.py).

It sits behind its own Agent Card ("policy") and A2A server like the experts, so the controller asks it
over A2A before any plan is handed to the executor. What may run alone also depends on which kinds of fix
have earned automation (controller/automation.py; default: the reviewed config/automation.json).
"""
from __future__ import annotations

from controller.automation import Automation
from controller.cards import AgentCard
from controller.plan import PolicyDecision
from controller.policy import PolicyRequest, check_plan


class PolicyAgent:
    def __init__(self, card: AgentCard, automation: Automation | None = None):
        self.card, self.profile, self.automation = card, card.routing_profile(), automation
        if self.profile.role != "policy":
            raise ValueError(f"{card.name} is not a policy agent")

    @property
    def agent_id(self) -> str:
        return self.card.name

    def decide(self, request: PolicyRequest) -> PolicyDecision:
        return check_plan(request.plan, request.priority, self.automation)

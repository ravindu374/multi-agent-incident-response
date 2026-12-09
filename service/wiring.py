"""Build the controller the service runs: agents in-process (quick to start) or over real A2A servers.

No ground truth here: the service never imports the lab (tests/test_controller_isolation.py checks it).
"""
from __future__ import annotations

from pathlib import Path

from controller.classifier import RuleClassifier
from controller.conformal import ConformalCalibrator
from controller.contracts import IncidentReport, load_incidents
from controller.optimizer import OptimizerPolicy
from controller.orchestrator import OrchestratorPolicy
from controller.pipeline import Controller
from controller.pool import default_pool
from controller.registry import AgentRegistry
from controller.router import Router


def classifier_and_calibrator(model: Path | None, calibration: Path | None):
    if model:
        from controller.learned import LogRegClassifier

        classifier = LogRegClassifier.load(model)
    else:
        classifier = RuleClassifier()
    return classifier, ConformalCalibrator.load(calibration) if calibration else None


def build_local(incidents: Path, model: Path | None = None, calibration: Path | None = None,
                memory: str | None = None, trust: str = "local", reasoner: str = "rules",
                ollama_model: str | None = None, seed_memory: str | None = None, evidence: str = "recorded",
                tool_choice: str = "all", evidence_url: str | None = None,
                evidence_token: str | None = None) -> tuple[Controller, dict[str, IncidentReport]]:
    """Every agent in this process, reading the evidence recorded with the incidents.
    seed_memory: a memory learned earlier (e.g. models/memory); the incidents `memory` lacks are added from it
    at start, so a fresh memory (a new Docker volume) begins with what the agents already learned.
    evidence: "recorded" (read in this process) or "mcp" (one MCP evidence server per domain, started here as
    child processes; the link's `evidence` is closed by the caller when the service stops).
    tool_choice: "all" or "llm" (an Ollama model picks its own tools).
    evidence_url (+ evidence_token): with "mcp", the evidence container over HTTP instead of child processes."""
    from agents.history_agent import HistoryAgent
    from agents.local import LocalLink, local_agents
    from agents.tools import open_evidence

    if seed_memory and not memory:
        raise ValueError("seed_memory needs memory (the memory to fill)")
    classifier, calibrator = classifier_and_calibrator(model, calibration)
    registry = AgentRegistry(clock=lambda: 0.0)  # in-process agents are always alive
    for card in default_pool():
        registry.register(card)
    source = open_evidence(evidence, incidents, url=evidence_url, token=evidence_token)
    agents = local_agents(source, reasoner, ollama_model, tool_choice=tool_choice)
    keeper = None
    if memory:
        from controller.memory import fill_from
        from controller.memory_pg import is_database, open_store

        store = open_store(memory)
        path = None if is_database(memory) else Path(memory)
        if seed_memory:
            seed = open_store(seed_memory, must_exist=True)
            try:
                if fill_from(store, seed) and path is not None:
                    store.save(path)
            finally:
                if hasattr(seed, "close"):
                    seed.close()
        keeper = HistoryAgent(next(c for c in default_pool() if c.name == "history"), store, trust=trust, path=path)
    controller = Controller(Router(classifier, registry, calibrator), LocalLink(agents, history=keeper, evidence=source),
                            OrchestratorPolicy(), OptimizerPolicy(), history="on" if keeper else "off")
    return controller, {r.incident_id: r for r in load_incidents(incidents)}


def build_a2a(incidents: Path, http, model: Path | None = None, calibration: Path | None = None,
              cards: Path | None = None):
    """Agents as running A2A servers (python -m agents serve ...). Returns the controller, the incidents and
    a `prepare` coroutine that probes every agent's card before a run (discovery doubles as the heartbeat)."""
    from controller.orchestrator import A2ALink, probe_agents

    classifier, calibrator = classifier_and_calibrator(model, calibration)
    if cards and Path(cards).is_dir() and any(Path(cards).glob("*.json")):
        registry = AgentRegistry.from_directory(cards)
    else:
        registry = AgentRegistry()
        for card in default_pool():
            registry.register(card)
    controller = Controller(Router(classifier, registry, calibrator), A2ALink(http), OrchestratorPolicy(),
                            OptimizerPolicy(), history="on")

    async def prepare():
        await probe_agents(registry, http)

    return controller, {r.incident_id: r for r in load_incidents(incidents)}, prepare

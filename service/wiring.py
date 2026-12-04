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
                ollama_model: str | None = None) -> tuple[Controller, dict[str, IncidentReport]]:
    """Every agent in this process, reading the evidence recorded with the incidents (no servers to start)."""
    from agents.history_agent import HistoryAgent
    from agents.local import LocalLink, local_agents
    from agents.tools import RecordedEvidence

    classifier, calibrator = classifier_and_calibrator(model, calibration)
    registry = AgentRegistry(clock=lambda: 0.0)  # in-process agents are always alive
    for card in default_pool():
        registry.register(card)
    agents = local_agents(RecordedEvidence.from_incidents_file(incidents), reasoner, ollama_model)
    keeper = None
    if memory:
        from controller.memory_pg import is_database, open_store

        keeper = HistoryAgent(next(c for c in default_pool() if c.name == "history"), open_store(memory), trust=trust,
                              path=None if is_database(memory) else Path(memory))
    controller = Controller(Router(classifier, registry, calibrator), LocalLink(agents, history=keeper),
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

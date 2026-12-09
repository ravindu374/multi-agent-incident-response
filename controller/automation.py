"""Block 9b - Earned automation: which kinds of fix may run without a person.

A kind of fix (an intent) EARNS automation from its verified record, never from an opinion:
  - it can be undone and is not high risk (those always need a person: controller/policy.py), and
  - in the verified memory it ran on at least MIN_USES incidents, and at least MIN_RATE of them were fixed
    by it (the platform's health checks or an operator's postmortem say so: controller/memory.py).

The system never grants itself automation. `python -m controller automation` reads the memory and writes
config/automation.json; it counts only once a person has reviewed and committed that file (configuration
as code). Two places read the same file: the policy (an unearned fix is planned for a person's approval)
and the execution gateway (mcp_servers/gateway.py: an unearned fix without a person's ticket is refused).
A missing file means nothing has earned automation: every fix asks a person.
"""
from __future__ import annotations

import json
from collections import Counter
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from typing import Iterable

from pydantic import BaseModel, Field

from .plan import INTENTS

FORMAT = "a2a-oncall/earned-automation"
MIN_USES = 20  # the user's bar (2026-12-09): 20+ verified uses ...
MIN_RATE = 0.95  # ... of which 95 %+ fixed the incident
DEFAULT_PATH = Path(__file__).resolve().parent.parent / "config" / "automation.json"


class IntentRecord(BaseModel):
    worked: int = 0  # verified incidents fixed by it (it ran in the stage after which the platform was healthy)
    failed: int = 0  # verified incidents where it ran and the platform was still broken afterwards
    earned: bool = False
    why: str = ""

    @property
    def uses(self) -> int:
        return self.worked + self.failed


class Automation(BaseModel):
    format: str = FORMAT
    min_uses: int = MIN_USES
    min_rate: float = MIN_RATE
    source: str = ""  # where the counts came from (e.g. "models/memory: 842 verified incidents")
    generated_at: str = ""
    intents: dict[str, IntentRecord] = Field(default_factory=dict)

    def earned(self, intent: str) -> bool:
        record = self.intents.get(intent)
        return bool(record and record.earned and always_a_person(intent) is None)

    def why_not(self, intent: str) -> str:
        record = self.intents.get(intent)
        if record is None:
            return "not in the reviewed automation file"
        return record.why

    def save(self, path: Path = DEFAULT_PATH) -> Path:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(self.model_dump(), indent=2) + "\n", encoding="utf-8")
        return path


def always_a_person(intent: str) -> str | None:
    """Why this kind of fix needs a person whatever its record (None: it may earn automation)."""
    spec = INTENTS[intent]
    if spec.risk == "high":
        return "high risk: always a person"
    if not spec.reversible:
        return "cannot be undone: always a person"
    return None


def earn(experiences: Iterable, min_uses: int = MIN_USES, min_rate: float = MIN_RATE, source: str = "") -> Automation:
    """Count each kind of fix's verified record and decide what has earned automation. An incident counts
    once per intent: "worked" if the intent was in the stage that fixed it, else "failed" if it ran."""
    worked, failed, total = Counter(), Counter(), 0
    for e in experiences:
        outcome = getattr(e, "outcome", None)
        if outcome is None:
            continue
        total += 1
        fixed = {a.intent for a in outcome.fixed_by}
        worked.update(fixed)
        failed.update({a.intent for a in outcome.failed} - fixed)
    intents = {}
    for name in INTENTS:
        record = IntentRecord(worked=worked[name], failed=failed[name])
        rate = record.worked / record.uses if record.uses else 0.0
        hard = always_a_person(name)
        if hard:
            record.why = hard
        elif record.uses < min_uses:
            record.why = f"{record.uses} verified uses, fewer than {min_uses}"
        elif rate < min_rate:
            record.why = f"worked {rate:.1%} of {record.uses} verified uses, below {min_rate:.0%}"
        else:
            record.earned, record.why = True, f"worked {rate:.1%} of {record.uses} verified uses"
        intents[name] = record
    return Automation(min_uses=min_uses, min_rate=min_rate, intents=intents,
                      source=f"{source}: {total} verified incidents" if source else f"{total} verified incidents",
                      generated_at=datetime.now(timezone.utc).isoformat(timespec="seconds"))


def load(path: Path | str | None = None) -> Automation:
    """The reviewed file; a missing file means nothing has earned automation."""
    path = Path(path) if path is not None else DEFAULT_PATH
    if not path.exists():
        return Automation(source=f"no file at {path}: nothing has earned automation")
    data = json.loads(path.read_text(encoding="utf-8"))
    if data.get("format") != FORMAT:
        raise ValueError(f"{path} is not an earned-automation file (format {data.get('format')!r})")
    return Automation.model_validate(data)


@lru_cache(maxsize=1)
def default_automation() -> Automation:
    """config/automation.json, read once per process."""
    return load(DEFAULT_PATH)


def nothing_earned() -> Automation:
    return Automation(source="nothing has earned automation")


def everything_earned() -> Automation:
    """Every reversible, not-high-risk fix may run alone (for tests and what-if evaluations)."""
    return Automation(source="everything that may earn it", intents={
        name: IntentRecord(earned=always_a_person(name) is None, why=always_a_person(name) or "assumed")
        for name in INTENTS})

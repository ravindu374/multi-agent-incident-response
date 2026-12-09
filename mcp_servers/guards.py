"""The execution gateway's checks, as plain functions (Block 9b). In order; the first "no" stops the stage.

    1 kill switch    "freeze": nothing runs, not even with a person's approval
    2 allowed        a known kind of fix, a valid target, every param it needs, nothing it does not know,
                     each of the right type (the gateway trusts nothing the caller says about an action)
    3 protected      not on the never-touch list (config/protected.json), whoever approved it
    4 ticket         signed with the gateway's key, not expired, for exactly this run, stage and actions
    5 ledger         this stage has not run before, and this ticket has not been used before
    6 automatic      a stage without a person's approval (a policy ticket) must also pass:
                       kill switch "pause"  automatic fixes are paused: only a person's approval runs
                       the policy's rules   reversible, not high risk, earned automation, not P1 and unsure
                                            (controller/policy.py, checked again here with the ticket's numbers)
                       the speed limit      at most N automatic actions in the last window, M per target
A stage refused only at step 6 could run with a person's approval: the verdict says so
(a_person_may_allow), and the service then asks a person instead of giving up.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field, ValidationError

from controller.automation import Automation
from controller.checks import executable_problems, identifiers
from controller.plan import INTENTS, PARAM_SCHEMAS, PlannedAction, stage_hash
from controller.policy import approval_reasons

from .ledger import Ledger
from .tickets import Ticket, TicketRefused, matches, verify

PROTECTED_FORMAT = "a2a-oncall/protected-targets"
DEFAULT_PROTECTED = Path(__file__).resolve().parent.parent / "config" / "protected.json"
SWITCH_MODES = ("on", "pause", "freeze")
SwitchMode = Literal["on", "pause", "freeze"]


# -- the never-touch list -------------------------------------------------------------------------------

class ProtectedRule(BaseModel):
    intent: str | None = None
    target: str | None = None
    params: dict[str, Any] = Field(default_factory=dict)
    why: str

    def matches(self, action: PlannedAction) -> bool:
        if self.intent is not None and action.intent != self.intent:
            return False
        if self.target is not None and action.target != self.target:
            return False
        ids = identifiers(action)  # pid and pids merged, values as text
        return all(str(value) in ids.get("pid" if key == "pids" else key, []) for key, value in self.params.items())

    def describe(self) -> str:
        what = " ".join(x for x in (self.intent, f"on {self.target}" if self.target else None,
                                    json.dumps(self.params) if self.params else None) if x)
        return f"{what}: {self.why}"


class Protected(BaseModel):
    format: str = PROTECTED_FORMAT
    rules: list[ProtectedRule] = Field(default_factory=list)

    def hit(self, action: PlannedAction) -> ProtectedRule | None:
        return next((r for r in self.rules if r.matches(action)), None)


def load_protected(path: Path | str | None = None) -> Protected:
    path = Path(path) if path is not None else DEFAULT_PROTECTED
    data = json.loads(path.read_text(encoding="utf-8"))
    if data.get("format") != PROTECTED_FORMAT:
        raise ValueError(f"{path} is not a protected-targets file")
    return Protected.model_validate(data)


# -- the kill switch: a file only an operator writes (no MCP tool can change it) --------------------------

def switch_path(state_dir: Path | str) -> Path:
    return Path(state_dir) / "switch.json"


def read_switch(state_dir: Path | str) -> dict[str, Any]:
    path = switch_path(state_dir)
    if not path.exists():
        return {"mode": "on", "by": None, "at": None, "note": "never switched"}
    data = json.loads(path.read_text(encoding="utf-8"))
    if data.get("mode") not in SWITCH_MODES:  # an unreadable switch fails safe
        return {**data, "mode": "freeze", "note": f"unknown mode {data.get('mode')!r}: treated as freeze"}
    return data


def set_switch(state_dir: Path | str, mode: SwitchMode, by: str, note: str = "") -> dict[str, Any]:
    if mode not in SWITCH_MODES:
        raise ValueError(f"mode must be one of {SWITCH_MODES}")
    data = {"mode": mode, "by": by, "note": note, "at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
    path = switch_path(state_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    tmp.replace(path)  # atomic: the gateway never reads half a file
    return data


# -- the speed limit ------------------------------------------------------------------------------------

@dataclass(frozen=True)
class SpeedLimit:
    window_s: float = 600.0
    max_automatic: int = 10  # automatic actions in the window, all targets together
    max_per_target: int = 4  # ... on one component


# -- is the action well formed? --------------------------------------------------------------------------

def _type_problem(name: str, value: Any) -> str | None:
    schema = PARAM_SCHEMAS[name]
    kind = schema["type"]

    def is_int(v):
        return isinstance(v, int) and not isinstance(v, bool)

    if "enum" in schema and value not in schema["enum"]:
        return f"{name} must be one of {schema['enum']}"
    if kind == "integer":
        if not is_int(value):
            return f"{name} must be an integer"
        if "minimum" in schema and value < schema["minimum"]:
            return f"{name} must be at least {schema['minimum']}"
    elif kind == "string":
        if not isinstance(value, str) or len(value) < schema.get("minLength", 0):
            return f"{name} must be a non-empty string"
    elif kind == "array":
        item = schema["items"]["type"]
        ok = is_int if item == "integer" else (lambda v: isinstance(v, str))
        if not isinstance(value, list) or not all(ok(v) for v in value) or len(value) < schema.get("minItems", 0):
            return f"{name} must be a list of {item}s"
    elif kind == "object":
        if not isinstance(value, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in value.items()):
            return f"{name} must map text to text"
    return None


def parse_actions(raw: list[Any], stage: int) -> tuple[list[PlannedAction], list[str]]:
    """The stage's actions, and what is wrong with them (anything wrong: the stage does not run)."""
    actions, problems = [], []
    if not raw:
        return [], ["a stage needs at least one action"]
    for i, item in enumerate(raw, 1):
        try:
            a = PlannedAction.model_validate(item)
        except ValidationError as exc:
            problems.append(f"action {i} is not a valid action: {exc.errors()[0]['msg']}")
            continue
        if a.stage != stage:
            problems.append(f"action {i} belongs to stage {a.stage}, not {stage}")
        spec = INTENTS[a.intent]
        known = {k for group in spec.needs for k in group} | set(spec.optional)
        unknown = sorted(set(a.params) - known)
        if unknown:
            problems.append(f"{a.intent} does not take {', '.join(unknown)}")
        problems += [f"{a.intent}: {p}" for k, v in a.params.items() if k in known and (p := _type_problem(k, v))]
        problems += [f"{a.intent}: {p}" for p in executable_problems(a)]
        actions.append(a)
    return actions, problems


# -- the verdict ------------------------------------------------------------------------------------------

class Verdict(BaseModel):
    allowed: bool
    check: str  # the check that said no, or "all checks passed"
    reasons: list[str] = Field(default_factory=list)
    a_person_may_allow: bool = False  # refused only because no person approved it
    ticket_kind: str | None = None
    operator: str | None = None
    stage_hash: str | None = None


def check_stage(*, token: str | None, run_id: str, incident_id: str, stage: int, raw_actions: list[Any],
                key: str | bytes, switch: dict[str, Any], automation: Automation, protected: Protected,
                ledger: Ledger, limit: SpeedLimit, now: float) -> tuple[Verdict, list[PlannedAction], Ticket | None]:
    """Every check, in order; stops at the first "no". Changes nothing (the caller claims the ledger)."""
    def no(check: str, reasons: list[str], ticket: Ticket | None = None, person: bool = False):
        return (Verdict(allowed=False, check=check, reasons=reasons, a_person_may_allow=person,
                        ticket_kind=ticket.kind if ticket else None, operator=ticket.operator if ticket else None,
                        stage_hash=fingerprint), actions, ticket)

    actions: list[PlannedAction] = []
    fingerprint = None
    if switch["mode"] == "freeze":
        return no("kill switch", [f"all changes are frozen (by {switch.get('by') or 'an operator'}"
                                  f"{': ' + switch['note'] if switch.get('note') else ''})"])
    actions, problems = parse_actions(raw_actions, stage)
    if problems:
        return no("allowed", problems)
    fingerprint = stage_hash(actions)
    hits = [(a, r) for a in actions if (r := protected.hit(a)) is not None]
    if hits:
        return no("protected", [f"{a.intent} on {a.target} {a.params} is protected: {r.why}" for a, r in hits])
    if not token:
        return no("ticket", ["no ticket: every change needs a signed ticket"])
    try:
        ticket = verify(token, key, now=now)
        matches(ticket, run_id, incident_id, stage, actions)
    except TicketRefused as exc:
        return no("ticket", [str(exc)])
    key_ = f"{run_id}:{stage}:{fingerprint}"
    done = ledger.claimed(key_)
    if done is not None:
        return no("ledger", [f"this stage already ran ({done['status']}): it never runs twice"], ticket)
    if ledger.ticket_used(ticket.id):
        return no("ledger", ["this ticket was already used: a ticket is good for one stage, once"], ticket)
    if ticket.kind == "policy":
        if switch["mode"] == "pause":
            return no("kill switch", [f"automatic fixes are paused (by {switch.get('by') or 'an operator'}"
                                      f"{': ' + switch['note'] if switch.get('note') else ''}); a person may approve"],
                      ticket, person=True)
        reasons = approval_reasons(actions, ticket.confidence, ticket.priority, automation)
        if reasons:
            return no("automatic rules", reasons, ticket, person=True)
        recent = ledger.automatic_since(now - limit.window_s)
        if len(recent) + len(actions) > limit.max_automatic:
            return no("speed limit", [f"{len(recent)} automatic actions in the last {limit.window_s / 60:.0f} min; "
                                      f"at most {limit.max_automatic}"], ticket, person=True)
        for target in {a.target for a in actions}:
            same = sum(1 for a in recent if a.get("target") == target) + sum(1 for a in actions if a.target == target)
            if same > limit.max_per_target:
                return no("speed limit", [f"{same} automatic actions on {target} in the last "
                                          f"{limit.window_s / 60:.0f} min; at most {limit.max_per_target}"],
                          ticket, person=True)
    return (Verdict(allowed=True, check="all checks passed", ticket_kind=ticket.kind, operator=ticket.operator,
                    stage_hash=fingerprint, reasons=[f"allowed by {ticket.operator}" if ticket.kind == "person"
                                                     else "automatic: reversible, earned, within the speed limit"]),
            actions, ticket)

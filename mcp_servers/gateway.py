"""The execution gateway: the only door through which a fix can run (Block 9b).

Its callers are the service's executor (plain code, no LLM) and nothing else: the LLM agents can only look
(mcp_servers/evidence.py) and never get a connection to this server. Six tools; two of them change things:

    execute_stage   run ONE stage of a plan: every check (mcp_servers/guards.py), then the ledger claim, the
                    backend, the health check, the audit entry. One tool for a whole stage, not one per kind of
                    fix: approvals are per stage, and separate tools would let a caller run a stage's actions
                    one by one around its approval.
    preview_stage   the same checks without running anything or using the ticket (read-only)
    stage_health    is the platform healthy after what ran for this run (read-only)
    audit_log       the latest decisions, allowed and refused, and whether the hash chain is intact (read-only)
    gateway_status  the kill switch, the speed limit, what has earned automation, the never-touch list (read-only)
    set_kill_switch on / pause / freeze, with a switch order signed with the same key as the tickets (Block 9c:
                    the dashboard's buttons). Audited with who switched it and why.

What it does NOT offer: a tool to change the speed limit, the earned-automation file or the never-touch list.
Those belong to operators (files they edit, review and commit). The kill switch can be flipped two ways: the
`switch` command where the gateway runs, or a signed order from the service.

    python -m mcp_servers.gateway serve --backend simulated --data data/synthetic/dev100 --state state/gateway
    python -m mcp_servers.gateway serve --http --port 8000 --allowed-host gateway ...   # Docker (Block 9c)
    python -m mcp_servers.gateway switch pause --state state/gateway --by ravindu --note "investigating"
    python -m mcp_servers.gateway audit --state state/gateway --verify

The key that signs tickets comes from the environment (A2A_GATEWAY_KEY, or a file named in A2A_GATEWAY_KEY_FILE);
the service passes it to the gateway it starts. Over HTTP every request also needs the token in
A2A_GATEWAY_TOKEN(_FILE). Without a key (or, over HTTP, a token) the gateway does not start.
"""
# No `from __future__ import annotations` here: the MCP SDK reads the tool functions' types at runtime.
import argparse
import json
import sys
import time
from pathlib import Path
from typing import Annotated, Any

from pydantic import BaseModel, Field

from controller.automation import Automation, load as load_automation
from controller.plan import ActionOutcome, PlannedAction

from .backends import ChangeBackend, DryRunChanges
from .guards import (Protected, SpeedLimit, SWITCH_MODES, Verdict, check_stage, load_protected, read_switch,
                     set_switch)
from .ledger import AlreadyClaimed, Ledger
from .tickets import KEY_ENV, TicketRefused, _key_bytes, verify_switch

VERSION = "0.1.0"
INSTRUCTIONS = ("The execution gateway of an incident-response team. execute_stage runs one approved stage of a "
                "remediation plan, and only with a signed ticket; set_kill_switch needs a signed order; every other "
                "tool only reads. Every call, allowed or refused, is written to an append-only audit log.")
TOKEN_ENV = "A2A_GATEWAY_TOKEN"


# -- what the tools return --------------------------------------------------------------------------------

class StageResult(BaseModel):
    ran: bool
    verdict: Verdict
    outcomes: list[ActionOutcome] = Field(default_factory=list)
    healthy: bool | None = None  # after the stage: None when the backend cannot tell (a dry run)
    audit_seq: int


class SwitchResult(BaseModel):
    changed: bool
    switch: dict[str, Any]
    reason: str = ""


class Health(BaseModel):
    healthy: bool | None
    actions_ran: int


class AuditLog(BaseModel):
    chain_intact: bool
    first_broken: int | None = None
    entries: list[dict[str, Any]]


class Status(BaseModel):
    backend: str
    can_change: bool
    switch: dict[str, Any]
    speed_limit: dict[str, float]
    earned_automation: list[str]
    automation_source: str
    protected: list[str]
    counts: dict[str, int]


# -- the gateway, without MCP (the server below only publishes it) ----------------------------------------

def _summary(a: Any) -> str:
    if isinstance(a, PlannedAction):
        return f"{a.intent} on {a.target} {json.dumps(a.params, sort_keys=True)}"
    return json.dumps(a, sort_keys=True, default=str)[:200]


class Gateway:
    def __init__(self, backend: ChangeBackend, state_dir: Path | str, key: str | bytes,
                 automation: Automation | None = None, protected: Protected | None = None,
                 limit: SpeedLimit = SpeedLimit(), clock=time.time):
        _key_bytes(key)  # a key too short to sign safely: refuse to start, not at the first ticket
        self.backend, self.state_dir, self.key, self.limit, self.clock = backend, Path(state_dir), key, limit, clock
        self.automation = automation if automation is not None else load_automation()
        self.protected = protected if protected is not None else load_protected()
        self.ledger = Ledger(self.state_dir / "gateway.db", clock=clock)

    def close(self) -> None:
        self.ledger.close()

    def _check(self, ticket, run_id, incident_id, stage, actions):
        return check_stage(token=ticket, run_id=run_id, incident_id=incident_id, stage=stage, raw_actions=actions,
                           key=self.key, switch=read_switch(self.state_dir), automation=self.automation,
                           protected=self.protected, ledger=self.ledger, limit=self.limit, now=self.clock())

    def _audit(self, tool: str, verdict: Verdict, run_id: str, incident_id: str, stage: int, actions: list,
               **more) -> int:
        return self.ledger.audit({"tool": tool, "allowed": verdict.allowed, "check": verdict.check,
                                  "reasons": verdict.reasons, "run_id": run_id, "incident_id": incident_id,
                                  "stage": stage, "actions": [_summary(a) for a in actions],
                                  "ticket": verdict.ticket_kind, "operator": verdict.operator, **more})

    def preview(self, ticket: str | None, run_id: str, incident_id: str, stage: int, actions: list) -> Verdict:
        return self._check(ticket, run_id, incident_id, stage, actions)[0]

    async def execute(self, ticket: str | None, run_id: str, incident_id: str, stage: int, actions: list) -> StageResult:
        verdict, parsed, t = self._check(ticket, run_id, incident_id, stage, actions)
        if verdict.allowed:
            key = f"{run_id}:{stage}:{verdict.stage_hash}"
            try:  # the claim: two calls for one stage cannot both get past this line
                self.ledger.claim(key, t.id, run_id, incident_id, stage, t.kind, t.operator,
                                  [a.model_dump(mode="json") for a in parsed])
            except AlreadyClaimed:
                verdict = verdict.model_copy(update={"allowed": False, "check": "ledger",
                                                     "reasons": ["this stage or this ticket is already in the ledger"]})
        if not verdict.allowed:
            seq = self._audit("execute_stage", verdict, run_id, incident_id, stage,
                              parsed if len(parsed) == len(actions) else actions)
            return StageResult(ran=False, verdict=verdict, audit_seq=seq)
        try:
            outcomes = await self.backend.run(incident_id, parsed)
        except Exception as exc:  # noqa: BLE001 - recorded: the stage counts as run (it may have done part)
            outcomes = [ActionOutcome(intent=a.intent, status="failed", detail=f"{type(exc).__name__}: {exc}"[:300])
                        for a in parsed]
        ran = [PlannedAction.model_validate(a) for a in self.ledger.actions_ran(run_id)]
        healthy = await self.backend.healthy(incident_id, ran)
        self.ledger.finish(key, [o.model_dump() for o in outcomes], healthy)
        seq = self._audit("execute_stage", verdict, run_id, incident_id, stage, parsed,
                          outcomes=[f"{o.intent}: {o.status}" for o in outcomes], healthy=healthy)
        return StageResult(ran=True, verdict=verdict, outcomes=outcomes, healthy=healthy, audit_seq=seq)

    def set_switch(self, order: str) -> SwitchResult:
        """Flip the kill switch with a signed order (the dashboard's buttons, through the service)."""
        try:
            o = verify_switch(order, self.key, now=self.clock())
            self.ledger.claim_order(o.id)
        except (TicketRefused, AlreadyClaimed) as exc:
            reason = str(exc) if isinstance(exc, TicketRefused) else "this order was already carried out"
            self.ledger.audit({"tool": "set_kill_switch", "allowed": False, "check": "switch order",
                               "reasons": [reason], "run_id": None, "operator": None})
            return SwitchResult(changed=False, switch=read_switch(self.state_dir), reason=reason)
        before = read_switch(self.state_dir)["mode"]
        data = set_switch(self.state_dir, o.mode, o.by, o.note)
        self.ledger.audit({"tool": "set_kill_switch", "allowed": True, "check": "switch order",
                           "reasons": [f"{before} -> {o.mode}" + (f": {o.note}" if o.note else "")],
                           "run_id": None, "operator": o.by, "mode": o.mode})
        return SwitchResult(changed=True, switch=data)

    async def health(self, run_id: str, incident_id: str) -> Health:
        ran = [PlannedAction.model_validate(a) for a in self.ledger.actions_ran(run_id)]
        healthy = await self.backend.healthy(incident_id, ran)
        return Health(healthy=healthy, actions_ran=len(ran))

    def audit_log(self, limit: int = 20, run_id: str | None = None) -> AuditLog:
        ok, broken = self.ledger.verify()
        return AuditLog(chain_intact=ok, first_broken=broken, entries=self.ledger.entries(limit, run_id))

    def status(self) -> Status:
        return Status(backend=self.backend.name, can_change=self.backend.can_change, switch=read_switch(self.state_dir),
                      speed_limit={"window_s": self.limit.window_s, "max_automatic": self.limit.max_automatic,
                                   "max_per_target": self.limit.max_per_target},
                      earned_automation=[i for i in self.automation.intents if self.automation.earned(i)],
                      automation_source=self.automation.source, protected=[r.describe() for r in self.protected.rules],
                      counts=self.ledger.counts())


# -- the MCP server -----------------------------------------------------------------------------------------

def build_server(gateway: Gateway):
    from mcp.server.mcpserver import MCPServer
    from mcp_types import ToolAnnotations

    read_only = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)
    changes = ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=False, openWorldHint=False)
    Id = Annotated[str, Field(min_length=1, max_length=100)]
    Stage = Annotated[int, Field(ge=1, le=20, description="the stage's number in the plan (1, 2, ...)")]
    Ticket = Annotated[str, Field(max_length=4000, description="the signed ticket for exactly this stage")]
    Actions = Annotated[list[dict[str, Any]], Field(max_length=20, description=(
        "the stage's actions as in the RemediationPlan: intent, target, params, risk, rationale, stage"))]

    async def execute_stage(ticket: Ticket, run_id: Id, incident_id: Id, stage: Stage, actions: Actions) -> StageResult:
        return await gateway.execute(ticket, run_id, incident_id, stage, actions)

    def preview_stage(ticket: Ticket, run_id: Id, incident_id: Id, stage: Stage, actions: Actions) -> Verdict:
        return gateway.preview(ticket, run_id, incident_id, stage, actions)

    async def stage_health(run_id: Id, incident_id: Id) -> Health:
        return await gateway.health(run_id, incident_id)

    def audit_log(limit: Annotated[int, Field(ge=1, le=200)] = 20, run_id: str | None = None) -> AuditLog:
        return gateway.audit_log(limit, run_id)

    def gateway_status() -> Status:
        return gateway.status()

    def set_kill_switch(order: Annotated[str, Field(max_length=4000, description=(
            "a switch order signed with the gateway's key (on, pause or freeze; by whom; why)"))]) -> SwitchResult:
        return gateway.set_switch(order)

    server = MCPServer("a2a-oncall-execution-gateway", title="On-call execution gateway", version=VERSION,
                       instructions=INSTRUCTIONS, log_level="WARNING")
    server.add_tool(execute_stage, name="execute_stage", title="Execute one stage", annotations=changes,
                    structured_output=True, description=(
                        "Run one stage of a remediation plan, if every check passes: kill switch, a valid action, "
                        "not protected, a signed ticket for exactly these actions, not run before, and (without a "
                        "person's approval) the automatic rules and the speed limit. Refusals are answers, not errors."))
    server.add_tool(preview_stage, name="preview_stage", title="Preview one stage", annotations=read_only,
                    structured_output=True, description="The same checks as execute_stage; runs nothing, uses no ticket.")
    server.add_tool(stage_health, name="stage_health", title="Health after a run's stages", annotations=read_only,
                    structured_output=True, description="Whether the platform is healthy after what ran for this run.")
    server.add_tool(audit_log, name="audit_log", title="Audit log", annotations=read_only, structured_output=True,
                    description="The latest decisions (newest first), and whether the audit log's hash chain is intact.")
    server.add_tool(gateway_status, name="gateway_status", title="Gateway status", annotations=read_only,
                    structured_output=True, description=(
                        "The kill switch, the speed limit, the kinds of fix that earned automation, the never-touch list."))
    server.add_tool(set_kill_switch, name="set_kill_switch", title="Set the kill switch", structured_output=True,
                    annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True,
                                                openWorldHint=False),
                    description="on (normal), pause (automatic fixes off; a person's approval still runs) or freeze "
                                "(nothing runs). Needs an order signed with the gateway's key; audited.")
    return server


# -- command line -------------------------------------------------------------------------------------------

def backend_for(name: str, data: Path | None) -> ChangeBackend:
    if name == "dryrun":
        return DryRunChanges()
    if data is None:
        raise SystemExit("--backend simulated needs --data (the dataset whose answer key judges health)")
    from oncall.sim_executor import SimulatedChanges  # lab code: the gateway's pretend backend

    return SimulatedChanges(data)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m mcp_servers.gateway", description=__doc__.split("\n\n")[0])
    sub = p.add_subparsers(dest="command", required=True)
    s = sub.add_parser("serve", help="serve the gateway over stdio (the service starts it)")
    s.add_argument("--backend", choices=["dryrun", "simulated"], default="dryrun")
    s.add_argument("--data", type=Path, default=None, help="--backend simulated: the dataset with its answer key")
    s.add_argument("--state", type=Path, default=Path("state/gateway"), help="ledger, audit log and kill switch")
    s.add_argument("--automation", type=Path, default=None, help="earned automation (default config/automation.json)")
    s.add_argument("--protected", type=Path, default=None, help="never-touch list (default config/protected.json)")
    s.add_argument("--window", type=float, default=600.0, help="speed limit window, seconds")
    s.add_argument("--max-automatic", type=int, default=10, help="automatic actions allowed in the window")
    s.add_argument("--max-per-target", type=int, default=4, help="... on one component")
    s.add_argument("--http", action="store_true", help=f"serve over HTTP (Docker) instead of stdio; needs {TOKEN_ENV}")
    s.add_argument("--host", default="0.0.0.0")
    s.add_argument("--port", type=int, default=8000)
    s.add_argument("--allowed-host", action="append", default=[],
                   help="a Host header to accept over HTTP, e.g. gateway (repeatable; localhost always)")
    w = sub.add_parser("switch", help="the kill switch: on (normal), pause (automatic fixes off), freeze (nothing runs)")
    w.add_argument("mode", choices=SWITCH_MODES + ("show",))
    w.add_argument("--state", type=Path, default=Path("state/gateway"))
    w.add_argument("--by", default="operator", help="who switched it (kept with the switch)")
    w.add_argument("--note", default="", help="why")
    a = sub.add_parser("audit", help="print the audit log")
    a.add_argument("--state", type=Path, default=Path("state/gateway"))
    a.add_argument("--limit", type=int, default=20)
    a.add_argument("--run", default=None, help="only this run")
    a.add_argument("--verify", action="store_true", help="check the hash chain")
    args = p.parse_args(argv)

    if args.command == "switch":
        data = read_switch(args.state) if args.mode == "show" else set_switch(args.state, args.mode, args.by, args.note)
        print(json.dumps(data, indent=2))
        return 0
    if args.command == "audit":
        ledger = Ledger(args.state / "gateway.db")
        try:
            for e in reversed(ledger.entries(args.limit, args.run)):
                verdict = "RAN    " if e.get("allowed") else "REFUSED"
                print(f"#{e['seq']:<4} {e['at']}  {verdict} {e.get('run_id')} stage {e.get('stage')} "
                      f"({e.get('ticket') or 'no ticket'}{', ' + e['operator'] if e.get('operator') else ''}) "
                      f"[{e.get('check')}] {'; '.join(e.get('reasons') or [])}")
                for action in e.get("actions") or []:
                    print(f"        {action}")
            if args.verify:
                ok, broken = ledger.verify()
                print("hash chain intact" if ok else f"HASH CHAIN BROKEN at entry #{broken}: the log was edited")
                return 0 if ok else 1
        finally:
            ledger.close()
        return 0

    from .http import MissingSecret, secret_from_env

    try:
        key = secret_from_env(KEY_ENV)
        token = secret_from_env(TOKEN_ENV) if args.http else None
    except MissingSecret as exc:
        print(f"the gateway does not start: {exc} (the service sets the key when it starts the gateway; Docker "
              "mounts both as secrets)", file=sys.stderr)
        return 2
    gateway = Gateway(backend_for(args.backend, args.data), args.state, key,
                      automation=load_automation(args.automation) if args.automation else None,
                      protected=load_protected(args.protected) if args.protected else None,
                      limit=SpeedLimit(args.window, args.max_automatic, args.max_per_target))
    try:
        if args.http:
            from .http import serve

            serve({"/mcp": build_server(gateway)}, token, args.host, args.port,
                  [h if ":" in h else f"{h}:*" for h in args.allowed_host])
        else:
            build_server(gateway).run("stdio")
    finally:
        gateway.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

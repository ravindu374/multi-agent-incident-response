"""Signed execution tickets: how the gateway knows a stage was allowed, and by whom (Block 9b).

A ticket works like a cheque. It names exactly what may be done: one run, one stage, and that stage's
actions by their fingerprint (controller.plan.stage_hash). It says who allowed it: a person (their name and
the approval id) or the policy agent (the plan's confidence and the incident's priority, which the gateway
then checks against its own rules). And it says until when. The service signs it with a secret key it
shares only with the gateway (HMAC-SHA256); the gateway checks the signature. Without the key nobody can
make one up, and changing a single action changes the fingerprint, so the ticket no longer matches.
Each ticket has a unique id and the gateway's ledger accepts it once: it cannot be replayed.

Switch orders (Block 9c) use the same key: the dashboard's kill-switch buttons reach the gateway as a signed
order (on / pause / freeze, by whom, why), so only the service can flip the switch over the network, not
anything else that holds the network token. Each order is good once, for five minutes.

Format: base64url(JSON body) "." base64url(signature), the shape of a JWT without its header. Standard
library only, so the service can sign tickets without the MCP SDK.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import time
import uuid
from typing import Literal

from pydantic import BaseModel, ValidationError

from controller.plan import PlannedAction, stage_hash

KEY_ENV = "A2A_GATEWAY_KEY"  # the shared secret, in the environment of the service and the gateway only
VERSION = 1
TTL_S = 300.0  # a ticket is cashed straight away: five minutes is plenty
MIN_KEY_BYTES = 32


class TicketRefused(ValueError):
    """Not a valid ticket for this stage: malformed, not signed with the key, expired, or for other actions."""


class Ticket(BaseModel):
    v: int = VERSION
    id: str
    kind: Literal["person", "policy"]  # who allowed it: a person's approval, or the policy agent (automatic)
    run_id: str
    incident_id: str
    stage: int
    stage_hash: str
    issued_at: float
    expires_at: float
    operator: str | None = None  # person
    approval_id: str | None = None  # person
    confidence: float | None = None  # policy: how sure the plan is
    priority: str | None = None  # policy: the incident's priority


class SwitchOrder(BaseModel):
    v: int = VERSION
    id: str
    kind: Literal["switch"] = "switch"
    mode: Literal["on", "pause", "freeze"]
    by: str
    note: str = ""
    issued_at: float
    expires_at: float


def new_key() -> str:
    return secrets.token_urlsafe(MIN_KEY_BYTES)


def _key_bytes(key: str | bytes) -> bytes:
    raw = key.encode("utf-8") if isinstance(key, str) else bytes(key)
    if len(raw) < MIN_KEY_BYTES:
        raise ValueError(f"the gateway key must be at least {MIN_KEY_BYTES} bytes (got {len(raw)})")
    return raw


def key_from_env() -> str | None:
    """The key in A2A_GATEWAY_KEY, or in the file A2A_GATEWAY_KEY_FILE names (a Docker secret)."""
    from .http import secret_from_env  # stdlib only

    return secret_from_env(KEY_ENV, required=False)


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _signature(key: bytes, body: str) -> str:
    return _b64(hmac.new(key, body.encode("ascii"), hashlib.sha256).digest())


class Signer:
    """The service's side: writes tickets for stages it was allowed to run."""

    def __init__(self, key: str | bytes, ttl_s: float = TTL_S, clock=time.time):
        self.key, self.ttl_s, self.clock = _key_bytes(key), ttl_s, clock

    def sign(self, ticket: Ticket) -> str:
        body = _b64(json.dumps(ticket.model_dump(exclude_none=True), sort_keys=True, separators=(",", ":")).encode())
        return f"{body}.{_signature(self.key, body)}"

    def _ticket(self, kind: str, run_id: str, incident_id: str, stage: int, actions: list[PlannedAction],
                **who) -> Ticket:
        now = self.clock()
        return Ticket(id=uuid.uuid4().hex, kind=kind, run_id=run_id, incident_id=incident_id, stage=stage,
                      stage_hash=stage_hash(actions), issued_at=now, expires_at=now + self.ttl_s, **who)

    def switch(self, mode: str, by: str, note: str = "") -> str:
        now = self.clock()
        order = SwitchOrder(id=uuid.uuid4().hex, mode=mode, by=by, note=note, issued_at=now, expires_at=now + self.ttl_s)
        body = _b64(json.dumps(order.model_dump(), sort_keys=True, separators=(",", ":")).encode())
        return f"{body}.{_signature(self.key, body)}"

    def person(self, run_id: str, incident_id: str, stage: int, actions: list[PlannedAction], operator: str,
               approval_id: str) -> str:
        return self.sign(self._ticket("person", run_id, incident_id, stage, actions, operator=operator,
                                      approval_id=approval_id))

    def policy(self, run_id: str, incident_id: str, stage: int, actions: list[PlannedAction], confidence: float,
               priority: str) -> str:
        return self.sign(self._ticket("policy", run_id, incident_id, stage, actions, confidence=confidence,
                                      priority=priority))


def _signed_body(token: str, key: str | bytes) -> dict:
    if not isinstance(token, str) or token.count(".") != 1:
        raise TicketRefused("not a ticket (expected body.signature)")
    body, signature = token.split(".")
    if not hmac.compare_digest(signature, _signature(_key_bytes(key), body)):
        raise TicketRefused("the signature does not match: it was not signed with the gateway's key, "
                            "or it was changed after signing")
    try:
        return json.loads(_unb64(body))
    except ValueError as exc:
        raise TicketRefused(f"the body is not valid: {exc}") from exc


def verify_switch(token: str, key: str | bytes, now: float | None = None, leeway_s: float = 5.0) -> SwitchOrder:
    """A kill-switch order, if it is signed with the key and not expired."""
    try:
        order = SwitchOrder.model_validate(_signed_body(token, key))
    except ValidationError as exc:
        raise TicketRefused(f"not a switch order: {exc.errors()[0]['msg']}") from exc
    now = time.time() if now is None else now
    if now > order.expires_at + leeway_s:
        raise TicketRefused(f"the order expired {now - order.expires_at:.0f} s ago")
    return order


def verify(token: str, key: str | bytes, now: float | None = None, leeway_s: float = 5.0) -> Ticket:
    """The gateway's side: the ticket, if it is well formed, signed with the key and not expired."""
    try:
        ticket = Ticket.model_validate(_signed_body(token, key))
    except ValidationError as exc:
        raise TicketRefused(f"the ticket's body is not valid: {exc}") from exc
    if ticket.v != VERSION:
        raise TicketRefused(f"ticket version {ticket.v} is not {VERSION}")
    now = time.time() if now is None else now
    if now > ticket.expires_at + leeway_s:
        raise TicketRefused(f"the ticket expired {now - ticket.expires_at:.0f} s ago")
    if ticket.issued_at > now + leeway_s:
        raise TicketRefused("the ticket was issued in the future")
    if ticket.kind == "person" and not (ticket.operator and ticket.approval_id):
        raise TicketRefused("a person's ticket must name the person and their approval")
    if ticket.kind == "policy" and (ticket.confidence is None or not ticket.priority):
        raise TicketRefused("a policy ticket must carry the plan's confidence and the incident's priority")
    return ticket


def matches(ticket: Ticket, run_id: str, incident_id: str, stage: int, actions: list[PlannedAction]) -> None:
    """Raises TicketRefused unless the ticket is for exactly this run, stage and these actions."""
    if (ticket.run_id, ticket.incident_id, ticket.stage) != (run_id, incident_id, stage):
        raise TicketRefused(f"the ticket is for {ticket.run_id} / {ticket.incident_id} stage {ticket.stage}, "
                            f"not {run_id} / {incident_id} stage {stage}")
    if ticket.stage_hash != stage_hash(actions):
        raise TicketRefused("the ticket is for other actions: their fingerprint differs from what was signed")

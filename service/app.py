"""Block 7a - The HTTP API (FastAPI) in front of the run manager. Interactive docs: /docs (OpenAPI).

    GET  /api/v1/health                    the process is up
    GET  /api/v1/ready                     executor, history mode + memory size, live agents
    GET  /api/v1/incidents                 incidents this service can run (alerts and title only)
    POST /api/v1/runs                      start a run for an incident -> 202
    GET  /api/v1/runs                      runs, newest first (filter: status)
    GET  /api/v1/runs/{id}                 one run: summary, the controller's record, what was executed
    GET  /api/v1/runs/{id}/events          live steps of one run (SSE; replays after Last-Event-ID / ?after=)
    POST /api/v1/runs/{id}/cancel          stop a run
    GET  /api/v1/approvals                 approval requests (filter: status=pending)
    POST /api/v1/approvals/{id}            approve or reject one stage (bound to its stage_hash)
    GET  /api/v1/events                    live steps of every run (SSE), for the dashboard
    GET  /api/v1/agents                    the agent pool: role, tier, model, live state
    GET  /api/v1/stats                     counts and times for the dashboard tiles
    GET  /api/v1/gateway                   the execution gateway: kill switch, what may run alone, never-touch list
    GET  /api/v1/gateway/audit             its audit log (newest first; filter: run_id) and whether the chain holds
    POST /api/v1/gateway/switch            on / pause / freeze (sent to the gateway as a signed order)

SSE is one-way (server -> browser), which is all a live feed needs; decisions go back as ordinary POSTs.
"""
from __future__ import annotations

from contextlib import asynccontextmanager
from typing import Literal

from fastapi import APIRouter, FastAPI, Header, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field, model_validator

from controller.contracts import IncidentReport
from controller.router import priority_of

from .runs import TERMINAL, Approval, BadDecision, EventLog, RunDetail, RunManager, RunSummary, UnknownRun

API_VERSION = "v1"


class StartRun(BaseModel):
    """Run an incident this service knows (incident_id), or one you send in full (incident). Give ONE."""

    model_config = {"json_schema_extra": {"examples": [{"incident_id": "syn-7-00046"}]}}

    incident_id: str | None = None
    incident: IncidentReport | None = None

    @model_validator(mode="after")
    def _one(self) -> StartRun:
        if (self.incident_id is None) == (self.incident is None):
            raise ValueError("give exactly one of incident_id or incident")
        return self


class Decision(BaseModel):
    model_config = {"json_schema_extra": {"examples": [{
        "decision": "approve", "operator": "ravindu",
        "stage_hash": "PASTE the stage_hash from GET /api/v1/approvals?status=pending", "comment": ""}]}}

    decision: Literal["approve", "reject"]
    operator: str = Field(min_length=1, max_length=80)
    stage_hash: str = Field(min_length=1, description="the stage_hash of the actions you approve (from the request)")
    comment: str = Field(default="", max_length=1000)


class SwitchRequest(BaseModel):
    model_config = {"json_schema_extra": {"examples": [{"mode": "pause", "operator": "ravindu",
                                                        "note": "looking into the ingest job"}]}}

    mode: Literal["on", "pause", "freeze"]
    operator: str = Field(min_length=1, max_length=80)
    note: str = Field(default="", max_length=300)


class IncidentItem(BaseModel):
    incident_id: str
    title: str
    opened_at: str | None
    priority: str
    alerts: list[str]


class Page(BaseModel):
    total: int
    items: list


def _sse(log: EventLog, request: Request, after: int):
    async def stream():
        yield "retry: 3000\n\n"  # how long the browser waits before reconnecting
        async for item in log.follow(after=after):
            if await request.is_disconnected():
                return
            if item is None:
                yield ": keep-alive\n\n"
                continue
            yield f"id: {item.id}\nevent: {item.event}\ndata: {item.model_dump_json()}\n\n"
    return StreamingResponse(stream(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


def _after(after: int, last_event_id: str | None) -> int:
    return int(last_event_id) if last_event_id and last_event_id.isdigit() else after


def create_app(manager: RunManager, incidents: dict[str, IncidentReport] | None = None,
               origins: tuple[str, ...] = ("http://localhost:3000", "http://127.0.0.1:3000")) -> FastAPI:
    incidents = incidents or {}

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if hasattr(manager, "open"):  # a durable manager: load what survived the last run, continue it
            await manager.open()
        yield
        if hasattr(manager, "close"):
            await manager.close()

    app = FastAPI(title="a2a-oncall incident service", version="1.0", lifespan=lifespan,
                  description="Runs incidents through the multi-agent controller, streams every step live, and "
                              "asks a person to approve the plans that need it.")
    app.state.manager = manager
    app.add_middleware(CORSMiddleware, allow_origins=list(origins), allow_methods=["GET", "POST"],
                       allow_headers=["*"], expose_headers=["Location"])
    api = APIRouter(prefix=f"/api/{API_VERSION}")

    @api.get("/health")
    async def health():
        return {"status": "ok"}

    @api.get("/ready")
    async def ready():
        registry = manager.controller.registry
        alive = [a for a in registry.agents() if registry.check(a) is None or registry.profile(a).role in
                 ("policy", "history")]
        keeper = getattr(manager.controller.orchestrator.link, "history_agent", None)  # in-process only
        switch = (getattr(manager.executor, "status", None) or {}).get("switch") or {}
        return {"ready": True, "executor": manager.executor.name, "history": manager.controller.history,
                "gateway": switch.get("mode"),  # the kill switch, when stages go through the gateway
                "memory": len(keeper.store) if keeper is not None else None,  # past incidents it can recall
                "durable": getattr(manager, "durable", False),
                "agents": len(registry.agents()), "agents_available": len(alive), "incidents": len(incidents)}

    @api.get("/incidents", response_model=Page)
    async def list_incidents(q: str = "", limit: int = Query(50, ge=1, le=500), offset: int = Query(0, ge=0)):
        found = [r for r in incidents.values()
                 if not q or q.lower() in (r.incident_id + " " + r.title + " " + " ".join(a.detail for a in r.alerts)).lower()]
        items = [IncidentItem(incident_id=r.incident_id, title=r.title, opened_at=r.opened_at, priority=priority_of(r),
                              alerts=[a.name for a in r.alerts]) for r in found[offset:offset + limit]]
        return Page(total=len(found), items=items)

    @api.post("/runs", status_code=202, response_model=RunSummary)
    async def start_run(body: StartRun, request: Request):
        report = body.incident
        if report is None:
            report = incidents.get(body.incident_id)
            if report is None:
                raise HTTPException(404, f"no incident {body.incident_id} (see GET /api/{API_VERSION}/incidents)")
        run = manager.start(report)
        request.state.location = f"/api/{API_VERSION}/runs/{run.id}"
        return run

    @api.get("/runs", response_model=Page)
    async def list_runs(status: str | None = None, limit: int = Query(50, ge=1, le=500), offset: int = Query(0, ge=0)):
        runs = sorted(manager.runs.values(), key=lambda r: r.created_at, reverse=True)
        if status:
            runs = [r for r in runs if r.status == status]
        return Page(total=len(runs), items=runs[offset:offset + limit])

    @api.get("/runs/{run_id}", response_model=RunDetail)
    async def get_run(run_id: str):
        try:
            return manager.detail(run_id)
        except UnknownRun:
            raise HTTPException(404, f"no run {run_id}") from None

    @api.get("/runs/{run_id}/events")
    async def run_events(run_id: str, request: Request, after: int = Query(0, ge=0),
                         last_event_id: str | None = Header(default=None)):
        log = manager.logs.get(run_id)
        if log is None:
            raise HTTPException(404, f"no run {run_id}")
        return _sse(log, request, _after(after, last_event_id))

    @api.post("/runs/{run_id}/cancel", status_code=202, response_model=RunSummary)
    async def cancel_run(run_id: str):
        try:
            run = manager.get(run_id)
        except UnknownRun:
            raise HTTPException(404, f"no run {run_id}") from None
        if run.status in TERMINAL:
            raise HTTPException(409, f"the run is already {run.status}")
        return manager.cancel(run_id)

    @api.get("/approvals", response_model=list[Approval])
    async def list_approvals(status: str | None = None):
        found = sorted(manager.approvals.values(), key=lambda a: a.created_at, reverse=True)
        return [a for a in found if status is None or a.status == status]

    @api.post("/approvals/{approval_id}", response_model=Approval)
    async def decide(approval_id: str, body: Decision):
        try:
            return manager.decide(approval_id, body.decision == "approve", body.operator, body.stage_hash, body.comment)
        except BadDecision as e:
            raise HTTPException(e.status, str(e)) from None

    @api.get("/events")
    async def all_events(request: Request, after: int = Query(0, ge=0),
                         last_event_id: str | None = Header(default=None)):
        return _sse(manager.feed, request, _after(after, last_event_id))

    @api.get("/agents")
    async def agents():
        registry = manager.controller.registry
        out = []
        for agent_id in registry.agents():
            p, s = registry.profile(agent_id), registry.state(agent_id)
            out.append({"agent_id": agent_id, "role": p.role, "tier": p.tier, "domains": p.domains, "model": p.model,
                        "cost_units": p.cost_units, "status": s.status, "in_flight": s.in_flight,
                        "successes": s.successes, "failures": s.failures,
                        "latency_s": None if s.latency_ewma_s is None else round(s.latency_ewma_s, 2)})
        return out

    @api.get("/stats")
    async def stats():
        return manager.stats()

    def gateway():
        executor = manager.executor
        if not hasattr(executor, "set_switch"):
            raise HTTPException(404, "this service runs without the execution gateway (--executor gateway)")
        return executor

    async def asked(call):
        try:
            return await call
        except ConnectionError as e:  # the gateway is down or unreachable
            raise HTTPException(503, f"the execution gateway did not answer: {e}") from e

    @api.get("/gateway")
    async def gateway_status():
        return await asked(gateway().refresh())

    @api.get("/gateway/audit")
    async def gateway_audit(limit: int = Query(50, ge=1, le=200), run_id: str | None = None):
        return await asked(gateway().audit(limit, run_id))

    @api.post("/gateway/switch")
    async def gateway_switch(body: SwitchRequest):
        result = await asked(gateway().set_switch(body.mode, body.operator, body.note))
        if not result.get("changed"):
            raise HTTPException(409, result.get("reason") or "the gateway did not take the order")
        manager.feed.publish("-", "kill_switch", {"mode": body.mode, "operator": body.operator, "note": body.note})
        return result

    @app.middleware("http")
    async def location_header(request: Request, call_next):
        response = await call_next(request)
        location = getattr(request.state, "location", None)
        if location:
            response.headers["Location"] = location
        return response

    app.include_router(api)
    return app

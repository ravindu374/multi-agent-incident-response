"""Run the incident service.

    python -m service --incidents data/synthetic/dev/incidents.jsonl --model models/logreg100.json \
        --calibration models/conformal.json                                  # agents in this process
    ... --executor simulated --data data/synthetic/dev                       # the full loop on synthetic data
    ... --memory models/memory  (or postgres)                                # with the history agent
    ... --memory state/memory --seed-memory models/memory                    # a fresh memory that starts
                                                                             # from what was learned
    ... --evidence mcp                                                       # agents read through MCP
                                                                             # evidence servers
    ... --link a2a                                                           # agents as A2A servers
    ... --executor gateway --gateway-backend simulated --data data/synthetic/dev  # every stage through the
                                                                             # MCP execution gateway (9b)
    ... --evidence mcp --evidence-url http://evidence:8100/mcp         --executor gateway --gateway-url http://gateway:8200/mcp             # the MCP servers in their own
                                                                             # containers (Docker, 9c)

Then open http://127.0.0.1:8000/docs for the interactive API.
"""
from __future__ import annotations

import argparse
from pathlib import Path


def main() -> int:
    p = argparse.ArgumentParser(prog="python -m service")
    p.add_argument("--incidents", type=Path, required=True, help="incidents (and their recorded evidence) to run")
    p.add_argument("--model", type=Path, default=None, help="trained logreg model (default: rules classifier)")
    p.add_argument("--calibration", type=Path, default=None, help="conformal calibration")
    p.add_argument("--link", choices=["local", "a2a"], default="local",
                   help="local: agents in this process; a2a: agents already serving (python -m agents serve)")
    p.add_argument("--memory", default=None, help="local link: the history agent's memory (a folder or 'postgres')")
    p.add_argument("--seed-memory", default=None,
                   help="with --memory: add the incidents it lacks from this memory learned earlier (e.g. "
                        "models/memory) at start; never replaces one, so repeating it is safe")
    p.add_argument("--trust", choices=["local", "global", "off"], default="local")
    p.add_argument("--reasoner", choices=["rules", "ollama"], default="rules", help="local link: the agents' brain")
    p.add_argument("--evidence", choices=["recorded", "mcp"], default="recorded",
                   help="local link: where the agents' tools read: in this process, or one MCP evidence server per "
                        "domain, started as child processes (stdio)")
    p.add_argument("--evidence-url", default=None,
                   help="--evidence mcp: the evidence container (each domain at <url>/<domain>) instead of child "
                        "processes; the token comes from A2A_EVIDENCE_TOKEN or A2A_EVIDENCE_TOKEN_FILE")
    p.add_argument("--tool-choice", choices=["all", "llm"], default="all",
                   help="--reasoner ollama: read every tool of the domain (all), or let the model pick (llm)")
    p.add_argument("--executor", choices=["dryrun", "simulated", "gateway"], default="dryrun",
                   help="dryrun: change nothing; simulated: pretend to run stages, health from the answer key (lab); "
                        "gateway: every stage goes through the MCP execution gateway (signed tickets, checks, audit)")
    p.add_argument("--gateway-backend", choices=["dryrun", "simulated"], default="dryrun",
                   help="--executor gateway: what the gateway runs a stage on (simulated needs --data)")
    p.add_argument("--gateway-state", type=Path, default=Path("state/gateway"),
                   help="--executor gateway: the gateway's ledger, audit log and kill switch")
    p.add_argument("--gateway-url", default=None,
                   help="--executor gateway: the gateway container instead of a child process; token from "
                        "A2A_GATEWAY_TOKEN(_FILE), the ticket key from A2A_GATEWAY_KEY(_FILE)")
    p.add_argument("--data", type=Path, default=None, help="--executor simulated: the dataset with ground truth")
    p.add_argument("--approval-timeout", type=float, default=1800.0, help="seconds before an approval request expires")
    p.add_argument("--durable", type=Path, default=None,
                   help="keep runs across restarts in this folder (LangGraph checkpoints + SQLite); needs LangGraph and "
                        "Python 3.11+, which the Docker image has (docker-compose.app.yml)")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8000)
    args = p.parse_args()

    import httpx
    import uvicorn

    from .app import create_app
    from .runs import RunManager
    from .wiring import build_a2a, build_local

    from mcp_servers.http import MissingSecret, secret_from_env

    if args.evidence_url and args.evidence != "mcp":
        p.error("--evidence-url needs --evidence mcp")
    if args.gateway_url and args.executor != "gateway":
        p.error("--gateway-url needs --executor gateway")

    executor = None
    if args.executor == "simulated":
        if args.data is None:
            p.error("--executor simulated needs --data (the dataset whose answer key judges health)")
        from oncall.sim_executor import SimulatedExecutor  # lab code, only in this demo wiring

        executor = SimulatedExecutor(args.data)
    elif args.executor == "gateway":
        from .gateway_executor import GatewayExecutor

        if args.gateway_url:  # the gateway container: its backend and state are its own business
            try:
                executor = GatewayExecutor.http(args.gateway_url, secret_from_env("A2A_GATEWAY_TOKEN"),
                                                secret_from_env("A2A_GATEWAY_KEY")).start()
            except MissingSecret as e:
                p.error(f"--gateway-url: {e}")
        else:
            if args.gateway_backend == "simulated" and args.data is None:
                p.error("--gateway-backend simulated needs --data (the dataset whose answer key judges health)")
            executor = GatewayExecutor.stdio(args.gateway_backend, args.data, args.gateway_state).start()

    if args.seed_memory and (args.link != "local" or not args.memory):
        p.error("--seed-memory needs --link local and --memory (the memory to fill)")
    if args.evidence != "recorded" and args.link != "local":
        p.error("--evidence is for --link local; A2A agents choose theirs when served (python -m agents serve "
                "--evidence mcp)")
    if args.tool_choice != "all" and args.reasoner != "ollama":
        p.error("--tool-choice llm needs --reasoner ollama (the rule reasoner reads what its rules need)")

    evidence_token = None
    if args.evidence_url:
        try:
            evidence_token = secret_from_env("A2A_EVIDENCE_TOKEN")
        except MissingSecret as e:
            p.error(f"--evidence-url: {e}")

    prepare = None
    if args.link == "a2a":
        http = httpx.AsyncClient(timeout=180.0)
        controller, incidents, prepare = build_a2a(args.incidents, http, args.model, args.calibration)
    else:
        controller, incidents = build_local(args.incidents, args.model, args.calibration, args.memory, args.trust,
                                            args.reasoner, seed_memory=args.seed_memory, evidence=args.evidence,
                                            tool_choice=args.tool_choice, evidence_url=args.evidence_url,
                                            evidence_token=evidence_token)
    if args.durable:
        try:
            from .durable import DurableRunManager
        except ImportError as e:
            p.error(f"--durable is unavailable here ({e}). Run the service in Docker, which has Python 3.11 and "
                    "LangGraph: docker compose -f docker-compose.app.yml up")
        manager = DurableRunManager(controller, executor, state_dir=args.durable,
                                    approval_timeout_s=args.approval_timeout, prepare=prepare)
    else:
        manager = RunManager(controller, executor, approval_timeout_s=args.approval_timeout, prepare=prepare)
    app = create_app(manager, incidents)
    kept = f"survive restarts ({args.durable})" if args.durable else "live in memory (lost on restart)"
    link = controller.orchestrator.link
    keeper = getattr(link, "history_agent", None)
    remembered = f" ({len(keeper.store)} past incidents)" if keeper is not None else ""
    evidence = getattr(link, "evidence", None)
    servers = getattr(evidence, "domains", None)
    where = f" at {args.evidence_url}" if args.evidence_url else ""
    reads = f"; evidence over MCP ({len(servers)} servers{where})" if servers else ""
    print(f"incident service: {len(incidents)} incidents; agents {args.link}{reads}; executor: {manager.executor.name}; "
          f"history {controller.history}{remembered}; runs {kept}\n  API docs: http://{args.host}:{args.port}/docs", flush=True)
    if args.executor == "gateway":
        status = executor.status
        where = args.gateway_url or f"state in {args.gateway_state}"
        print(f"  gateway: kill switch {status['switch']['mode']}; may run alone: "
              f"{', '.join(status['earned_automation']) or 'nothing'}; {where}", flush=True)
    try:
        uvicorn.run(app, host=args.host, port=args.port, log_level="warning")
    finally:
        from agents.tools import close_evidence

        if evidence is not None:
            close_evidence(evidence)  # stops the MCP evidence servers
        if hasattr(executor, "close"):
            executor.close()  # stops the execution gateway
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

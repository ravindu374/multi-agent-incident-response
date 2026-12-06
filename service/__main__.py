"""Run the incident service.

    python -m service --incidents data/synthetic/dev/incidents.jsonl --model models/logreg100.json \
        --calibration models/conformal.json                                  # agents in this process
    ... --executor simulated --data data/synthetic/dev                       # the full loop on synthetic data
    ... --memory models/memory  (or postgres)                                # with the history agent
    ... --memory state/memory --seed-memory models/memory                    # a fresh memory that starts
                                                                             # from what was learned
    ... --link a2a                                                           # agents as A2A servers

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
    p.add_argument("--executor", choices=["dryrun", "simulated"], default="dryrun",
                   help="dryrun: change nothing; simulated: pretend to run stages, health from the answer key (lab)")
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

    executor = None
    if args.executor == "simulated":
        if args.data is None:
            p.error("--executor simulated needs --data (the dataset whose answer key judges health)")
        from oncall.sim_executor import SimulatedExecutor  # lab code, only in this demo wiring

        executor = SimulatedExecutor(args.data)

    if args.seed_memory and (args.link != "local" or not args.memory):
        p.error("--seed-memory needs --link local and --memory (the memory to fill)")

    prepare = None
    if args.link == "a2a":
        http = httpx.AsyncClient(timeout=180.0)
        controller, incidents, prepare = build_a2a(args.incidents, http, args.model, args.calibration)
    else:
        controller, incidents = build_local(args.incidents, args.model, args.calibration, args.memory, args.trust,
                                            args.reasoner, seed_memory=args.seed_memory)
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
    keeper = getattr(controller.orchestrator.link, "history_agent", None)
    remembered = f" ({len(keeper.store)} past incidents)" if keeper is not None else ""
    print(f"incident service: {len(incidents)} incidents; agents {args.link}; executor: {manager.executor.name}; "
          f"history {controller.history}{remembered}; runs {kept}\n  API docs: http://{args.host}:{args.port}/docs")
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

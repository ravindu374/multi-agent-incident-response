# a2a-oncall

[![CI](https://github.com/ravindu374/multi-agent-incident-response/actions/workflows/ci.yml/badge.svg)](https://github.com/ravindu374/multi-agent-incident-response/actions/workflows/ci.yml)

Adaptive, domain-aware routing of production incidents across specialist AI agents that talk over the
[A2A protocol](https://a2a-protocol.org/latest/).

The use case is on-call for a small food-delivery analytics platform. When something breaks, a controller
has to decide which specialist (network, data, infra, security) owns the incident, which others to consult,
and how to learn from verified outcomes. The research questions are about that routing decision. The rest
of the system exists so those decisions can be measured honestly.

> **Status:** the controller (routing, A2A expert agents, cross-checking, the expected-loss optimizer,
> the policy agent, human approval), the experience memory, learned agent trust and the history agent, the
> incident service with its dashboard, durable runs (LangGraph, in Docker), read-only MCP evidence servers and
> the MCP execution gateway are built and tested on synthetic incidents, with rule-based and local-LLM agents
> (Ollama): 391 unit tests
> plus an end-to-end
> smoke test of the Docker setup (the service, the evidence and the gateway containers), run by
> [CI](#continuous-integration) on every push. The Docker sandbox
> is built and its compose file validates, but it has not yet been run end to end (see [Calibration](#calibration)).

## The platform under test

```
orders-api ──(toxiproxy)──► ingest ──(toxiproxy)──► warehouse (Postgres 16) ──► transform (dbt build) ──► metrics-api
 source system            every 15 s, spools        raw → staging → marts        every 30 s, tests          dashboard backend
                          to /spool first                                         gate the mart              (login + revenue)
                  Prometheus + postgres-exporter scrape everything; ops.job_runs records every job run
```

A health oracle judges the platform against SLOs. The main one: the dashboard data is at most 120 s
behind the source. The oracle also checks job success streaks, dashboard availability and p95 latency,
warehouse connection saturation, unexpected use of the ETL credential, and failed-login rate. "Resolved"
always means every check passes, never an LLM's opinion.

## Fault catalogue

The **owner** is the domain whose fix resolves the root cause (remediation-based ownership), not the
place where the symptom appears. Every fault shares a symptom with a fault owned by a different domain,
so the alert text alone never identifies the owner. `tests/test_faults_catalog.py` enforces this.

| id | injected fault | what on-call sees | owner | reference fix (allowlisted action) |
|---|---|---|---|---|
| N1 | 8 s latency on the primary source path (Toxiproxy) | ingest `ReadTimeout`, mart stale | network | `switch_source_endpoint(secondary)` |
| N2 | connection resets on the primary warehouse path | ingest connection errors | network | `switch_warehouse_endpoint(secondary)` |
| N3 | source hostname no longer resolves | ingest `ConnectError` | network | `rollback_service_config(ingest)` |
| D1 | source renames `amount` → `total_amount` | ingest `SchemaMismatch` | data | `set_field_mapping` (high risk) |
| D2 | batch with null amounts + re-sent orders | dbt tests fail, mart stale | data | `quarantine_rows(batch_id)` |
| D3 | maintenance session holds an exclusive lock | ingest lock timeout, dbt timeout | data | `terminate_backend(pid)` |
| D4 | reporting worker leaks connections | "too many clients", saturation | data | `terminate_sessions(app)` |
| D5 | analyst notebook runs CPU-heavy queries | warehouse CPU, slow dashboard | data | `terminate_sessions(app)` |
| I1 | unknown process burns warehouse CPU | warehouse CPU, slow dashboard | infra | `kill_container_process(pids)` |
| I2 | transform memory limit too small | dbt killed (exit 137) | infra | `set_memory_limit(transform, 512)` |
| I3 | ingest spool disk full | ingest `OSError: No space left` | infra | `purge_spool` |
| I4 | bad config deploy | dashboard crash-loops | infra | `rollback_service_config(metrics_api)` |
| S1 | unapproved client bulk-exports with the ETL credential | unexpected client, DB pressure | security | `rotate_db_credential` + `terminate_sessions` |
| S2 | password-guessing client | login-failure spike, slow dashboard | security | `block_ip` |

`python -m oncall faults actions` prints the full action allowlist with risk tiers and the domains
allowed to propose each action.

## Quick start

To run the incident service, its MCP containers and the dashboard step by step (Windows, PowerShell), follow
[RUNNING.md](RUNNING.md). The steps below set up the platform under test.

The stack needs Docker and a few GB of RAM. Use a **GitHub Codespace** (4-core); `.devcontainer/` sets
it up with Docker-in-Docker. Running it on a laptop with Docker Desktop works the same way.

```bash
pip install -e ".[dev]"                 # done automatically in the Codespace
python -m oncall init                   # live runtime configs from runtime/defaults
docker compose --profile lab build      # sandbox images + the toolbox image used by client-side faults
docker compose up -d
python -m oncall health                 # ~1-2 min until every check passes
python -m oncall validate N1            # one episode: inject -> detect -> reference fix -> recover -> revert
python -m oncall validate               # all 14 faults (~60-75 min)
```

Other commands:

```bash
python -m oncall faults list | actions
python -m oncall faults inject D3 [-p key=value]   # break it and leave it broken
python -m oncall watch                              # live incident detection in another terminal
python -m oncall faults fix D3                      # apply the reference fix
python -m oncall faults revert D3 | all
python -m oncall reset                              # back to baseline
python -m unittest discover -s tests -t .           # unit tests (no Docker needed)
```

No Docker? Generate development data and score the controller on it:

```bash
python -m oncall synth --per-fault 30 --seed 7      # 420 labelled incidents in data/synthetic/dev (~1 s)
python -m oncall evaluate --data data/synthetic/dev --split val
```

The generator (`oncall/synth/`) simulates platform state over time and runs it through the real oracle and
incident detector, so alert texts match the sandbox. Every incident gets an evidence bundle (one slice per
expert domain), random variants, red herrings and sometimes missing evidence. It is for development only:
final results must come from sandbox incidents.

Each validation episode appends to `lab/` (git-ignored). `incidents.jsonl` holds what a controller will see
(alerts + evidence). `ground_truth.jsonl` links each incident to the injected fault, its owner and its valid
fixes. `episodes.jsonl` records detection and recovery times, and `actions.jsonl` is the audit log.

## Information barrier

Agents in later phases must not see ground truth. They get no access to `lab/`, the Toxiproxy admin API,
orders-api `/admin/*`, the warehouse superuser, or the toolbox scripts. Their tools measure the system
(latency probes, `pg_stat_activity` via the read-only `agent_ro` role, container stats, logs, Prometheus),
the way a human on-call engineer would. Fault artefacts use neutral names for the same reason.

## Calibration

Some faults depend on the host's speed, so the first `validate` run may need tuning via `-p`:

- **I1 / D5** (CPU): if no alert fires, raise `procs` (I1) or `threads`/`fanout` (D5). The alert usually
  arrives as `DashboardSlow` or a transform timeout.
- **S2**: raise `threads` if the dashboard does not slow down.
- **I2**: `docker update` needs cgroup memory limits. If Docker-in-Docker refuses, run I2 on a plain
  Docker host.

When `validate` shows which alerts each fault really produces, update `symptom_tags` in
`oncall/faults.py` to match.

## Expert agents over A2A

Each expert agent is a real A2A v1.0 server built on the official `a2a-sdk` (JSON-RPC over HTTP). It serves
its Agent Card at `/.well-known/agent-card.json`, takes an `InvestigationTask` as a JSON data part of a
message, and returns an A2A task (submitted -> working -> completed) whose artifact `proposal` holds the
typed `Proposal`. A message without a task is *rejected*; an agent crash *fails* the task.

```bash
pip install -e ".[dev,agents]"
python -m agents serve data/synthetic/dev/incidents.jsonl            # 9 investigators, ports 9301-9341
python -m agents ask data/synthetic/dev/incidents.jsonl --agent data-strong --incident syn-7-00007
```

Then let the controller run a whole incident through the agents (Block 5b, `controller/orchestrator.py`):

```bash
python -m controller deliberate data/synthetic/dev/incidents.jsonl --model models/logreg100.json     --calibration models/conformal.json --incident syn-7-00022
python -m oncall eval-team --data data/synthetic/dev100 --model models/logreg100.json     --calibration models/conformal.json            # the same rounds in-process, scored against ground truth
```

The rounds: the routed agents investigate in parallel (a failed agent is replaced by its fallback).
Every agent the classifier chose must hand in its best fix, and its verdict (owner / unsure / not mine)
says how strongly its own evidence backs it; an invented fix is still dropped by the agent's checks
(an LLM agent first gets one repair turn that shows it why). An LLM call that fails or times out fails
the agent's task, and the domain's fallback agent is asked instead.
A "not mine" pointing to another domain brings that domain in; if nobody claims ownership, the strongest
agent not yet asked is escalated to; finally every proposed fix is cross-checked by the other agents
(supports / contradicts / cannot tell, from their own evidence). Agents never message each other:
everything goes through the controller. `--may-abstain` restores the earlier design, where "not mine"
comes without a fix.

Block 5c then combines all the fixes into one plan (`controller/optimizer.py`): P(domain) from the classifier
moved by the agents' evidence, times P(fix | domain) from how often that kind of agent is right, lowered
for a best guess (agents' self-reported confidence is ignored), then the staged plan with minimum expected loss (risk of each
stage + the chance it is still broken x the cost of calling a human), or "escalate to a human" if that is
cheaper. If the best plan is less than 70% sure, a stronger agent gets a second look first. The policy
agent (`controller/policy.py`, served over A2A) approves, refuses, or asks for a human, and the result is
the `RemediationPlan` an MCP executor receives (`--json` prints it; `python -m controller schema` writes its JSON Schema). A plan the
policy would not let run alone (high risk, cannot be undone, a kind of fix that has not
[earned automation](#the-execution-gateway-block-9b), P1 while unsure) can instead go to
a human for approval (plan kind `approve`: a person checks each stage before it runs), which is cheaper
than a person starting from zero when the agents' fix is likely right; `--no-approval` turns that off.
`eval-team --careless data-fast` makes one agent over-eager to test how well this contains it;
`eval-team --shy data-fast ...` makes agents find the fix and still say "not mine" (what the small LLMs
did), to compare `--may-abstain` with the default.

`ask` discovers the agent from its live card and sends the task over A2A. `controller/wire.py` holds the
wire format and converts every card to the SDK's protobuf `AgentCard` strictly, so the cards stay
spec-compliant (`tests/test_a2a_server.py`).

## Experience memory, learned trust and the history agent (Blocks 6a-6c)

After an incident is closed, `Controller.remember` stores one experience (`controller/memory.py`): the
incident's masked text and an embedding, what every agent proposed and every review said, the plan, and
the **verified** outcome. That outcome is the executor's report (which stages ran, healthy again or not)
plus, only when a person was involved, the operator's postmortem (owner, and whose fix was right). Each
fix is labelled right / wrong / unknown from that alone: a fix nobody tried while the controller fixed the
incident on its own stays unknown. The store is a NumPy matrix + JSON lines with cosine search over a
fixed hashing embedder, so nothing is downloaded or trained.

```bash
python -m oncall remember --data data/synthetic/dev100 --model models/logreg100.json \
    --calibration models/conformal.json --out models/memory      # train split, oldest first (~5 s)
python -m oncall eval-memory --memory models/memory --data data/synthetic/dev100 --model models/logreg100.json
python -m controller memory models/memory --incidents data/synthetic/dev100/incidents.jsonl --incident syn-8-00002
```

`remember` simulates the feedback from ground truth (`oncall/feedback.py`; `--feedback full` = an operator
reviews every incident, `--noise 0.2` = 20% of operator answers wrong) and checks every label against
ground truth. `eval-memory` also hides every past case of the query's own fault (leave-one-fault-out), to
show what the memory finds for a kind of incident it has never seen.

**Learning from it (Block 6b).** With a memory, the controller trusts each agent by its verified record
instead of fixed planning numbers (`controller/trust.py`, `controller/reliability.py`): how often its fix
was right when its domain owned the incident (on the whole memory and, more strongly, on past incidents at
least 0.85 alike), and how much its verdicts and reviews actually say. An agent with no record keeps the
planning numbers. The router uses this to choose agents, the optimizer to weigh their fixes, and "nobody
said *owner*" no longer forces an escalation: the plan's own confidence decides.

```bash
python -m oncall eval-team --data data/synthetic/dev100 --model models/logreg100.json \
    --calibration models/conformal.json --memory models/memory          # read only; memory from train
python -m oncall remember --data data/synthetic/dev100 --model models/logreg100.json \
    --calibration models/conformal.json --trust local --out models/memory-online   # learn as it goes
```

Rule agents, dev100 val (280), memory from train (840), trust only: agent cost per incident 9.89 -> 3.71
with the same loss (3.28) for honest agents; a careless data-fast 3.44 -> 3.29 loss; agents that find the
fix but say "not mine" 4.85 -> 3.39 loss (best possible 3.04). With 20% of operator answers wrong the loss
holds and cost rises (more second looks); at 40% on every incident it breaks down.

**The history agent (Block 6c).** The memory lives behind its own Agent Card and A2A server
(`agents/history_agent.py`, role `history`, port 9361). The controller asks it once per incident, before
routing: it answers with the past incidents at least 0.85 alike (verified owner, the fix that worked, what
each agent said then) and every agent's verified record. The router uses the record; the experts see the
past incidents (an LLM agent in its prompt, a rule agent as "look at these tools first"), shown as kinds of
fix (`map_schema_fields on ingest (mapping)`), never with old ids; the optimizer counts precedent for each
fix (how often this kind of fix resolved similar incidents of that domain, never which domain owns it);
the plan lists the precedents (`RemediationPlan.precedents`, contract 1.3). After the incident, the
controller sends the verified outcome back.

```bash
python -m agents serve data/synthetic/dev/incidents.jsonl --memory models/memory   # experts + policy + history
python -m controller deliberate data/synthetic/dev/incidents.jsonl --model models/logreg100.json \
    --calibration models/conformal.json --incident syn-7-00046                   # asks the history agent first
python -m oncall eval-team --data data/synthetic/dev100 --model models/logreg100.json \
    --calibration models/conformal.json --memory models/memory  [--trust off] [--no-past-cases] [--no-precedent]
```

**In PostgreSQL (Block 6d).** Every command that takes a memory folder also takes `postgres`: the
database whose URL is in the `A2A_MEMORY_DB` environment variable (keep the password there, never in git).
Records go into tables (`controller/memory_schema.sql`: experiences, proposals, reviews, plus the views
`agent_fix_record` and `reviewer_record`), each incident in one transaction, and several programs can share
the memory (each re-reads when another wrote). "Find similar" stays an exact search in Python until
pgvector is installed. Needs `pip install -e ".[db]"`; on Windows the driver uses the libpq of the
PostgreSQL install (Windows Application Control may block the DLL in `psycopg[binary]`).

```powershell
createdb -U postgres a2a_memory                                       # a database of its own
$env:A2A_MEMORY_DB = "postgresql://postgres:YOUR_PASSWORD@localhost:5432/a2a_memory"
python -m oncall remember --data data/synthetic/dev100 --model models/logreg100.json `
    --calibration models/conformal.json --out postgres                  # creates the tables if needed
python -m agents serve data/synthetic/dev/incidents.jsonl --memory postgres   # the history agent on PostgreSQL
python -m controller memory postgres --export-sql models/memory.sql     # or: rows for psql, no driver needed
```

Database tests run only with `A2A_TEST_DB` set to a throwaway database (they wipe it).

`agents serve --memory FOLDER` saves the store after every remembered incident. Rule agents, dev100 val: honest
agent cost 9.89 (no history) -> 3.71 (trust) -> 2.88 (trust + past cases + precedent) at loss 3.28-3.29,
escalations 220 -> 2; learning as it goes from an empty memory, 2.2-2.5 per incident. On fault types the
memory never saw, it finds almost nothing similar (0.28 per incident) and nothing wrong runs.

## The incident service: HTTP API, live feed, human approval (Block 7a)

`service/` puts the controller behind an asynchronous **FastAPI** service. Each incident becomes a
**run** in the background: investigating -> executing, or awaiting a person's approval, or escalated ->
resolved / unresolved (or "planned" when the executor is a dry run). Every step is streamed live over
**Server-Sent Events** (agent asked, answer back, routing, plan, policy decision, approval, stage run,
health check, remembered), numbered so a browser that reconnects replays what it missed
(`Last-Event-ID`). Plans that need a person stop at an **approval** bound to the stage's exact actions
(a fingerprint, `stage_hash`): a decision for other actions is refused, an unanswered request expires
and that stage never runs. After execution, the verified outcome goes to the history agent, the same
learning loop as the command line; a dry run verifies nothing and teaches nothing.

```bash
pip install -e ".[service]"
python -m service --incidents data/synthetic/dev/incidents.jsonl --model models/logreg100.json     --calibration models/conformal.json --memory models/memory     --executor simulated --data data/synthetic/dev        # the full loop on synthetic incidents
# interactive API docs: http://127.0.0.1:8000/docs
```

| endpoint | what it does |
|---|---|
| `POST /api/v1/runs` | start a run for an incident (`{"incident_id": ...}`) -> 202 |
| `GET /api/v1/runs`, `/runs/{id}` | runs, and one run with the controller's record and what was executed |
| `GET /api/v1/runs/{id}/events` | the run's live steps (SSE, with replay) |
| `GET /api/v1/approvals?status=pending` | what waits for a person |
| `POST /api/v1/approvals/{id}` | approve or reject one stage (`decision`, `operator`, `stage_hash`) |
| `GET /api/v1/events` | every run's steps (SSE), for a dashboard |
| `GET /api/v1/agents`, `/stats`, `/incidents`, `/health`, `/ready` | pool, counts (incl. runs still in progress) and times, runnable incidents, probes |

Executors: `dryrun` (default) changes nothing; `simulated` pretends to run stages and judges health from
the synthetic answer key (lab code, wired only in the demo entry point: the service itself never reads
ground truth, `tests/test_controller_isolation.py`). On the real sandbox this slot is the MCP execution
gateway (next blocks). `--link a2a` uses agents already serving (`python -m agents serve ...`). Runs live
in the process for now; surviving a restart comes with durable workflow state (LangGraph checkpoints in
PostgreSQL). No login yet: keep it on localhost.

## The operations dashboard (Block 7b)

![The Operations page: the number of incidents in progress, a metrics strip, the runs, the live activity feed and the incident picker](web/screenshots/operations.png)

`web/` is a **Next.js 16.5 + React 19 + TypeScript + Tailwind 4** dashboard on top of the incident service,
with **shadcn/ui** (Radix) for buttons and form fields. It holds one Server-Sent Events connection to the
service's global feed (shared by every page) and opens a second one per incident page; the browser
reconnects by itself and the service replays what was missed.

| page | what it shows |
|---|---|
| Operations `/` | the number of incidents in progress as the page's one large figure (counted by the service over every run), a metrics strip (needs approval, resolved share, time to plan / resolve, agent calls), the runs, a live activity feed, and "start an incident" |
| Incident `/runs/{id}` | the live timeline next to the record: routing probabilities, each agent's answer and the reviews of it, the plan options with expected loss, the policy agent's reasons, similar past incidents, what was executed; the approval card when a stage waits for a person |
| Approvals `/approvals` | pending stages with their exact actions, root cause and precedents; approve / reject with a name and a comment (sent with the stage's fingerprint); decided ones below |
| Agents `/agents` | the pool from the Agent Cards: role, tier, domain, model, live status, answers, failures, latency; how many are up |
| Gateway `/gateway` | the execution gateway (Block 9c): the kill switch's state in large type with its controls (on / pause / freeze), stages run and refused, what may run alone, what is never touched, the speed limit, and the audit log with its hash-chain check |

| An incident waiting for approval (dark) | The execution gateway (light) |
|---|---|
| ![The incident page: status, the approval card with the exact actions and their risk, the plan and the live timeline](web/screenshots/incident.png) | ![The Gateway page: the kill switch in large type with its controls, then stages run, refused and audit entries](web/screenshots/gateway.png) |

**Design.** The look follows the rules in [`web/DESIGN.md`](web/DESIGN.md), applied to every screen:

- **Type:** Bricolage Grotesque for titles and figures, Public Sans for text, JetBrains Mono for ids and
  actions, served by the app itself (`next/font`, no CDN). Four sizes, each about 3x the one below
  (12 / 16 / 48 / 144 px), and only the extreme weights 200 and 800.
- **Color:** one dominant color (petrol) for structure and one accent (blue) for what is live. Green, amber
  and red appear only where they mean a state (resolved, waiting, failed), always next to a word; the four
  domain colors only inside data marks (dots, probability bars). No purple, no gradients.
- **Layout:** an 8px spacing grid; left-aligned pages split unevenly; metrics in one strip instead of a row
  of tiles; at most one large figure per screen; borders and background steps instead of drop shadows.
- **Components:** the project's own in `web/src/components/ui/` (page header, metrics strip, badges,
  timeline, table cells) and shadcn/ui's Button, Input and Label, restyled to these rules. `DESIGN.md` lists
  them with their import paths, so a new screen reuses them instead of starting over.

```bash
# terminal 1: the service (see above)
python -m service --incidents data/synthetic/dev/incidents.jsonl --model models/logreg100.json     --calibration models/conformal.json --memory models/memory --executor simulated --data data/synthetic/dev
# terminal 2: the dashboard
cd web && npm install && npm run dev        # http://localhost:3000
```

The service URL comes from `NEXT_PUBLIC_API_URL` (default `http://127.0.0.1:8000`); the service allows
`localhost:3000` (CORS). `npm run build` type-checks and builds; `npm run typecheck` only type-checks.
Light and dark follow the system setting; on a phone the metrics wrap and the tables drop their less
important columns.

## Durable runs with LangGraph, in Docker (Block 8)

With `--durable DIR`, each run is a **LangGraph** graph whose state is saved after every step
(`service/durable.py`): history -> route -> deliberate -> plan -> policy -> (approve) -> execute -> learn ->
close. Each node calls one step of the controller (`Controller.step_*`), so the routing, the agents, the
optimizer and the policy agent are unchanged; LangGraph decides what runs next and checkpoints it
(`durability="sync"`: saved before the next step starts).

- **Restarts.** A run stopped mid-step continues from its last saved step; a run waiting for a person is still
  waiting, and the decision resumes it (LangGraph `interrupt` / `Command(resume=...)`). Runs, approvals and
  every event are kept too (`service/store.py`, SQLite), so the feed replays as one unbroken sequence.
- **No fix runs twice.** The execution ledger marks a stage "started" before the executor is called and "done"
  after. A resumed run that finds "started" without "done" does not run it again; the health check decides.
- **The memory starts from what was learned.** The history agent's memory lives in the volume (`/state/memory`).
  `--seed-memory models/memory` adds, at every start, the incidents it does not have yet from the memory built
  on Windows (Block 6a). It never replaces one, so the outcomes verified in Docker are kept, and a restart adds
  nothing twice. `/api/v1/ready` (`memory`) and the dashboard show how many incidents it remembers.

Durable runs need **Python 3.11+**: before 3.11 asyncio cannot hand a context to a task, so LangGraph cannot
give an async node its run context and `interrupt()` fails (CI's 3.10 job found this). LangGraph does not load
on the Windows dev laptop either (Windows Application Control blocks its compiled dependency `ormsgpack`), so
the durable service runs in Docker (Python 3.11), separate from the platform under test:

```bash
python docker/make_secrets.py                               # once: the gateway's key and the MCP tokens (Block 9c)
docker compose -f docker-compose.app.yml up --build -d     # http://127.0.0.1:8000/docs  (SERVICE_PORT=8001 if busy)
docker compose -f docker-compose.app.yml restart service    # waiting approvals and finished runs survive it
docker compose -f docker-compose.app.yml run --rm --no-deps service python -m unittest discover -s tests -t .   # all tests, LangGraph included
docker compose -f docker-compose.app.yml stop               # the volumes keep the state
```

The image pins the versions the code is tested with (`docker/constraints.txt`): a fresh unpinned build once
picked up FastAPI 0.165 + OpenTelemetry 1.46, which do not work together. Without `--durable` (as on Windows)
the service keeps runs in memory; `/api/v1/ready` and the dashboard say which.

## MCP evidence servers (Block 9a)

The agents' read-only tools are served over the [Model Context Protocol](https://modelcontextprotocol.io)
(Python SDK 2.x, protocol 2026-07-28) by `mcp_servers/evidence.py`: one server per domain, started as a child
process and spoken to over stdio, so there is no port and nothing else can connect (in Docker: one container
behind a token on an internal network, see Block 9c).

- **Each agent reaches only its own domains.** An agent's client holds connections only to the servers of the
  domains on its Agent Card, and each server publishes only its own domain's tools (plus the incident's
  logs and job runs). The data agent has no connection to the security server at all.
- **Look, never touch.** Every tool is annotated read-only, takes the incident id and nothing else, and
  declares its exact output type. The client refuses a server that offers any tool not marked read-only.
- **Same answers.** All 16,800 tool calls of the dev100 dataset (1,400 incidents x 12 tools) return exactly
  what the in-process evidence returns, at about 2.5 ms a call. The team evaluation on the 280 validation
  incidents gives identical numbers with `--evidence mcp`.
- **A bug it found.** The first MCP evaluation moved one number between runs (a reviewer's support, 62-64 %).
  Agents in a round ran in parallel and their answers were kept in finishing order, which later steps used to
  break ties. In-process evidence always finished in the same order; real I/O (MCP, A2A, an LLM) does not.
  Answers are now kept in the order the agents were asked, and every run gives the same result.
- **The model picks its evidence** (`--tool-choice llm`, Ollama agents). Instead of being shown every tool's
  result, the model sees the tools as the servers describe them and asks for what it wants. qwen2.5 calls
  them itself (Ollama tool calling); llama3, which has no tool calling, names its picks as JSON. The answer
  step is the same, so comparing the two modes measures the choice of evidence alone.

```bash
pip install -e ".[mcp]"
python -m oncall eval-team --data data/synthetic/dev100 --evidence mcp            # same numbers, through MCP
python -m service --incidents data/synthetic/dev100/incidents.jsonl --evidence mcp
python -m mcp_servers.ask syn-8-00132 "The ingest job is failing. What is wrong?"  # a local model asks the servers
```

The last command lets a local model (qwen2.5:3b) investigate an incident on its own. In the run below it
picked 2 of the 14 tools and named the session that holds the lock, which is the answer key's culprit:

```
qwen2.5:3b may call 14 read-only tools from 4 MCP server(s): probe_paths, incident_logs, job_runs, ...
  -> job_runs  (any server)  <- 8 items
  -> active_queries  (data server)  <- 3 items

answer:
There is an active query (`pid`: 3041) in the `postgres` database that has been running for a long time
(89 seconds), which could be holding locks and causing other queries to timeout. We should terminate this
query or investigate why it's taking so long.
```

Measured with the local models (qwen2.5:3b picks by tool calling, llama3 by JSON) on the same 20 validation
incidents of dev100, evidence over MCP, one run per mode:

| | every tool (`all`) | the model picks (`llm`) |
|---|---|---|
| tools read per answer | 3.66 | 2.01 |
| a correct fix was proposed | 70 % (14) | 85 % (17) |
| wrong fixes, and how many a reviewer caught | 20, 50 % | 16, 69 % |
| approvals a human was asked for with no correct fix in the plan | 4 of 6 | 1 of 6 |
| plans escalated although a correct fix existed | 0 | 2 |
| realized loss per incident (lower is better) | 5.60 | 5.29 |
| LLM time per incident | 43 s | 63 s |

Reading less made the small models more accurate: with only the evidence they asked for in the prompt, they
proposed a correct fix on 3 more incidents and fewer wrong ones. It was slower, because choosing is an extra
LLM conversation before the answer, and here a tool read costs 2.5 ms while an LLM round costs seconds. On
20 incidents one incident is 5 points, and an earlier `all` run on the same incidents gave 75 %, so this is a
lead to confirm on more incidents, not a proof.

## The execution gateway (Block 9b)

`mcp_servers/gateway.py` is the only way a fix can run. It is an MCP server too, but only the service's
executor connects to it (plain code: a child process over stdio on the laptop, its own container in Docker,
Block 9c); the LLM agents can only look. It has one tool that changes things, `execute_stage`, four that only
read (`preview_stage`, `stage_health`, `audit_log`, `gateway_status`), and `set_kill_switch`, which takes only
a signed order. It runs a whole stage or nothing, because approvals are per stage. No tool loosens its rules:
what may run alone and what is never touched come from reviewed files.

- **Signed tickets.** Every stage arrives with a ticket the service signs with a key it shares only with the
  gateway (HMAC-SHA256, `mcp_servers/tickets.py`). The ticket names the run, the stage and a fingerprint of
  the exact actions, who allowed it (a person and their approval, or the policy agent with the plan's
  confidence), and expires after five minutes. A made-up or edited ticket, a ticket for other actions, an
  expired one, or one used twice is refused.
- **Checks, in order** (`mcp_servers/guards.py`): the kill switch; a well-formed action (known kind of fix,
  valid target, every parameter it needs, nothing else, the right types); the never-touch list
  (`config/protected.json`: the monitoring, the operators' address, the superuser); the ticket; the ledger
  (a stage never runs twice). A stage without a person's approval must also pass the policy's rules again
  and the speed limit (10 automatic actions per 10 minutes, 4 per component).
- **Fixes that cannot be undone always need a person** (stopping a session or a process, deleting files),
  however sure the plan is. High-risk fixes too.
- **Earned automation.** A kind of fix may run alone only once it has worked on 20+ verified incidents, 95 %+
  of the time. `python -m controller automation --write` counts that from the experience memory and writes
  `config/automation.json`, which counts only once a person has reviewed and committed it. Today 5 kinds of fix
  have earned it (reroute, restore config, quarantine, resize, block client); `restart_component` has never
  been used, so it always asks a person.
- **Kill switch.** `pause` stops automatic fixes (a person's approval still runs); `freeze` stops everything;
  `on` resumes. Flipped from the dashboard's gateway page, which the service turns into an order signed with
  the gateway's key (used once, written in the audit log), or with `python -m mcp_servers.gateway switch`
  where the gateway's state lives. A switch file the gateway cannot read counts as `freeze`.
- **Audit log.** Every call, allowed or refused, with the reasons and who allowed it. SQLite triggers refuse
  edits and deletes, and each entry carries the hash of the one before, so an edit made behind the gateway's
  back shows up (`python -m mcp_servers.gateway audit --verify`).
- **A refusal is not a dead end.** Before an automatic stage the service asks the gateway for a preview. If
  only a person's yes is missing (automation paused, the speed limit, an unearned kind of fix), the stage goes
  to a person for approval instead. Anything else (frozen, protected, invalid) is recorded as refused.

```bash
python -m service --incidents data/synthetic/dev100/incidents.jsonl \
    --executor gateway --gateway-backend simulated --data data/synthetic/dev100
python -m mcp_servers.gateway switch pause --by ravindu --note "checking the ingest job"
python -m mcp_servers.gateway audit --verify
```

What the stricter rules cost, measured on the 280 validation incidents of dev100 (rule agents, same agent
answers, before and after):

| | before 9b | after 9b |
|---|---|---|
| runs alone (remediate) | 80 % | 49 % |
| a person approves first (approve) | 17 % | 47 % |
| plan contains a correct fix | 96 % | 96 % |
| realized loss per incident | 3.38 | 3.27 |

The price is human work: 47 % of incidents now wait for a yes instead of 17 %, mostly the ones whose only fix
cannot be undone (a stuck or runaway session, a runaway process, a full disk). In the project's cost model
that is even slightly cheaper, because a fix that cannot be undone counts double risk, while a person checking
a ready fix is cheap.

## The MCP servers in Docker (Block 9c)

In Docker the MCP servers leave the service's process and get containers of their own, all from one image:

```
             127.0.0.1:8000 (this PC only)
                     |
   [ service ]  API, controller, agents, signs tickets           networks: default + mcp
       |   \
       |    `--> [ evidence ]  the 4 read-only look servers      network: mcp only, no port
       `-------> [ gateway  ]  checks, runs, writes down          network: mcp only, no port, own volume
```

- **Two walls and a key.** The `mcp` network is `internal`: no published port and no way out, so nothing
  outside Docker can reach the evidence or the gateway container. Inside it, every request needs that
  container's own token (`Authorization: Bearer`, `mcp_servers/http.py`; only `/healthz` is open, for
  Docker's health check), and the gateway still runs a stage only with a ticket signed by the service's key.
  The MCP layer also checks the `Host` header, so a web page cannot trick a browser into talking to it.
- **Secrets are files, not settings.** `python docker/make_secrets.py` makes the ticket key and the two tokens
  once in `state/secrets/` (gitignored, never overwritten). Compose mounts each one only into the containers
  that need it, at `/run/secrets/...`; the code reads `NAME` or `NAME_FILE`, so a secret never shows in
  `docker inspect`. The gateway alone mounts its volume (ledger, audit log, kill switch).
- **The kill switch from the dashboard.** The Gateway page flips it (on / pause / freeze, with a name and a
  reason; freeze asks for a second click). The service signs the order with the gateway's key; the gateway
  checks the signature and the expiry, refuses an order it has seen before, and writes every attempt in the
  audit log. When a fix starts without a person, every page shows a notice saying so, with a link to pause.
- **HTTP on the laptop too.** `--evidence-url` and `--gateway-url` point the service at the containers
  (`python -m service ... --evidence mcp --evidence-url http://evidence:8100/mcp --executor gateway
  --gateway-url http://gateway:8200/mcp`); without them it starts both as child processes, as before.

```bash
python docker/make_secrets.py
docker compose -f docker-compose.app.yml up --build -d
docker compose -f docker-compose.app.yml exec gateway python -m mcp_servers.gateway audit --state /state --verify
cd web && npm run dev                                      # http://localhost:3000/gateway
```

The CI smoke test checks the walls from both sides: the two containers publish no port and sit only on the
internal network; from inside the service container, neither answers without its own token or with the
other's; and with the right token, a ticket or a switch order signed with any other key does nothing
(`docker/gateway_probe.py`).

## Continuous integration

`.github/workflows/ci.yml` runs on every push and pull request:

- **Python tests** on 3.10 (the laptop's version) and 3.12, with the versions the image pins, a throwaway
  PostgreSQL 18 for the memory tests, LangGraph for the durable-run tests (the parts the Windows laptop
  skips) and the MCP SDK, whose tests start real evidence servers as child processes. The durable-run tests need 3.11+, so they run in the 3.12 job (and in the image) and skip on 3.10.
- **Service image + Docker smoke test** (`docker/smoke.py`): builds the image, starts the three containers
  (`docker/compose.ci.yml` on top of `docker-compose.app.yml`) on a small synthetic dataset, checks the walls
  around the MCP containers (see Block 9c), lets an earned low-risk fix resolve by itself, then restarts the
  service container while a high-risk fix waits for approval: the same approval must still be waiting, the
  memory must survive, and approving it must resolve the run. Then it pauses automatic fixes through the API,
  checks that the same kind of fix now waits for a person, switches back on, and checks the gateway's audit
  log (hash chain intact, every ticket and refusal written down).
- **Dashboard build**: `npm ci`, type check, production build.

## Layout

```
docker-compose.yml        the platform under test
sandbox/                  service code: orders_api, ingest, transform (dbt), metrics_api, toolbox, warehouse
runtime/defaults/         deployed (known-good) service configs; live copies are written to runtime/
oncall/                   lab: faults, actions, oracle, incidents, episodes, CLI
controller/               the intelligent controller, built block by block (never imports oncall/)
agents/                   expert agents: evidence tools, reasoners (rules / Ollama), A2A servers (agents/server.py)
service/                  the incident service: FastAPI API, live SSE feed, approvals (Block 7a)
mcp_servers/              MCP servers (Block 9): read-only evidence per domain, the execution gateway (tickets,
                          checks, ledger + audit log), backends, HTTP + tokens for Docker, the local ask demo
config/                   reviewed configuration: earned automation, the gateway's never-touch list
web/                      the operations dashboard (Block 7b): Next.js + TypeScript + Tailwind + shadcn/ui; its
                          design rules in web/DESIGN.md, screenshots in web/screenshots/
docker/                   the image (Blocks 8, 9c): Dockerfile, pinned versions, the secrets maker, the CI
                          smoke test and its probe, the CI compose override
.github/workflows/        CI: tests (+ PostgreSQL, LangGraph, MCP), image + Docker smoke test, dashboard build
agents/cards/             A2A Agent Cards of the default agent pool (python -m controller agents --export agents/cards)
samples/                  hand-written incidents for checking controller intake (not training data)
tests/                    unit tests for the pure logic
```

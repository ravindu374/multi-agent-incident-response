# Running a2a-oncall

Step-by-step commands to run the incident service, its MCP containers and the dashboard on a Windows PC
(PowerShell). On Linux or macOS, use `.venv/bin/python` wherever this guide says `.\.venv\Scripts\python.exe`.
The [README](README.md) explains how each part works; this file is only about running it.

## What runs

```
 browser ──> dashboard (Next.js, localhost:3000)
                │
                ▼
 [ service ]  API + controller + agents          the only part you talk to (127.0.0.1:8000)
     │   └──> [ evidence ]  read-only MCP look servers     private network, token needed
     └──────> [ gateway  ]  the only place a fix runs      private network, token + signed ticket needed
```

In Docker these are three containers made from one image. The dashboard runs outside Docker with `npm`.

## 1. Before the first run (once per PC)

You need:

- **Docker Desktop**, running
- **Python 3.10+** with the project's virtual environment
- **Node.js 20.9+** (CI uses 24) for the dashboard

Install the Python and dashboard dependencies (from the project folder):

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[agents,service,mcp]"
cd web; npm install; cd ..
```

**Data and models.** The Docker setup reads `data/synthetic/dev`, `models/logreg100.json`,
`models/conformal.json` and `models/memory`. None of them are in git. If this PC already has them, skip
this; on a fresh clone, make them (about a minute in total):

```powershell
.\.venv\Scripts\python.exe -m oncall synth --per-fault 30 --seed 7 --out data/synthetic/dev
.\.venv\Scripts\python.exe -m oncall synth --per-fault 100 --seed 8 --out data/synthetic/dev100
.\.venv\Scripts\python.exe -m oncall train --data data/synthetic/dev100 --out models/logreg100.json
.\.venv\Scripts\python.exe -m oncall calibrate --data data/synthetic/dev100 --model models/logreg100.json --out models/conformal.json
.\.venv\Scripts\python.exe -m oncall remember --data data/synthetic/dev100 --model models/logreg100.json --calibration models/conformal.json --out models/memory
```

**Secrets.** These are the gateway's signing key and the two MCP tokens (passwords the containers use with
each other). They are written to `state/secrets/`, which git ignores. Running the command again keeps the
existing files.

```powershell
.\.venv\Scripts\python.exe docker\make_secrets.py
```

## 2. Start the system (Docker)

```powershell
docker compose -f docker-compose.app.yml up --build -d
```

The first build takes a few minutes. Later starts take seconds; drop `--build` unless the code changed.

Check that all three containers are healthy (give them about 20 seconds):

```powershell
docker compose -f docker-compose.app.yml ps
```

You should see exactly three, each marked `(healthy)`: `service`, `evidence` and `gateway`. Only
`service` shows a port (`127.0.0.1:8000->8000/tcp`). The API docs are at http://127.0.0.1:8000/docs.

Start the dashboard in a second PowerShell window:

```powershell
cd web
npm run dev
```

Open **http://localhost:3000**. The sidebar should say "service connected, live", "executor: execution
gateway over MCP" and "kill switch: on".

## 3. Try it

1. **A fix that runs on its own.** On *Operations*, click **Run** on an "IngestJobFailing" incident. It
   resolves in a second or two, and a pop-up says "A fix is running on its own": this kind of fix has
   earned the right to run without asking.
2. **A fix that needs a person.** Run a few other incidents. Risky fixes, or fixes that cannot be undone,
   stop at *Approvals*. Enter your name and approve; the run continues.
3. **The kill switch.** Open *Gateway*, type your name (and a reason if you like), then:
   - **Pause automatic fixes:** nothing runs on its own; every fix waits on *Approvals*.
   - **Freeze everything:** nothing runs at all, not even approved fixes (it asks for a second click).
   - **On:** back to normal.
4. **The audit log.** At the bottom of *Gateway*: every fix and every switch, who allowed it, and
   "Hash chain intact". From the command line:
   ```powershell
   docker compose -f docker-compose.app.yml exec gateway python -m mcp_servers.gateway audit --state /state --verify
   ```
5. **Restart test.** Leave an approval waiting, then restart the service. The approval is still there
   afterwards, with the same id:
   ```powershell
   docker compose -f docker-compose.app.yml restart service
   ```

The kill switch can also be flipped from the command line, inside the gateway container:

```powershell
docker compose -f docker-compose.app.yml exec gateway python -m mcp_servers.gateway switch pause --state /state --by yourname --note "why"
```

## 4. Stop, and start again

| Command | What it does | Kept |
|---|---|---|
| `docker compose -f docker-compose.app.yml stop` | pauses the containers | everything |
| `docker compose -f docker-compose.app.yml down` | removes the containers | runs, approvals, memory, audit log, kill switch |
| `docker compose -f docker-compose.app.yml down -v` | removes the containers and their data | nothing (memory is refilled from `models/memory` at the next start) |

Stop the dashboard with **Ctrl+C** in its window.

To start again, use the same two steps as before (the secrets stay in `state/secrets/`):

```powershell
docker compose -f docker-compose.app.yml up -d
cd web; npm run dev
```

Add `--build` after code changes (a `git pull`, edited Python files, or a new `config/automation.json`:
the reviewed configuration is built into the image).

## 5. Run without Docker (laptop only)

Everything in one process: the gateway and the evidence servers start as child processes. Runs are kept
in memory only, so a restart loses them. Durable runs (LangGraph) work only in Docker, because Windows
Application Control blocks one of LangGraph's compiled parts.

```powershell
.\.venv\Scripts\python.exe -m service --incidents data/synthetic/dev/incidents.jsonl --model models/logreg100.json --calibration models/conformal.json --memory state/memory --seed-memory models/memory --evidence mcp --executor gateway --gateway-backend simulated --data data/synthetic/dev
```

Then start the dashboard as in step 2. `--memory state/memory --seed-memory models/memory` starts from what
was learned but writes new outcomes elsewhere, so `models/memory` stays as it is. Stop with **Ctrl+C**.

## 6. Tests

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -t .
```

About 25 tests are skipped on Windows (LangGraph, PostgreSQL). All of them, LangGraph included, run inside
the image:

```powershell
docker compose -f docker-compose.app.yml run --rm --no-deps service python -m unittest discover -s tests -t .
```

**The Docker smoke test** (what CI runs) uses its own small dataset, its own containers and port 8013, so
it does not touch the running system:

```powershell
.\.venv\Scripts\python.exe -m oncall synth --per-fault 2 --seed 53 --out state/ci-data/synthetic/dev
$env:A2A_DATA="./state/ci-data"; $env:SERVICE_PORT="8013"
docker compose -p smoke -f docker-compose.app.yml -f docker/compose.ci.yml up -d --wait
.\.venv\Scripts\python.exe docker\smoke.py --url http://127.0.0.1:8013 --data state/ci-data/synthetic/dev --project smoke
docker compose -p smoke -f docker-compose.app.yml -f docker/compose.ci.yml down -v
Remove-Item Env:A2A_DATA, Env:SERVICE_PORT
```

The last line matters: while those two variables are set, the normal commands in that window would use
the small dataset and port 8013.

## 7. When something goes wrong

| What you see | Why, and what to do |
|---|---|
| `up` warns `secret file ... does not exist`, then evidence or gateway stops and `up` fails ("dependency failed to start") | The secrets were never made. Run `.\.venv\Scripts\python.exe docker\make_secrets.py` (it also replaces the empty folders Docker left in their place), then `up -d` again. The container log says the same: `docker compose -f docker-compose.app.yml logs evidence`. |
| Port 8000 is already in use | Use another port: `$env:SERVICE_PORT="8001"` before `up`, and `$env:NEXT_PUBLIC_API_URL="http://127.0.0.1:8001"` before `npm run dev`. |
| `npm run dev` says "Another next dev server is already running" | The dashboard from last time is still running: open http://localhost:3000, or stop it with Ctrl+C in its window (or `taskkill /PID <pid> /F` with the PID it prints). |
| The dashboard opened on port 3001 and says "service unreachable" | The service only accepts the dashboard from port 3000. Stop whatever holds 3000 (see above) and start it again. |
| A fourth container with a random name (e.g. `flamboyant_nobel`), exited | It was started straight from the image (the Run button in Docker Desktop, or `docker run`), without the compose setup. Delete it with `docker rm <name>`; always start with `docker compose`. |
| A container is not healthy | Read its log: `docker compose -f docker-compose.app.yml logs gateway` (or `evidence`, `service`). |
| `No module named 'mcp'` or similar on Windows | The command ran with another Python (e.g. conda base). Use `.\.venv\Scripts\python.exe`. |
| The *Gateway* page says the service runs without the execution gateway | The service was started without `--executor gateway` (e.g. an older command). Use the commands above. |
| `npm run dev` created `web/AGENTS.md` | Next.js writes its upgrade reminders there for AI coding tools. It is harmless and git ignores it (`web/.gitignore`); delete it any time. |

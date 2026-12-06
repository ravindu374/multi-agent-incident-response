"""End-to-end smoke test of the service image: the durable service on a small synthetic dataset (CI runs it).

    python docker/smoke.py --url http://127.0.0.1:8000 --data ci-data --container smoke-service

1. ready: durable runs on, history agent on, every agent available
2. an incident with a low-risk fix (fault N1) runs by itself to "resolved" and is remembered
3. an incident with a high-risk fix (fault D1) waits for a person; the CONTAINER IS RESTARTED while it waits;
   afterwards the same approval is still waiting and the memory is still there; approving it resolves the run,
   and its timeline says "recovered" between the request and the decision
4. every run's events are one unbroken sequence 1..n

Standard library only (urllib), so it runs on a bare CI runner. --data is the dataset the service reads; the
smoke test reads its answer key only to pick one incident of each fault.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

TERMINAL = {"resolved", "unresolved", "escalated", "planned", "failed", "cancelled"}


class Api:
    def __init__(self, url: str):
        self.base = url.rstrip("/") + "/api/v1"

    def call(self, path: str, body: dict | None = None, timeout: float = 15.0):
        data = None if body is None else json.dumps(body).encode()
        request = urllib.request.Request(self.base + path, data=data, method="GET" if body is None else "POST",
                                         headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(request, timeout=timeout) as response:
            text = response.read().decode()
        return text if response.headers.get_content_type() == "text/event-stream" else json.loads(text)

    def events(self, run_id: str) -> list[dict]:
        """A finished run's events (its stream closes after "finished")."""
        out = []
        for block in self.call(f"/runs/{run_id}/events", timeout=30).split("\n\n"):
            for line in block.splitlines():
                if line.startswith("data: "):
                    out.append(json.loads(line[len("data: "):]))
        return out


def wait_for(what: str, check, timeout: float = 60.0, every: float = 0.25):
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        try:
            result = check()
            if result:
                return result
        except (urllib.error.URLError, ConnectionError, TimeoutError, json.JSONDecodeError) as e:
            last = e  # the service is (re)starting
        time.sleep(every)
    raise SystemExit(f"FAIL: timed out waiting for {what}" + (f" (last error: {last})" if last else ""))


def ok(message: str) -> None:
    print(f"ok    {message}", flush=True)


def expect(condition: bool, message: str) -> None:
    if not condition:
        raise SystemExit(f"FAIL: {message}")
    ok(message)


def first_of_each_fault(data: Path) -> dict[str, str]:
    found: dict[str, str] = {}
    for line in (data / "ground_truth.jsonl").read_text(encoding="utf-8").splitlines():
        if line.strip():
            t = json.loads(line)
            found.setdefault(t["fault_id"], t["incident_id"])
    return found


def run_status(api: Api, run_id: str) -> str:
    return api.call(f"/runs/{run_id}")["status"]


def finished(api: Api, run_id: str) -> str:
    """The run's final status ("" while it is still going)."""
    status = run_status(api, run_id)
    return status if status in TERMINAL else ""


def pending_for(api: Api, run_id: str) -> list[dict]:
    return [a for a in api.call("/approvals?status=pending") if a["run_id"] == run_id]


def check_events(api: Api, run_id: str) -> list[str]:
    events = api.events(run_id)
    expect([e["id"] for e in events] == list(range(1, len(events) + 1)),
           f"{run_id}: events are one unbroken sequence 1..{len(events)}")
    return [e["event"] for e in events]


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--url", default="http://127.0.0.1:8000")
    p.add_argument("--data", type=Path, required=True, help="the dataset folder the service reads")
    p.add_argument("--container", required=True, help="the service container, restarted mid-run")
    args = p.parse_args()
    api, faults = Api(args.url), first_of_each_fault(args.data)

    ready = wait_for("the service to be ready", lambda: api.call("/ready"), timeout=90)
    expect(ready["durable"] is True, "durable runs are on (LangGraph checkpoints)")
    expect(ready["history"] == "on" and ready["memory"] == 0, "the history agent is on, with an empty memory")
    expect(ready["agents_available"] == ready["agents"], f"all {ready['agents']} agents are available")

    # 2. a low-risk fix runs by itself
    auto = api.call("/runs", {"incident_id": faults["N1"]})["id"]
    status = wait_for(f"{auto} to finish", lambda: finished(api, auto))
    expect(status == "resolved", f"N1 ({faults['N1']}) resolved by itself")
    expect("remembered" in check_events(api, auto), "its verified outcome was remembered")

    # 3. a high-risk fix waits for a person, across a container restart
    held = api.call("/runs", {"incident_id": faults["D1"]})["id"]
    before = wait_for(f"{held} to ask for approval", lambda: pending_for(api, held))
    expect(len(before) == 1 and run_status(api, held) == "awaiting_approval",
           f"D1 ({faults['D1']}) waits for a person: {before[0]['actions'][0]['intent']}")
    print(f"...   restarting container {args.container}", flush=True)
    subprocess.run(["docker", "restart", args.container], check=True, stdout=subprocess.DEVNULL)
    wait_for("the service to come back", lambda: api.call("/ready"), timeout=90)
    after = wait_for("the waiting approval after the restart", lambda: pending_for(api, held))
    expect([a["id"] for a in after] == [before[0]["id"]], f"the same approval ({before[0]['id']}) is still waiting")
    expect(api.call("/ready")["memory"] == 1, "the memory survived the restart")
    api.call(f"/approvals/{after[0]['id']}", {"decision": "approve", "operator": "ci", "comment": "smoke test",
                                               "stage_hash": after[0]["stage_hash"]})
    status = wait_for(f"{held} to finish", lambda: finished(api, held))
    expect(status == "resolved", "approved after the restart, the fix ran and the run resolved")
    names = check_events(api, held)
    expect(names.index("approval_requested") < names.index("recovered") < names.index("approval_decided"),
           "its timeline shows the recovery between the request and the decision")

    # 4. both runs listed, both remembered
    expect(api.call("/ready")["memory"] == 2, "both verified outcomes are in the memory")
    stats = api.call("/stats")
    expect(stats["by_status"] == {"resolved": 2}, "2 runs, both resolved")
    print("smoke test passed", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())

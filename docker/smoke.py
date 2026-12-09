"""End-to-end smoke test of the Docker setup: the durable service, the evidence container and the execution
gateway container, on a small synthetic dataset (CI runs it).

    A2A_DATA=./ci-data IMAGE_TAG=ci docker compose -p smoke -f docker-compose.app.yml -f docker/compose.ci.yml up -d --wait
    python docker/smoke.py --url http://127.0.0.1:8000 --data ci-data/synthetic/dev --project smoke

1. ready: durable runs on, history agent on, every agent available, stages go through the gateway (switch on)
2. walls: the evidence and gateway containers publish no port and sit only on the internal network; from
   inside the service container, neither answers without its own token, and a ticket or a kill-switch order
   signed with any other key does nothing (docker/gateway_probe.py)
3. an incident with an earned, low-risk fix (fault N1) runs by itself to "resolved" and is remembered
4. an incident with a high-risk fix (fault D1) waits for a person; the SERVICE CONTAINER IS RESTARTED while it
   waits; afterwards the same approval is still waiting and the memory is still there; approving it resolves
   the run, and its timeline says "recovered" between the request and the decision
5. the kill switch from the API (as the dashboard does it): paused, the same kind of fix as in 3 waits for a
   person instead; approved, it resolves; switched back on
6. the gateway's audit log: hash chain intact, automatic and approved fixes, the refused probes, both switches
7. every run's events are one unbroken sequence 1..n

Standard library only (urllib), so it runs on a bare CI runner. --data is the dataset the service reads; the
smoke test reads its answer key only to pick incidents of each fault.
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


def docker(*args: str, stdin: str | None = None) -> str:
    return subprocess.run(["docker", *args], input=stdin, capture_output=True, text=True, check=True).stdout


def incidents_of_each_fault(data: Path) -> dict[str, list[str]]:
    found: dict[str, list[str]] = {}
    for line in (data / "ground_truth.jsonl").read_text(encoding="utf-8").splitlines():
        if line.strip():
            t = json.loads(line)
            found.setdefault(t["fault_id"], []).append(t["incident_id"])
    return found


def run_status(api: Api, run_id: str) -> str:
    return api.call(f"/runs/{run_id}")["status"]


def finished(api: Api, run_id: str) -> str:
    """The run's final status ("" while it is still going)."""
    status = run_status(api, run_id)
    return status if status in TERMINAL else ""


def pending_for(api: Api, run_id: str) -> list[dict]:
    return [a for a in api.call("/approvals?status=pending") if a["run_id"] == run_id]


def approve(api: Api, approval: dict) -> None:
    api.call(f"/approvals/{approval['id']}", {"decision": "approve", "operator": "ci", "comment": "smoke test",
                                              "stage_hash": approval["stage_hash"]})


def check_events(api: Api, run_id: str) -> list[dict]:
    events = api.events(run_id)
    expect([e["id"] for e in events] == list(range(1, len(events) + 1)),
           f"{run_id}: events are one unbroken sequence 1..{len(events)}")
    return events


def started_by(events: list[dict]) -> list[str]:
    return [e["data"].get("by") for e in events if e["event"] == "stage_started"]


def check_walls(project: str) -> None:
    """The evidence and gateway containers: no published port, only the internal network, tokens, the key."""
    network = f"{project}_mcp"
    expect(docker("network", "inspect", "-f", "{{.Internal}}", network).strip() == "true",
           f"the {network} network is internal (no way out, no way in from outside Docker)")
    for name in ("evidence", "gateway"):
        container = f"{project}-{name}-1"
        expect(docker("port", container).strip() == "", f"{name}: no port published")
        networks = json.loads(docker("inspect", "-f", "{{json .NetworkSettings.Networks}}", container))
        expect(list(networks) == [network], f"{name}: on the internal network only")
    probe = Path(__file__).with_name("gateway_probe.py").read_text(encoding="utf-8")
    out = json.loads(docker("exec", "-i", f"{project}-service-1", "python", "-", stdin=probe).strip().splitlines()[-1])
    expect(out["gateway_healthz"] == 200 and out["evidence_healthz"] == 200, "/healthz answers without a token")
    expect(out["gateway_without_token"] == 401 and out["evidence_without_token"] == 401,
           "without a token neither MCP container answers (401)")
    expect(out["gateway_with_evidence_token"] == 401 and out["evidence_with_gateway_token"] == 401,
           "each container takes only its own token (401 with the other's)")
    expect(out["gateway_with_its_token"] == 200, "with its token, the gateway answers")
    expect(out["wrong_key"]["ran"] is False and out["wrong_key"]["check"] == "ticket",
           "a ticket signed with any other key runs nothing (refused at the ticket check)")
    expect(out["wrong_key"]["switch_changed"] is False, "a kill-switch order signed with any other key changes nothing")


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--url", default="http://127.0.0.1:8000")
    p.add_argument("--data", type=Path, required=True, help="the dataset folder the service reads")
    p.add_argument("--project", required=True, help="the docker compose project (containers <project>-<name>-1)")
    args = p.parse_args()
    api, faults = Api(args.url), incidents_of_each_fault(args.data)
    service = f"{args.project}-service-1"

    # 1. ready
    ready = wait_for("the service to be ready", lambda: api.call("/ready"), timeout=120)
    expect(ready["durable"] is True, "durable runs are on (LangGraph checkpoints)")
    expect(ready["history"] == "on" and ready["memory"] == 0, "the history agent is on, with an empty memory")
    expect(ready["agents_available"] == ready["agents"], f"all {ready['agents']} agents are available")
    expect("gateway" in ready["executor"] and ready["gateway"] == "on",
           f"stages go through the execution gateway; kill switch on ({ready['executor']})")

    # 2. the walls around the MCP containers
    check_walls(args.project)

    # 3. an earned, low-risk fix runs by itself
    auto = api.call("/runs", {"incident_id": faults["N1"][0]})["id"]
    status = wait_for(f"{auto} to finish", lambda: finished(api, auto))
    expect(status == "resolved", f"N1 ({faults['N1'][0]}) resolved by itself")
    events = check_events(api, auto)
    expect(started_by(events) == ["automatic"], "its stage ran on a policy ticket (by: automatic)")
    expect("remembered" in [e["event"] for e in events], "its verified outcome was remembered")

    # 4. a high-risk fix waits for a person, across a restart of the service container
    held = api.call("/runs", {"incident_id": faults["D1"][0]})["id"]
    before = wait_for(f"{held} to ask for approval", lambda: pending_for(api, held))
    expect(len(before) == 1 and run_status(api, held) == "awaiting_approval",
           f"D1 ({faults['D1'][0]}) waits for a person: {before[0]['actions'][0]['intent']}")
    print(f"...   restarting container {service}", flush=True)
    docker("restart", service)
    wait_for("the service to come back", lambda: api.call("/ready"), timeout=120)
    after = wait_for("the waiting approval after the restart", lambda: pending_for(api, held))
    expect([a["id"] for a in after] == [before[0]["id"]], f"the same approval ({before[0]['id']}) is still waiting")
    expect(api.call("/ready")["memory"] == 1, "the memory survived the restart")
    approve(api, after[0])
    status = wait_for(f"{held} to finish", lambda: finished(api, held))
    expect(status == "resolved", "approved after the restart, the fix ran (person ticket) and the run resolved")
    names = [e["event"] for e in check_events(api, held)]
    expect(names.index("approval_requested") < names.index("recovered") < names.index("approval_decided"),
           "its timeline shows the recovery between the request and the decision")

    # 5. the kill switch, as the dashboard flips it
    switched = api.call("/gateway/switch", {"mode": "pause", "operator": "ci", "note": "smoke test"})
    expect(switched["switch"]["mode"] == "pause" and api.call("/ready")["gateway"] == "pause",
           "paused from the API (a signed order to the gateway)")
    paused = api.call("/runs", {"incident_id": faults["N1"][1]})["id"]
    asked = wait_for(f"{paused} to ask for approval", lambda: pending_for(api, paused))
    expect(len(asked) == 1, f"paused, the same kind of fix ({faults['N1'][1]}) waits for a person instead")
    approve(api, asked[0])
    status = wait_for(f"{paused} to finish", lambda: finished(api, paused))
    expect(status == "resolved", "approved, it ran and the run resolved")
    events = check_events(api, paused)
    refused = [e["data"] for e in events if e["event"] == "gateway_refused"]
    expect([r["check"] for r in refused] == ["kill switch"], "its timeline shows why: the gateway said kill switch")
    expect(started_by(events) == ["ci"], "its stage ran on the person's ticket (by: ci)")
    switched = api.call("/gateway/switch", {"mode": "on", "operator": "ci"})
    expect(switched["switch"]["mode"] == "on", "switched back on")

    # 6. the gateway's audit log
    log = api.call("/gateway/audit?limit=200")
    expect(log["chain_intact"] is True, "the gateway's audit log: hash chain intact")
    entries = log["entries"]
    ran = [e for e in entries if e.get("tool") == "execute_stage" and e["allowed"]]
    expect(sorted(e["ticket"] for e in ran) == ["person", "person", "policy"],
           "3 stages ran: 1 automatic (policy ticket), 2 approved (person tickets)")
    expect(any(e.get("run_id") == "smoke-probe" and not e["allowed"] and e["check"] == "ticket" for e in entries),
           "the probe's ticket is written down, refused")
    switches = [e["allowed"] for e in entries if e.get("tool") == "set_kill_switch"]
    expect(sorted(switches) == [False, True, True], "both switch orders written down, the probe's refused")

    # 7. all runs listed, all remembered
    expect(api.call("/ready")["memory"] == 3, "the 3 verified outcomes are in the memory")
    stats = api.call("/stats")
    expect(stats["by_status"] == {"resolved": 3}, "3 runs, all resolved")
    print("smoke test passed", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""Run inside the service container by docker/smoke.py: what the evidence and gateway containers let in.

    docker exec -i <project>-service-1 python - < docker/gateway_probe.py

It has everything the service has (both tokens, the network), so it shows the locks one at a time:
  - without a token, or with the other container's token, neither container answers (401); /healthz is open
  - with the right token but a ticket signed with any other key, the gateway runs nothing ("ticket")
  - a kill-switch order signed with another key changes nothing
Prints one JSON object.
"""
import asyncio
import json
import urllib.error
import urllib.request

GATEWAY, EVIDENCE = "http://gateway:8200", "http://evidence:8100"
INITIALIZE = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
              "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                         "clientInfo": {"name": "smoke-probe", "version": "0"}}}


def secret(name: str) -> str:
    with open(f"/run/secrets/{name}", encoding="utf-8") as f:
        return f.read().strip()


def status(url: str, token: str | None = None, body: dict | None = None) -> int:
    headers = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    data = None if body is None else json.dumps(body).encode()
    request = urllib.request.Request(url, data=data, headers=headers, method="GET" if body is None else "POST")
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            return response.status
    except urllib.error.HTTPError as e:
        return e.code


async def wrong_key(token: str) -> dict:
    from mcp import Client

    from agents.mcp_client import HttpTarget, client_target
    from controller.plan import INTENTS, PlannedAction
    from mcp_servers.tickets import Signer, new_key

    action = PlannedAction(intent="reroute_connection", target="ingest",
                           params={"route": "source", "endpoint": "secondary"},
                           risk=INTENTS["reroute_connection"].risk, rationale="smoke probe", stage=1)
    other = Signer(new_key())  # a well-formed ticket, signed with a key that is not the gateway's
    ticket = other.policy("smoke-probe", "smoke-probe", 1, [action], 0.99, "P3")
    async with Client(client_target(HttpTarget(f"{GATEWAY}/mcp", token))) as client:
        stage = (await client.call_tool("execute_stage", {
            "ticket": ticket, "run_id": "smoke-probe", "incident_id": "smoke-probe", "stage": 1,
            "actions": [action.model_dump(mode="json")]})).structured_content
        switch = (await client.call_tool("set_kill_switch",
                                         {"order": other.switch("freeze", "smoke-probe")})).structured_content
    return {"ran": stage["ran"], "check": stage["verdict"]["check"], "switch_changed": switch["changed"]}


def main() -> None:
    gateway_token, evidence_token = secret("gateway_token"), secret("evidence_token")
    out = {
        "gateway_healthz": status(f"{GATEWAY}/healthz"),
        "evidence_healthz": status(f"{EVIDENCE}/healthz"),
        "gateway_without_token": status(f"{GATEWAY}/mcp", None, INITIALIZE),
        "gateway_with_evidence_token": status(f"{GATEWAY}/mcp", evidence_token, INITIALIZE),
        "evidence_without_token": status(f"{EVIDENCE}/mcp/data", None, INITIALIZE),
        "evidence_with_gateway_token": status(f"{EVIDENCE}/mcp/data", gateway_token, INITIALIZE),
        "gateway_with_its_token": status(f"{GATEWAY}/mcp", gateway_token, INITIALIZE),
        "wrong_key": asyncio.run(wrong_key(gateway_token)),
    }
    print(json.dumps(out))


main()

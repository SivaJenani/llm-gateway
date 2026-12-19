"""Run from the repository root. Uses only disposable local providers and stores."""

import os
import secrets
import subprocess
import time
from pathlib import Path

import httpx

admin = secrets.token_urlsafe(32)
project = "llm-gateway-drill-" + secrets.token_hex(5)
environment = dict(
    os.environ,
    DRILL_ADMIN_TOKEN=admin,
    METRICS_TOKEN=secrets.token_urlsafe(32),
    TRACE_PORT="18686",
    GRAFANA_PORT="13061",
    PROM_PORT="19061",
)
gateway = "http://127.0.0.1:18061"
grafana = "http://127.0.0.1:13061"


def compose(*args):
    subprocess.run(
        [
            "docker",
            "compose",
            "-p",
            project,
            "-f",
            "docker-compose.drill.yml",
            "-f",
            "docker-compose.monitor.yml",
            *args,
        ],
        env=environment,
        check=True,
        cwd=Path(__file__).resolve().parents[1],
    )


def wait_for(label, condition, seconds=45):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        try:
            if condition():
                print(label, flush=True)
                return
        except httpx.HTTPError:
            pass
        time.sleep(1)
    raise RuntimeError(f"Timed out waiting for {label}")


def run(client):
    def query(expression):
        url = grafana + "/api/datasources/proxy/uid/gateway-prom/api/v1/query"
        return (
            client.get(url, params={"query": expression})
            .raise_for_status()
            .json()["data"]["result"]
        )

    def issue(name, budget=None):
        headers = {"X-Admin-Token": admin}
        team = client.post(
            gateway + "/admin/teams",
            headers=headers,
            json={"name": name, "monthly_budget_usd": budget},
        ).raise_for_status()
        key = client.post(
            gateway + "/admin/keys", headers=headers, json={"team_id": team.json()["id"]}
        ).raise_for_status()
        return {"Authorization": "Bearer " + key.json()["api_key"]}

    def chat(headers):
        return client.post(
            gateway + "/v1/chat/completions",
            headers=headers,
            json={"messages": [{"role": "user", "content": "drill"}], "max_tokens": 1},
        )

    wait_for("Gateway ready", lambda: client.get(gateway + "/ready").status_code == 200)
    wait_for("Grafana scraping both circuits", lambda: len(query("gateway_circuit_open")) == 2)
    headers = issue("outage")
    primary = chat(issue("budget", 0.000001)).raise_for_status().json()
    if primary["gateway"]["provider"] != "ollama":
        raise RuntimeError("Primary failed before injection")
    compose("stop", "primary")
    result = chat(headers).raise_for_status().json()["gateway"]
    if result["provider"] != "ollama_backup" or not result["fallback_used"]:
        raise RuntimeError("Fallback failed")
    print("Primary stopped. Backup served the request.", flush=True)

    def traced():
        traces = (
            client.get("http://127.0.0.1:18686/api/traces", params={"service": "llm-gateway"})
            .raise_for_status()
            .json()["data"]
        )
        for trace in traces:
            attempts = [
                {tag["key"]: tag["value"] for tag in span["tags"]}
                for span in trace["spans"]
                if span["operationName"] == "provider.attempt"
            ]
            if len(attempts) == 2 and any(
                a.get("provider") == "ollama_backup"
                and a.get("fallback_reason")
                and a.get("attempt") == 1
                and a.get("model") == "drill-model"
                for a in attempts
            ):
                return True
        return False

    wait_for("Jaeger received both attempts in one trace", traced)
    wait_for(
        "Grafana shows primary OPEN", lambda: query('gateway_circuit_open{provider="ollama"} == 1')
    )
    wait_for(
        "ProviderDown firing", lambda: query('ALERTS{alertstate="firing",alertname="ProviderDown"}')
    )
    print(grafana + "/d/gateway-overview/gateway-overview", flush=True)
    time.sleep(15)
    compose("stop", "backup")
    if chat(headers).status_code != 502:
        raise RuntimeError("Expected 502 with both providers down")
    expected = {"ProviderDown", "BudgetNearLimit", "GatewayFallbackSpike", "GatewayErrorsHigh"}
    wait_for(
        "All four alerts firing",
        lambda: expected
        <= {item["metric"]["alertname"] for item in query('ALERTS{alertstate="firing"}')},
    )
    compose("up", "-d", "--wait", "primary", "backup")
    wait_for(
        "Primary circuit recovered",
        lambda: query('gateway_circuit_open{provider="ollama"} == 0'),
        65,
    )
    if chat(headers).raise_for_status().json()["gateway"]["provider"] != "ollama":
        raise RuntimeError("Primary did not recover")
    print("Primary serving again.", flush=True)


if __name__ == "__main__":
    compose("build", "gateway")
    try:
        compose("up", "-d", "--wait")
        with httpx.Client(timeout=10, trust_env=False) as client:
            run(client)
    finally:
        compose("down", "-v")

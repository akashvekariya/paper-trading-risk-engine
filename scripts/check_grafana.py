"""Checks the provisioned Grafana through its HTTP API.

* health, datasource connectivity, dashboard and alert rule present;
* every panel query of the dashboard executes without error via /api/ds/query.

Usage: python scripts/check_grafana.py [--url http://127.0.0.1:13000] (reads .env for credentials)
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any

import httpx

ROOT = Path(__file__).resolve().parents[1]


def _env() -> dict[str, str]:
    env = {}
    path = ROOT / (".env" if (ROOT / ".env").exists() else ".env.example")
    for line in path.read_text().splitlines():
        if "=" in line and not line.lstrip().startswith("#"):
            key, value = line.split("=", 1)
            env[key.strip()] = value.strip()
    return env


def _queries(dashboard: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    out = []
    for panel in dashboard["panels"]:
        for tgt in panel.get("targets", []):
            out.append((panel["title"], tgt))
    return out


def check(url: str, user: str, password: str) -> list[str]:
    problems: list[str] = []
    with httpx.Client(base_url=url, auth=(user, password), timeout=10) as http:
        if http.get("/api/health").json().get("database") != "ok":
            problems.append("grafana health not ok")
        ds = http.get("/api/datasources/uid/desk-postgres/health").json()
        if ds.get("status") != "OK":
            problems.append(f"datasource unhealthy: {ds}")
        found = [d["uid"] for d in http.get("/api/search", params={"type": "dash-db"}).json()]
        if "desk-overview" not in found:
            problems.append(f"dashboard missing; found {found}")
        rules = [r["uid"] for r in http.get("/api/v1/provisioning/alert-rules").json()]
        if "desk-drawdown-warning" not in rules:
            problems.append(f"alert rule missing; found {rules}")
        dash = http.get("/api/dashboards/uid/desk-overview").json()["dashboard"]
        for title, tgt in _queries(dash):
            body = {
                "from": "now-24h",
                "to": "now",
                "queries": [{**tgt, "datasource": {"uid": "desk-postgres"}}],
            }
            resp = http.post("/api/ds/query", json=body)
            result = resp.json().get("results", {}).get(tgt["refId"], {})
            if resp.status_code != 200 or result.get("error"):
                problems.append(
                    f"panel '{title}': {resp.status_code} {result.get('error') or resp.text[:200]}"
                )
        print(
            json.dumps(
                {
                    "datasource": ds.get("status"),
                    "dashboards": found,
                    "alert_rules": rules,
                    "panel_queries": len(_queries(dash)),
                }
            )
        )
    return problems


def main() -> int:
    env = _env()
    parser = argparse.ArgumentParser()
    port = os.environ.get("GRAFANA_PORT", env.get("GRAFANA_PORT", "13000"))
    parser.add_argument("--url", default=f"http://127.0.0.1:{port}")
    args = parser.parse_args()
    problems = check(
        args.url, env.get("GRAFANA_ADMIN_USER", "admin"), env.get("GRAFANA_ADMIN_PASSWORD", "")
    )
    for p in problems:
        print("PROBLEM:", p)
    print("grafana check:", "OK" if not problems else f"{len(problems)} problem(s)")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())

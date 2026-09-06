"""Generates grafana/dashboards/desk-overview.json (run: python grafana/build_dashboard.py).

The dashboard is code so panels stay consistent and reviewable; the JSON is committed because
Grafana provisions it from the file.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

DS = {"type": "grafana-postgresql-datasource", "uid": "desk-postgres"}
OUT = Path(__file__).parent / "dashboards" / "desk-overview.json"
DRAWDOWN_LIMIT = 100_000

_next_id = iter(range(1, 1000))


def target(sql: str, fmt: str = "time_series", ref: str = "A") -> dict[str, Any]:
    return {
        "datasource": DS,
        "refId": ref,
        "editorMode": "code",
        "format": fmt,
        "rawQuery": True,
        "rawSql": " ".join(sql.split()),
    }


def panel(
    title: str,
    kind: str,
    grid: tuple[int, int, int, int],
    targets: list[dict[str, Any]],
    *,
    unit: str = "short",
    description: str = "",
    options: dict[str, Any] | None = None,
    field_config: dict[str, Any] | None = None,
) -> dict[str, Any]:
    x, y, w, h = grid
    defaults: dict[str, Any] = {"unit": unit}
    defaults.update(field_config or {})
    return {
        "id": next(_next_id),
        "type": kind,
        "title": title,
        "description": description,
        "datasource": DS,
        "gridPos": {"x": x, "y": y, "w": w, "h": h},
        "targets": targets,
        "fieldConfig": {"defaults": defaults, "overrides": []},
        "options": options or {},
    }


def row(title: str, y: int) -> dict[str, Any]:
    return {
        "id": next(_next_id),
        "type": "row",
        "title": title,
        "collapsed": False,
        "gridPos": {"x": 0, "y": y, "w": 24, "h": 1},
        "panels": [],
    }


def stat(
    title: str, sql: str, grid: tuple[int, int, int, int], unit: str = "short", **kw: Any
) -> dict[str, Any]:
    opts = {
        "reduceOptions": {"calcs": ["lastNotNull"], "values": False},
        "colorMode": "value",
        "graphMode": "area",
    }
    return panel(title, "stat", grid, [target(sql)], unit=unit, options=opts, **kw)


def timeseries(
    title: str, sql: str, grid: tuple[int, int, int, int], unit: str = "currencyUSD", **kw: Any
) -> dict[str, Any]:
    opts = {"legend": {"displayMode": "list", "placement": "bottom"}, "tooltip": {"mode": "multi"}}
    return panel(title, "timeseries", grid, [target(sql)], unit=unit, options=opts, **kw)


DESK = "book = 'DESK' AND $__timeFilter(wall_ts)"

PANELS: list[dict[str, Any]] = [
    row("Desk", 0),
    stat(
        "Desk P&L",
        f"SELECT wall_ts AS time, total::float8 AS pnl FROM pnl_snapshots WHERE {DESK} ORDER BY 1",
        (0, 1, 4, 4),
        "currencyUSD",
    ),
    stat(
        "Drawdown from peak",
        f"SELECT wall_ts AS time, drawdown::float8 AS drawdown FROM pnl_snapshots WHERE {DESK} ORDER BY 1",
        (4, 1, 4, 4),
        "currencyUSD",
        field_config={
            "thresholds": {
                "mode": "absolute",
                "steps": [
                    {"color": "green", "value": None},
                    {"color": "orange", "value": 75_000},
                    {"color": "red", "value": DRAWDOWN_LIMIT},
                ],
            }
        },
    ),
    panel(
        "Kill switch",
        "stat",
        (8, 1, 4, 4),
        [
            target(
                f"SELECT wall_ts AS time, kill_switch AS state FROM pnl_snapshots WHERE {DESK} ORDER BY 1"
            )
        ],
        options={
            "reduceOptions": {"calcs": ["lastNotNull"], "fields": "/.*/", "values": False},
            "colorMode": "background",
        },
        field_config={
            "mappings": [
                {
                    "type": "value",
                    "options": {
                        "ARMED": {"color": "green", "index": 0},
                        "COOLDOWN": {"color": "orange", "index": 1},
                        "HALTED_DAY": {"color": "red", "index": 2},
                        "MANUAL": {"color": "purple", "index": 3},
                    },
                }
            ]
        },
    ),
    stat(
        "Orders (range)",
        "SELECT now() AS time, count(*) AS orders FROM orders WHERE $__timeFilter(wall_created_ts)",
        (12, 1, 4, 4),
    ),
    stat(
        "Fills (range)",
        "SELECT now() AS time, count(*) AS fills FROM fills WHERE $__timeFilter(wall_ts)",
        (16, 1, 4, 4),
    ),
    stat(
        "Risk rejects (range)",
        "SELECT now() AS time, count(*) AS rejects FROM risk_events WHERE decision = 'REJECT' AND $__timeFilter(wall_ts)",
        (20, 1, 4, 4),
    ),
    row("P&L", 5),
    timeseries(
        "Desk P&L: realized, unrealized, fees, funding",
        f"""SELECT wall_ts AS time, total::float8 AS "total", realized::float8 AS "realized",
        unrealized::float8 AS "unrealized", (-fees)::float8 AS "fees (paid)", funding::float8 AS "funding"
        FROM pnl_snapshots WHERE {DESK} ORDER BY 1""",
        (0, 6, 12, 8),
        description="Net P&L = realized + unrealized - fees + funding. Marks are mids.",
    ),
    timeseries(
        "P&L by strategy",
        "SELECT wall_ts AS time, book AS metric, total::float8 AS value FROM pnl_snapshots WHERE book <> 'DESK' AND $__timeFilter(wall_ts) ORDER BY 1",
        (12, 6, 12, 8),
    ),
    row("Exposure and limits", 14),
    timeseries(
        "Gross and net notional",
        f"""SELECT wall_ts AS time, gross_notional::float8 AS "gross", net_notional::float8 AS "net"
        FROM pnl_snapshots WHERE {DESK} ORDER BY 1""",
        (0, 15, 8, 8),
    ),
    timeseries(
        "Desk limit use (%)",
        f"""SELECT wall_ts AS time, gross_util * 100 AS "gross", net_util * 100 AS "net", var_util * 100 AS "VaR 99%"
        FROM pnl_snapshots WHERE {DESK} ORDER BY 1""",
        (8, 15, 8, 8),
        unit="percent",
        field_config={
            "thresholds": {
                "mode": "absolute",
                "steps": [{"color": "green", "value": None}, {"color": "red", "value": 100}],
            },
            "custom": {"thresholdsStyle": {"mode": "line"}},
        },
    ),
    timeseries(
        "Position limit use by instrument (desk, %)",
        "SELECT wall_ts AS time, symbol AS metric, limit_util * 100 AS value FROM position_snapshots WHERE strategy_id = 'DESK' AND $__timeFilter(wall_ts) ORDER BY 1",
        (16, 15, 8, 8),
        unit="percent",
    ),
    row("Orders", 23),
    timeseries(
        "Gateway latency (risk check + persist)",
        """SELECT $__timeGroupAlias(wall_created_ts, '10s'),
        percentile_cont(0.5) WITHIN GROUP (ORDER BY gateway_latency_us) / 1000.0 AS "p50",
        percentile_cont(0.99) WITHIN GROUP (ORDER BY gateway_latency_us) / 1000.0 AS "p99"
        FROM orders WHERE $__timeFilter(wall_created_ts) GROUP BY 1 ORDER BY 1""",
        (0, 24, 8, 8),
        unit="ms",
    ),
    timeseries(
        "Order to venue ack (wall time)",
        """SELECT $__timeGroupAlias(wall_created_ts, '10s'), avg(ack_latency_ms) AS "avg", max(ack_latency_ms) AS "max"
        FROM orders WHERE ack_latency_ms IS NOT NULL AND $__timeFilter(wall_created_ts) GROUP BY 1 ORDER BY 1""",
        (8, 24, 8, 8),
        unit="ms",
    ),
    panel(
        "Rejects by reason",
        "timeseries",
        (16, 24, 8, 8),
        [
            target("""SELECT $__timeGroupAlias(wall_ts, '30s'), reason AS metric, count(*) AS value
        FROM risk_events WHERE decision = 'REJECT' AND $__timeFilter(wall_ts) GROUP BY 1, 2 ORDER BY 1""")
        ],
        field_config={
            "custom": {"drawStyle": "bars", "stacking": {"mode": "normal"}, "fillOpacity": 80}
        },
        options={
            "legend": {"displayMode": "list", "placement": "bottom"},
            "tooltip": {"mode": "multi"},
        },
    ),
    row("Kill switch", 32),
    timeseries(
        "Drawdown vs kill-switch limit",
        f"SELECT wall_ts AS time, drawdown::float8 AS drawdown FROM pnl_snapshots WHERE {DESK} ORDER BY 1",
        (0, 33, 8, 8),
        field_config={
            "thresholds": {
                "mode": "absolute",
                "steps": [
                    {"color": "green", "value": None},
                    {"color": "orange", "value": 75_000},
                    {"color": "red", "value": DRAWDOWN_LIMIT},
                ],
            },
            "custom": {"thresholdsStyle": {"mode": "line+area"}},
        },
    ),
    panel(
        "Kill-switch events",
        "table",
        (8, 33, 16, 8),
        [
            target(
                """SELECT wall_ts AS "time", sim_ts AS "sim time", from_status AS "from", to_status AS "to",
        trigger, round(equity) AS equity, round(drawdown) AS drawdown, detail
        FROM kill_switch_events WHERE $__timeFilter(wall_ts) ORDER BY id DESC""",
                fmt="table",
            )
        ],
    ),
    row("Funding and rejects", 41),
    panel(
        "Perp funding payments",
        "table",
        (0, 42, 12, 7),
        [
            target(
                """SELECT settlement_ts AS "settlement", strategy_id AS strategy, symbol, position_qty AS position,
        rate::float8 AS rate, amount::float8 AS amount FROM funding_payments ORDER BY ledger_seq DESC LIMIT 50""",
                fmt="table",
            )
        ],
    ),
    panel(
        "Reject reasons (range)",
        "bargauge",
        (12, 42, 12, 7),
        [
            target(
                """SELECT reason AS metric, count(*) AS value FROM risk_events
        WHERE decision = 'REJECT' AND $__timeFilter(wall_ts) GROUP BY 1 ORDER BY 2 DESC""",
                fmt="table",
            )
        ],
        options={
            "displayMode": "basic",
            "orientation": "horizontal",
            "reduceOptions": {"calcs": ["lastNotNull"], "fields": "", "values": True},
        },
    ),
]


def dashboard() -> dict[str, Any]:
    return {
        "uid": "desk-overview",
        "title": "Paper Trading Risk Engine",
        "tags": ["desk", "risk"],
        "timezone": "utc",
        "schemaVersion": 39,
        "version": 1,
        "editable": False,
        "refresh": "5s",
        "time": {"from": "now-30m", "to": "now"},
        "panels": PANELS,
        "annotations": {"list": []},
        "templating": {"list": []},
        "description": "Live view of the paper trading risk engine. Time axis is wall-clock (when rows were written).",
    }


if __name__ == "__main__":
    OUT.write_text(json.dumps(dashboard(), indent=2) + "\n")
    print(f"wrote {OUT}")

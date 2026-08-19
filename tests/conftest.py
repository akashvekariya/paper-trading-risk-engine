from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from pathlib import Path

import pytest

from desk.domain.risk.limits import RiskLimits, parse_limits

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="session")
def limits() -> RiskLimits:
    return parse_limits((ROOT / "config" / "risk_limits.toml").read_text())


@pytest.fixture(scope="session")
def replay_session(limits: RiskLimits):  # type: ignore[no-untyped-def]
    """A 30-minute seeded session run in-process (stress event at 08:05)."""
    from desk.marketsim.scenario import Scenario
    from desk.replay import run_session

    scenario = Scenario(
        seed=42, start=datetime(2026, 3, 2, 7, 45, tzinfo=UTC), step_s=1.0, duration_s=1800,
        stress_start_s=1200, stress_duration_s=600,
    )  # fmt: skip
    return asyncio.run(run_session(scenario, limits))

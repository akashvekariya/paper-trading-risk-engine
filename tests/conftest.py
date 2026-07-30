from __future__ import annotations

from pathlib import Path

import pytest

from desk.domain.risk.limits import RiskLimits, parse_limits

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="session")
def limits() -> RiskLimits:
    return parse_limits((ROOT / "config" / "risk_limits.toml").read_text())

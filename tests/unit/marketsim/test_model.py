from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

from desk.domain.enums import Regime
from desk.domain.instruments import INSTRUMENTS
from desk.marketsim.model import MarketModel
from desk.marketsim.scenario import Scenario

START = datetime(2026, 3, 2, 7, 52, tzinfo=UTC)


def scenario(seed: int = 42) -> Scenario:
    return Scenario(
        seed=seed, start=START, step_s=1.0, duration_s=1500.0, stress_start_s=600.0,
        stress_duration_s=300.0,
    )  # fmt: skip


def run(sc: Scenario) -> list[list]:
    return list(MarketModel(sc).run())


def test_same_seed_same_path_different_seed_different_path() -> None:
    a, b, c = run(scenario(1)), run(scenario(1)), run(scenario(2))
    assert a == b
    assert a != c


def test_quotes_are_on_tick_and_ordered() -> None:
    steps = run(scenario())
    assert len(steps) == 1500
    for quotes in steps[:50]:
        assert [q.symbol for q in quotes] == ["FUTA", "FUTB", "PERPX", "ETFX"]
        for q in quotes:
            inst = INSTRUMENTS[q.symbol]
            assert inst.is_on_tick(q.bid)
            assert q.ask > q.bid
            assert inst.is_on_tick(q.ask)
    assert steps[1][0].ts > steps[0][0].ts


def _avg_spread_ticks(steps: list[list], symbol: str, lo: int, hi: int) -> float:
    tick = INSTRUMENTS[symbol].tick_size
    vals = [(q.ask - q.bid) / tick for qs in steps[lo:hi] for q in qs if q.symbol == symbol]
    return float(sum(vals) / len(vals))


def test_stress_event_widens_spreads_and_crashes_prices() -> None:
    steps = run(scenario())
    assert all(q.regime is Regime.STRESS and q.stress_event for q in steps[700])
    for sym in ("FUTA", "PERPX", "ETFX"):
        assert _avg_spread_ticks(steps, sym, 650, 850) > 3 * _avg_spread_ticks(steps, sym, 100, 500)
    before = {q.symbol: q.mid for q in steps[598]}
    after = {q.symbol: q.mid for q in steps[898]}
    assert after["PERPX"] < before["PERPX"] * Decimal("0.97")
    # FUTB underperforms FUTA in the dislocation
    ret_a = after["FUTA"] / before["FUTA"]
    ret_b = after["FUTB"] / before["FUTB"]
    assert ret_b < ret_a


def test_perp_funding_turns_negative_in_stress() -> None:
    steps = run(scenario())
    perp = [q for qs in steps for q in qs if q.symbol == "PERPX"]
    assert all(q.funding_rate is not None for q in perp)
    assert perp[100].funding_rate is not None
    assert perp[880].funding_rate is not None
    assert perp[880].funding_rate < 0 < perp[100].funding_rate
    assert all(q.funding_rate is None for qs in steps for q in qs if q.symbol != "PERPX")

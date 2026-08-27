from __future__ import annotations

from desk.domain.risk.limits import RiskLimits
from desk.risk.calibrate import full_size_notionals, main, rows


def test_calibration_matches_configured_limits(limits: RiskLimits) -> None:
    table = {r.name: r for r in rows(limits)}
    gross = table["max_gross_notional"]
    assert abs(gross.suggested - gross.configured) / gross.configured < 0.05
    assert table["drawdown_limit"].suggested == table["drawdown_limit"].configured
    floor = table["var_limit (floor)"]
    assert floor.suggested <= floor.configured  # the budget covers every strategy at full size
    for sym in ("FUTA", "FUTB", "PERPX"):
        r = table[f"max_position {sym}"]
        assert r.configured >= 0.9 * r.suggested


def test_full_size_spread_book_is_dollar_neutral() -> None:
    full = full_size_notionals()
    assert full["FUTA"] == -full["FUTB"]


def test_main_prints(capsys) -> None:  # type: ignore[no-untyped-def]
    main()
    assert "max_gross_notional" in capsys.readouterr().out

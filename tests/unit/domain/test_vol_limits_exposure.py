from __future__ import annotations

import math
from decimal import Decimal

import pytest
from pydantic import ValidationError

from desk.domain.enums import Side
from desk.domain.instruments import ETFX, FUTA, get_instrument
from desk.domain.models import OrderRequest
from desk.domain.risk.exposure import Book, gross_notional, net_notional, z_score
from desk.domain.risk.limits import RiskLimits, parse_limits
from desk.domain.vol import EwmaCov, EwmaVol, lambda_from_halflife, scale_cov
from tests.conftest import ROOT


def test_lambda_from_halflife() -> None:
    lam = lambda_from_halflife(10)
    assert lam**10 == pytest.approx(0.5)
    with pytest.raises(ValueError, match="positive"):
        lambda_from_halflife(0)


def test_ewma_vol_and_prior() -> None:
    vol = EwmaVol(lam=0.5)
    assert vol.sigma is None
    assert vol.sigma_or(0.3, min_obs=2) == 0.3
    vol = vol.update(0.02).update(0.0)
    assert vol.sigma == pytest.approx(math.sqrt(0.5 * 0.0004))
    assert vol.sigma_or(0.3, min_obs=2) == pytest.approx(vol.sigma)


def test_ewma_cov_and_scaling() -> None:
    cov = EwmaCov(lam=0.5, symbols=("A", "B")).update([0.01, -0.01]).update([0.0, 0.0])
    assert cov.cov is not None
    assert cov.cov[0][1] == pytest.approx(-0.00005)
    assert scale_cov(cov.cov, 2)[0][0] == pytest.approx(0.0001)
    with pytest.raises(ValueError, match="length"):
        cov.update([0.1])


def test_instrument_helpers() -> None:
    assert FUTA.notional(-2, Decimal("5000")) == Decimal("500000")
    assert FUTA.round_price(Decimal("5000.13")) == Decimal("5000.25")
    assert FUTA.floor_price(Decimal("5000.24")) == Decimal("5000.00")
    assert FUTA.ceil_price(Decimal("5000.01")) == Decimal("5000.25")
    assert not FUTA.is_on_tick(Decimal("5000.1"))
    assert FUTA.fee(2, Decimal("5000"), maker=False) == Decimal("2.20")
    assert ETFX.fee(1000, Decimal("100"), maker=True) == Decimal("-2.0")
    with pytest.raises(KeyError):
        get_instrument("XXX")


def test_order_request_validation() -> None:
    base = {"client_order_id": "c", "strategy_id": "s", "symbol": "ETFX", "side": "BUY", "qty": 1}
    with pytest.raises(ValidationError, match="limit_price"):
        OrderRequest(**base, order_type="LIMIT")
    with pytest.raises(ValidationError, match="IOC"):
        OrderRequest(**base, order_type="MARKET", tif="GTC")
    with pytest.raises(ValidationError, match="must not carry"):
        OrderRequest(**base, order_type="MARKET", tif="IOC", limit_price=Decimal(1))
    with pytest.raises(ValidationError):
        OrderRequest(**{**base, "client_order_id": "bad id with spaces"}, limit_price=Decimal(1))
    ok = OrderRequest(**base, limit_price=Decimal("100.01"))
    assert ok.same_economics(ok.model_copy())
    assert not ok.same_economics(ok.model_copy(update={"qty": 2}))


def test_shipped_limits_parse_and_resolve(limits: RiskLimits) -> None:
    assert limits.for_strategy("unknown-algo") == limits.strategies["default"]
    assert limits.position_limit("manual", "FUTA") == 10
    assert limits.position_limit("mr_spread", "FUTA") == 30


def test_limits_validation_rejects_bad_config() -> None:
    text = (ROOT / "config" / "risk_limits.toml").read_text()
    with pytest.raises(ValidationError, match="daily_loss_limit"):
        parse_limits(text.replace("daily_loss_limit = 200_000", "daily_loss_limit = 1"))
    with pytest.raises(ValidationError, match="default"):
        parse_limits(text.replace("[strategies.default]", "[strategies.dflt]"))
    with pytest.raises(ValidationError, match="unknown instruments"):
        parse_limits(text.replace("FUTA = 10, FUTB", "NOPE = 10, FUTB"))


def test_gross_and_net_worst_case() -> None:
    marks = {"FUTA": Decimal("5000"), "ETFX": Decimal("100")}
    books = {"FUTA": Book(qty=2, open_sell=5), "ETFX": Book(qty=-1000)}
    # FUTA worst |q| = max(|2|, |2-5|) = 3 -> 750k; ETFX 100k
    assert gross_notional(books, marks) == Decimal("850000")
    # long case: 2*250k - 100k = 400k; short case: -3*250k - 100k = -850k
    assert net_notional(books, marks) == Decimal("850000")
    assert Book().with_order(Side.SELL, 3).worst_short == -3
    assert z_score(0.99) == pytest.approx(2.326, abs=1e-3)
    assert gross_notional({"PERPX": Book(qty=5)}, marks) == 0  # unmarked: no price, no notional

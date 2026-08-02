"""Typed settings read from environment variables (prefix DESK_).

Each service has its own settings class so it only sees, and validates, what it uses.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

from pydantic import AwareDatetime, Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class CommonSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="DESK_", extra="ignore")

    database_url: str = "postgresql+asyncpg://desk:desk-dev-only@127.0.0.1:15432/desk"
    redis_url: str = "redis://127.0.0.1:16379/0"
    log_level: str = "INFO"
    log_json: bool = True
    service_name: str = "desk"


class GatewaySettings(CommonSettings):
    host: str = "0.0.0.0"  # inside the container; compose publishes it on 127.0.0.1 only
    port: int = 8000
    risk_limits_path: Path = Path("config/risk_limits.toml")
    snapshot_interval_s: float = Field(default=10.0, gt=0)  # simulated seconds
    cov_sample_s: float = Field(default=30.0, gt=0)  # simulated seconds between cov samples
    cov_halflife_samples: float = Field(default=20.0, gt=0)
    cov_min_obs: int = Field(default=10, ge=2)
    consumer_name: str = "gateway-1"


class ExchangeSettings(CommonSettings):
    latency_ms: float = Field(default=150.0, ge=0)  # simulated order-to-venue latency
    latency_jitter_ms: float = Field(default=100.0, ge=0)
    depth_levels: int = Field(default=5, ge=1)
    seed: int = 7
    consumer_name: str = "exchange-1"


class MarketSimSettings(CommonSettings):
    seed: int = 42
    speed: float = Field(default=10.0, gt=0)  # simulated seconds per wall second
    step_s: float = Field(default=1.0, gt=0)
    start: AwareDatetime = datetime.fromisoformat("2026-03-02T07:30:00+00:00")
    duration_s: float = Field(default=9 * 3600.0, gt=0)
    stress_start_s: float = Field(default=50 * 60.0, ge=0)  # offset from start
    stress_duration_s: float = Field(default=10 * 60.0, gt=0)
    startup_delay_s: float = Field(default=3.0, ge=0)
    stream_maxlen: int = Field(default=500_000, gt=0)


class StrategySettings(CommonSettings):
    gateway_url: str = "http://127.0.0.1:18000"
    decision_interval_s: float = Field(default=10.0, gt=0)  # simulated seconds
    warmup_s: float = Field(default=300.0, ge=0)  # simulated seconds before trading
    mr_target_vol: float = 40_000.0  # USD daily P&L sigma
    trend_target_vol: float = 30_000.0  # USD daily P&L sigma per instrument
    consumer_name: str = "strategy-1"


class RecorderSettings(CommonSettings):
    batch_size: int = Field(default=500, gt=0)
    consumer_name: str = "recorder-1"

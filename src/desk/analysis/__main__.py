"""python -m desk.analysis: post-trade report from the stack's Postgres (or an in-process replay).

python -m desk.analysis                       # tables from the running stack
python -m desk.analysis --figures docs/figures
python -m desk.analysis --replay-minutes 90   # no Docker needed
"""

from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path

import pandas as pd
from sqlalchemy.ext.asyncio import create_async_engine

from desk.analysis.data import SessionData, from_replay, load_postgres
from desk.analysis.report import build_report
from desk.config import CommonSettings, MarketSimSettings
from desk.domain.risk.limits import parse_limits
from desk.logs import configure_logging
from desk.marketsim.scenario import Scenario
from desk.replay import run_session


async def _from_postgres() -> SessionData:
    engine = create_async_engine(CommonSettings().database_url)
    try:
        return await load_postgres(engine)
    finally:
        await engine.dispose()


def _from_replay(minutes: float) -> SessionData:
    settings = MarketSimSettings().model_copy(update={"duration_s": minutes * 60})
    limits = parse_limits(Path("config/risk_limits.toml").read_text())
    return from_replay(asyncio.run(run_session(Scenario.from_settings(settings), limits)))


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawTextHelpFormatter
    )
    parser.add_argument(
        "--figures", type=Path, default=None, help="write PNGs and summary.json here"
    )
    parser.add_argument(
        "--replay-minutes", type=float, default=None, help="analyse an in-process replay"
    )
    args = parser.parse_args()
    configure_logging("WARNING", json=False, service="analysis")
    data = (
        _from_replay(args.replay_minutes) if args.replay_minutes else asyncio.run(_from_postgres())
    )
    if data.ticks.empty:
        raise SystemExit("no ticks recorded yet: start the stack (make up) and let a session run")
    summary = build_report(data, args.figures)
    pd.set_option("display.width", 140)
    print(json.dumps(summary, indent=2, default=str))


if __name__ == "__main__":
    main()

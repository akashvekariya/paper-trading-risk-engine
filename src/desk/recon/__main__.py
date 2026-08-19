"""python -m desk.recon: end-of-day reconciliation against Postgres (and the venue in Redis)."""

from __future__ import annotations

import argparse
import asyncio
import sys

from sqlalchemy.ext.asyncio import create_async_engine

from desk.bus import streams
from desk.config import CommonSettings
from desk.logs import configure_logging
from desk.recon.core import ReconResult, run_recon
from desk.recon.loader import load_ledgers, load_venue_positions, save_result


def render(result: ReconResult) -> str:
    lines = ["End-of-day reconciliation", "-" * 40]
    for key, value in result.summary.items():
        lines.append(f"{key:>22}: {value}")
    lines.append(f"{'status':>22}: {'CLEAN' if result.clean else f'{len(result.breaks)} BREAKS'}")
    for b in result.breaks[:50]:
        lines.append(f"  {b.kind:<8} {b.strategy_id or '-':<10} {b.symbol or '-':<6} {b.field:<14} "
                     f"expected={b.expected} actual={b.actual} {b.detail}")  # fmt: skip
    return "\n".join(lines)


async def main_async(*, save: bool, venue: bool) -> ReconResult:
    settings = CommonSettings()
    engine = create_async_engine(settings.database_url)
    redis = streams.connect(settings.redis_url) if venue else None
    try:
        data = await load_ledgers(engine)
        venue_positions = await load_venue_positions(redis) if redis is not None else None
        result = run_recon(
            fills=data["fills"], funding=data["funding"], positions=data["positions"],
            orders=data["orders"], snapshot=data["snapshot"], venue_positions=venue_positions,
        )  # fmt: skip
        if save:
            await save_result(engine, result, data["sim_asof"])
        return result
    finally:
        if redis is not None:
            await redis.aclose()
        await engine.dispose()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--no-save", action="store_true", help="do not write recon_runs rows")
    parser.add_argument("--no-venue", action="store_true", help="skip the venue position check")
    args = parser.parse_args()
    configure_logging("WARNING", json=False, service="recon")
    result = asyncio.run(main_async(save=not args.no_save, venue=not args.no_venue))
    print(render(result))
    sys.exit(0 if result.clean else 1)


if __name__ == "__main__":
    main()

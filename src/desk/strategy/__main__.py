"""python -m desk.strategy"""

from __future__ import annotations

import asyncio

from desk.config import StrategySettings
from desk.logs import configure_logging
from desk.strategy.service import run


def main() -> None:
    settings = StrategySettings()
    configure_logging(settings.log_level, json=settings.log_json, service="strategy")
    asyncio.run(run(settings))


if __name__ == "__main__":
    main()

"""python -m desk.marketsim"""

from __future__ import annotations

import asyncio

from desk.config import MarketSimSettings
from desk.logs import configure_logging
from desk.marketsim.service import run


def main() -> None:
    settings = MarketSimSettings()
    configure_logging(settings.log_level, json=settings.log_json, service="marketsim")
    asyncio.run(run(settings))


if __name__ == "__main__":
    main()

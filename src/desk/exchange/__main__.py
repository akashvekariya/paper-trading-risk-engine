"""python -m desk.exchange"""

from __future__ import annotations

import asyncio

from desk.config import ExchangeSettings
from desk.exchange.service import run
from desk.logs import configure_logging


def main() -> None:
    settings = ExchangeSettings()
    configure_logging(settings.log_level, json=settings.log_json, service="exchange")
    asyncio.run(run(settings))


if __name__ == "__main__":
    main()

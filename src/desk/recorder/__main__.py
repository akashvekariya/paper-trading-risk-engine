"""python -m desk.recorder"""

from __future__ import annotations

import asyncio

from desk.config import RecorderSettings
from desk.logs import configure_logging
from desk.recorder.service import run


def main() -> None:
    settings = RecorderSettings()
    configure_logging(settings.log_level, json=settings.log_json, service="recorder")
    asyncio.run(run(settings))


if __name__ == "__main__":
    main()

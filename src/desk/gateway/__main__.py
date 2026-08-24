"""python -m desk.gateway"""

from __future__ import annotations

import uvicorn

from desk.config import GatewaySettings
from desk.gateway.app import create_app
from desk.logs import configure_logging


def main() -> None:
    settings = GatewaySettings()
    configure_logging(settings.log_level, json=settings.log_json, service="gateway")
    uvicorn.run(
        create_app(settings),
        host=settings.host,
        port=settings.port,
        log_config=None,
        access_log=False,
        loop="uvloop",
        http="httptools",
    )


if __name__ == "__main__":
    main()

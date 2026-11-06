"""Entry point for running Veltrix Daemon.

Provides ASGI module target (veltrix_daemon.main:app) and direct CLI invocation.
"""

import sys

import uvicorn

from veltrix_daemon.app import create_app
from veltrix_daemon.config import get_settings

app = create_app()


def run() -> None:
    """Run Veltrix Daemon server directly with Uvicorn."""
    settings = get_settings()
    uvicorn.run(
        "veltrix_daemon.main:app",
        host=settings.host,
        port=settings.port,
        reload=(settings.env == "development"),
        log_config=None,  # Handled by custom structured logger
    )


if __name__ == "__main__":
    try:
        run()
    except KeyboardInterrupt:
        sys.exit(0)

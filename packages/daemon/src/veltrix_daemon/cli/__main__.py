"""Executable module entry point for python -m veltrix_daemon.cli."""

import sys

from veltrix_daemon.cli.main import main

if __name__ == "__main__":
    sys.exit(main())

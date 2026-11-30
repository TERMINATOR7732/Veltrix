"""Veltrix Operator Command-Line Interface and Terminal Workstation package."""

from __future__ import annotations

from collections.abc import Sequence


def main(argv: Sequence[str] | None = None) -> int:
    """Forwarding wrapper for CLI entrypoint."""
    from veltrix_daemon.cli.main import main as _main

    return _main(argv)


__all__ = ["main"]

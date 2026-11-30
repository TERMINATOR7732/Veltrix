"""Main CLI entry point for Veltrix.

Coordinates command-line parsing, settings initialization,
and dispatch to domain service handlers.
"""

from __future__ import annotations

import sys
from collections.abc import Sequence
from pathlib import Path

from veltrix_daemon.cli.handlers import EXIT_ERROR, EXIT_SUCCESS, EXIT_USAGE, handle_version
from veltrix_daemon.cli.parser import create_parser
from veltrix_daemon.config import Settings, get_settings


def main(argv: Sequence[str] | None = None) -> int:
    """Execute Veltrix CLI application with the given arguments."""
    if argv is None:
        argv = sys.argv[1:]

    parser = create_parser()

    # Handle empty invocation -> show help
    if not argv:
        parser.print_help()
        return EXIT_SUCCESS

    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return int(exc.code) if isinstance(exc.code, int) else EXIT_USAGE

    # Handle --version flag and version subcommand without full production env validation
    if getattr(args, "version", False) or getattr(args, "handler", None) is handle_version:
        try:
            settings = get_settings()
        except Exception:
            settings = Settings.model_construct()
        return handle_version(args, settings)

    # If no subcommand matched
    if not hasattr(args, "handler") or args.handler is None:
        parser.print_help()
        return EXIT_SUCCESS

    # Resolve settings, applying command-line overrides while preserving all fields
    try:
        settings = get_settings()
    except Exception as exc:
        if getattr(args, "verbose", False):
            import traceback

            traceback.print_exc()
        print(f"Configuration error: {exc}", file=sys.stderr)
        return EXIT_ERROR

    data_dir_override = getattr(args, "data_dir", None)
    sqlite_path_override = getattr(args, "sqlite_path", None)

    if data_dir_override or sqlite_path_override:
        new_data_dir = Path(data_dir_override).resolve() if data_dir_override else settings.data_dir
        new_sqlite_path = (
            Path(sqlite_path_override).resolve()
            if sqlite_path_override
            else (new_data_dir / "veltrix.db")
        )
        new_lakehouse_dir = (
            new_data_dir / "lakehouse"
            if data_dir_override
            and settings.lakehouse_dir in (Path("data/lakehouse"), settings.data_dir / "lakehouse")
            else settings.lakehouse_dir
        )
        settings = settings.model_copy(
            update={
                "data_dir": new_data_dir,
                "sqlite_path": new_sqlite_path,
                "lakehouse_dir": new_lakehouse_dir,
                "pid_file": new_data_dir / "veltrix.pid",
            }
        )

    try:
        exit_code: int = args.handler(args, settings)
        return exit_code
    except KeyboardInterrupt:
        print("\nOperation cancelled by operator.", file=sys.stderr)
        return EXIT_SUCCESS
    except Exception as exc:
        if getattr(args, "verbose", False):
            import traceback

            traceback.print_exc()
        print(f"Error: {exc}", file=sys.stderr)
        return EXIT_ERROR


if __name__ == "__main__":
    sys.exit(main())

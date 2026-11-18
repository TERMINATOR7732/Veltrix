"""CLI entrypoint allowing `python -m veltrix_daemon.storage <cmd>` without runpy warnings."""

from veltrix_daemon.storage.postgres_migration import main

if __name__ == "__main__":
    raise SystemExit(main())

"""Argument parser and command dispatch architecture for Veltrix CLI.

Provides predictable subcommand hierarchy, standard exit codes,
machine-readable JSON outputs, and comprehensive --help documentation.
"""

from __future__ import annotations

import argparse

from veltrix_daemon.cli.handlers import (
    handle_backup,
    handle_db,
    handle_health,
    handle_info,
    handle_ingest,
    handle_resources,
    handle_savings,
    handle_serve,
    handle_simulate,
    handle_spend,
    handle_tui,
    handle_version,
)


def create_parser() -> argparse.ArgumentParser:
    """Create root argument parser with all Veltrix subcommands."""
    # Common flags inherited by all subcommands
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument(
        "--json",
        action="store_true",
        help="Format output as machine-readable JSON",
    )
    common.add_argument(
        "--data-dir",
        type=str,
        default=None,
        help="Override persistent data directory",
    )
    common.add_argument(
        "--sqlite-path",
        type=str,
        default=None,
        help="Override SQLite database file path",
    )
    common.add_argument(
        "--org-id",
        type=str,
        default=None,
        help="Target tenant organization ID context",
    )
    common.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        help="Enable verbose diagnostic output",
    )

    parser = argparse.ArgumentParser(
        prog="veltrix",
        description=(
            "Veltrix — Local-First IBM Cloud FinOps and Infrastructure Optimization Platform"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        parents=[common],
        epilog="""
Examples:
  veltrix info
  veltrix status
  veltrix db status
  veltrix db migrate
  veltrix spend summary --dimension service
  veltrix spend anomalies
  veltrix resources rightsizing
  veltrix simulate counterfactual --vcpus 8 --ram-gib 32 --surge 1.25
  veltrix savings ledger
  veltrix savings audit
  veltrix tui --once
  veltrix serve --port 8000
        """,
    )

    # Global options
    parser.add_argument(
        "-V",
        "--version",
        action="store_true",
        help="Show Veltrix version and system information",
    )

    subparsers = parser.add_subparsers(dest="command", help="Command to execute")

    # 1. version
    p_version = subparsers.add_parser(
        "version", parents=[common], help="Display Veltrix identity, version, and platform info"
    )
    p_version.set_defaults(handler=handle_version)

    # 2. info
    p_info = subparsers.add_parser(
        "info",
        parents=[common],
        help="Display environment configuration and active organization context",
    )
    p_info.set_defaults(handler=handle_info)

    # 3. status / health
    p_status = subparsers.add_parser(
        "status", parents=[common], help="Execute system readiness and database health checks"
    )
    p_status.set_defaults(handler=handle_health)

    p_health = subparsers.add_parser("health", parents=[common], help="Alias for status")
    p_health.set_defaults(handler=handle_health)

    # 4. serve
    p_serve = subparsers.add_parser(
        "serve", parents=[common], help="Launch Veltrix Daemon FastAPI HTTP server"
    )
    p_serve.add_argument("--host", type=str, default=None, help="Bind host address")
    p_serve.add_argument("--port", type=int, default=None, help="Listen port number")
    p_serve.add_argument("--reload", action="store_true", help="Enable hot reloading (dev only)")
    p_serve.set_defaults(handler=handle_serve)

    # 5. db
    p_db = subparsers.add_parser(
        "db", parents=[common], help="Manage SQLite storage schema and migrations"
    )
    p_db.add_argument(
        "db_action",
        nargs="?",
        default="status",
        choices=["status", "init", "migrate"],
        help="Database operation to perform (default: status)",
    )
    p_db.set_defaults(handler=handle_db)

    # 6. ingest
    p_ingest = subparsers.add_parser(
        "ingest", parents=[common], help="Billing dataset ingestion and lakehouse import history"
    )
    p_ingest.add_argument(
        "ingest_action",
        nargs="?",
        default="list",
        choices=["list", "run"],
        help="Ingestion action (default: list)",
    )
    p_ingest.add_argument(
        "-f", "--file", type=str, default=None, help="Billing file path to ingest"
    )
    p_ingest.set_defaults(handler=handle_ingest)

    # 7. spend
    p_spend = subparsers.add_parser(
        "spend", parents=[common], help="Spend OLAP slicing, anomaly triage, and forecasting"
    )
    p_spend.add_argument(
        "spend_action",
        nargs="?",
        default="summary",
        choices=["summary", "anomalies", "forecast"],
        help="Spend operation (default: summary)",
    )
    p_spend.add_argument(
        "-d",
        "--dimension",
        type=str,
        default="service",
        help="Grouping dimension (service, region)",
    )
    p_spend.set_defaults(handler=handle_spend)

    # 8. resources
    p_res = subparsers.add_parser(
        "resources",
        parents=[common],
        help="Resource inventory, rightsizing recommendations, and orphans",
    )
    p_res.add_argument(
        "resources_action",
        nargs="?",
        default="rightsizing",
        choices=["rightsizing", "inventory", "orphans"],
        help="Resource operation (default: rightsizing)",
    )
    p_res.set_defaults(handler=handle_resources)

    # 9. simulate
    p_sim = subparsers.add_parser(
        "simulate",
        parents=[common],
        help="Counterfactual What-If simulation and container bin-packing",
    )
    p_sim.add_argument(
        "sim_action",
        nargs="?",
        default="counterfactual",
        choices=["counterfactual", "binpacking"],
        help="Simulation type (default: counterfactual)",
    )
    p_sim.add_argument("--vcpus", type=int, default=8, help="Target vCPUs allocation")
    p_sim.add_argument("--ram-gib", type=int, default=32, help="Target RAM in GiB")
    p_sim.add_argument(
        "--surge", type=float, default=1.2, help="Surge demand multiplier (1.0 - 2.5)"
    )
    p_sim.add_argument("--nodes", type=int, default=6, help="Cluster worker nodes for bin-packing")
    p_sim.set_defaults(handler=handle_simulate)

    # 10. savings
    p_sav = subparsers.add_parser(
        "savings",
        parents=[common],
        help="Cryptographic ledger and econometric savings verification",
    )
    p_sav.add_argument(
        "savings_action",
        nargs="?",
        default="ledger",
        choices=["ledger", "audit", "verify"],
        help="Savings operation (default: ledger)",
    )
    p_sav.add_argument("--limit", type=int, default=20, help="Max ledger blocks to retrieve")
    p_sav.set_defaults(handler=handle_savings)

    # 11. backup
    p_bak = subparsers.add_parser(
        "backup",
        parents=[common],
        help="Point-in-time backup creation, integrity verification, and isolated restore",
    )
    p_bak.add_argument(
        "backup_action",
        nargs="?",
        default="create",
        choices=["create", "verify", "restore"],
        help="Backup action (default: create)",
    )
    p_bak.add_argument("--backup-dir", type=str, default=None, help="Destination backup directory")
    p_bak.add_argument(
        "--target", type=str, default=None, help="Backup snapshot path to verify or restore"
    )
    p_bak.add_argument(
        "--restore-dir",
        type=str,
        default=None,
        help="Isolated destination data directory for backup restore",
    )
    p_bak.set_defaults(handler=handle_backup)

    # 12. tui
    p_tui = subparsers.add_parser(
        "tui", parents=[common], help="Launch interactive operator workstation terminal UI"
    )
    p_tui.add_argument("-p", "--panel", type=str, default="overview", help="Initial panel to open")
    p_tui.add_argument(
        "--once", action="store_true", help="Render once and exit (non-interactive batch mode)"
    )
    p_tui.set_defaults(handler=handle_tui)

    return parser

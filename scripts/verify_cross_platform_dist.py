"""Cross-platform isolated installation and runtime verifier for Veltrix distributions.

Validates clean wheel, sdist, [postgres], and [dev] installations outside the repository
across Windows, Linux, and macOS environments with platform-appropriate paths and signals.
Maintains strict ₹0 local-only execution and zero secret emission.
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import re
import signal
import socket
import subprocess
import sys
import tempfile
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import httpx


def _venv_bin(venv_dir: Path, name: str) -> Path:
    """Resolve an executable path inside a virtualenv across Windows and POSIX."""
    if os.name == "nt":
        exe = f"{name}.exe" if not name.endswith(".exe") else name
        return venv_dir / "Scripts" / exe
    return venv_dir / "bin" / name


def _clean_subprocess_env() -> dict[str, str]:
    """Return environment stripped of repo PYTHONPATH and overriding storage vars."""
    blocked = {
        "PYTHONPATH",
        "VELTRIX_DATA_DIR",
        "VELTRIX_SQLITE_PATH",
        "VELTRIX_LAKEHOUSE_DIR",
        "VELTRIX_PID_FILE",
    }
    return {k: v for k, v in os.environ.items() if k.upper() not in blocked}


def _create_isolated_venv(venv_dir: Path, base_python: str) -> Path:
    """Create a fresh isolated Python virtualenv with pip upgraded."""
    subprocess.run([base_python, "-m", "venv", str(venv_dir)], check=True)
    py = _venv_bin(venv_dir, "python")
    subprocess.run([str(py), "-m", "pip", "install", "--upgrade", "pip"], check=True)
    return py


def _pick_free_port() -> int:
    """Bind ephemeral localhost port and return its number."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _stop_daemon_gracefully(proc: subprocess.Popen[str]) -> int:
    """Send platform-appropriate interrupt signal and wait for clean shutdown."""
    if os.name == "nt":
        sig = getattr(signal, "CTRL_BREAK_EVENT", signal.SIGTERM)
        proc.send_signal(sig)
    else:
        proc.send_signal(signal.SIGINT)
    try:
        return int(proc.wait(timeout=15))
    except subprocess.TimeoutExpired:
        proc.terminate()
        try:
            return int(proc.wait(timeout=10))
        except subprocess.TimeoutExpired:
            proc.kill()
            return int(proc.wait(timeout=5))


def _verify_sqlite_install(
    *,
    label: str,
    install_target: str,
    work_root: Path,
    base_python: str,
    repo_root: Path,
) -> dict[str, Any]:
    """Verify isolated SQLite-only installation from wheel or sdist without psycopg."""
    env_dir = work_root / label
    venv_dir = env_dir / "venv"
    cwd_dir = env_dir / "cwd"
    data_dir = env_dir / "appdata"
    cwd_dir.mkdir(parents=True, exist_ok=True)

    py = _create_isolated_venv(venv_dir, base_python)
    subprocess.run([str(py), "-m", "pip", "install", install_target], check=True)

    cli = _venv_bin(venv_dir, "veltrix")
    assert cli.is_file(), f"[{label}] Missing console script: {cli}"

    clean_env = _clean_subprocess_env()

    # 1. Verify isolated import origin, package metadata, absence of psycopg, and Postgres guard
    probe_code = (
        "import importlib.metadata, importlib.util, json\n"
        "from pathlib import Path\n"
        "import veltrix_daemon\n"
        "from veltrix_daemon.config import Settings\n"
        "from veltrix_daemon.storage.db import (\n"
        "    DatabaseConfigurationError, create_database_provider\n"
        ")\n"
        "pkg = Path(veltrix_daemon.__file__).resolve()\n"
        "assert 'site-packages' in str(pkg).lower(), str(pkg)\n"
        "assert importlib.util.find_spec('psycopg') is None, 'psycopg leaked'\n"
        "assert importlib.util.find_spec('psycopg_pool') is None, 'psycopg_pool leaked'\n"
        "meta = importlib.metadata.metadata('veltrix')\n"
        "pg_err = ''\n"
        "try:\n"
        "    create_database_provider(Settings(env='development', "
        "database_url='postgresql://veltrix_app_login:pw@localhost:5432/t?sslmode=require', "
        "auth_database_url='postgresql://veltrix_auth_login:pw@localhost:5432/t?sslmode=require'))\n"
        "    raise AssertionError('Expected DatabaseConfigurationError')\n"
        "except DatabaseConfigurationError as exc:\n"
        "    pg_err = str(exc)\n"
        "assert 'veltrix[postgres]' in pg_err\n"
        "print(json.dumps({'pkg': str(pkg), 'version': meta['Version'], "
        "'extras': meta.get_all('Provides-Extra')}))\n"
    )
    probe_res = subprocess.run(
        [str(py), "-c", probe_code],
        cwd=str(cwd_dir),
        env=clean_env,
        capture_output=True,
        text=True,
        check=True,
    )
    probe_info = json.loads(probe_res.stdout)
    assert repo_root.resolve() not in Path(probe_info["pkg"]).resolve().parents

    # 2. CLI lifecycle: --help, version, info, db init, db status, FOCUS ingest, spend summary
    def run_cli(*args: str) -> subprocess.CompletedProcess[str]:
        res = subprocess.run(
            [str(cli), *args],
            cwd=str(cwd_dir),
            env=clean_env,
            capture_output=True,
            text=True,
            timeout=60,
        )
        if res.returncode != 0:
            raise AssertionError(
                f"[{label}] CLI {args} failed ({res.returncode}):\n{res.stdout}\n{res.stderr}"
            )
        return res

    assert "usage: veltrix" in run_cli("--help").stdout.lower()
    assert json.loads(run_cli("--version", "--json").stdout)["version"] == "0.1.0"
    assert json.loads(run_cli("version", "--json").stdout)["version"] == "0.1.0"
    assert (
        json.loads(run_cli("info", "--data-dir", str(data_dir), "--json").stdout)["active_org_id"]
        == "(none)"
    )
    assert not (data_dir / "veltrix.db").exists()

    init_out = json.loads(run_cli("db", "init", "--data-dir", str(data_dir), "--json").stdout)
    assert init_out["success"] is True and len(init_out["applied_migrations"]) >= 9
    stat_out = json.loads(run_cli("db", "status", "--data-dir", str(data_dir), "--json").stdout)
    assert stat_out["applied_migrations_count"] >= 9

    csv_file = cwd_dir / "synthetic_focus.csv"
    csv_file.write_text(
        "ChargePeriodStart,ChargePeriodEnd,BilledCost,EffectiveCost,BillingAccountId,"
        "BillingCurrency,ServiceName,ServiceCategory,ResourceId,RegionId,PricingQuantity,UsageQuantity\n"
        "2026-10-20T00:00:00Z,2026-10-20T01:00:00Z,210.000000,189.000000,"
        "acc-ci-01,USD,Virtual Server for VPC,Compute,res-ci-1,us-south,3.0,3.0\n",
        encoding="utf-8",
    )
    ing_out = json.loads(
        run_cli(
            "ingest", "run", "--data-dir", str(data_dir), "--file", str(csv_file), "--json"
        ).stdout
    )
    assert ing_out["success"] is True and ing_out["record_count"] == 1
    spend_out = json.loads(
        run_cli("spend", "summary", "--data-dir", str(data_dir), "--json").stdout
    )
    assert len(spend_out) == 1 and spend_out[0]["billed_cost"] == "210.000000"

    # 3. Daemon startup, /healthz, /readyz, SPA serving, graceful signal shutdown, PID cleanup
    port = _pick_free_port()
    popen_kwargs: dict[str, Any] = {
        "cwd": str(cwd_dir),
        "env": clean_env,
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
        "text": True,
    }
    if os.name == "nt":
        popen_kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    else:
        popen_kwargs["start_new_session"] = True

    proc = subprocess.Popen(
        [
            str(cli),
            "serve",
            "--data-dir",
            str(data_dir),
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
        ],
        **popen_kwargs,
    )
    base_url = f"http://127.0.0.1:{port}"
    js_asset_path = ""
    try:
        deadline = time.time() + 30.0
        ready = False
        while time.time() < deadline:
            if proc.poll() is not None:
                out, err = proc.communicate()
                raise AssertionError(f"[{label}] Daemon exited prematurely:\n{out}\n{err}")
            try:
                if httpx.get(f"{base_url}/readyz", timeout=1.5).status_code == 200:
                    ready = True
                    break
            except Exception:
                pass
            time.sleep(0.3)
        assert ready, f"[{label}] Daemon failed /readyz readiness within 30s"
        assert httpx.get(f"{base_url}/healthz", timeout=5.0).status_code == 200
        assert (data_dir / "veltrix.pid").is_file()

        html = httpx.get(f"{base_url}/", timeout=5.0).text
        match = re.search(r'/assets/[^"\']+\.js', html)
        assert match, f"[{label}] Missing bundled JS script reference in index.html"
        js_asset_path = match.group(0)
        assert httpx.get(f"{base_url}{js_asset_path}", timeout=5.0).status_code == 200
        assert httpx.get(f"{base_url}/verification", timeout=5.0).status_code == 200
    finally:
        _stop_daemon_gracefully(proc)

    assert not (data_dir / "veltrix.pid").exists(), f"[{label}] veltrix.pid left after shutdown"

    return {
        "profile": label,
        "status": "PASSED",
        "platform": platform.system(),
        "python": platform.python_version(),
        "package_version": probe_info["version"],
        "extras": probe_info["extras"],
        "migrations_applied": stat_out["applied_migrations_count"],
        "spend_billed_cost": spend_out[0]["billed_cost"],
        "spa_asset": js_asset_path,
        "pid_cleanup": True,
    }


def _verify_postgres_extra(wheel_path: Path, work_root: Path, base_python: str) -> dict[str, Any]:
    """Verify isolated [postgres] extra installation and provider construction."""
    env_dir = work_root / "postgres_extra"
    venv_dir = env_dir / "venv"
    py = _create_isolated_venv(venv_dir, base_python)
    subprocess.run([str(py), "-m", "pip", "install", f"{wheel_path}[postgres]"], check=True)

    res = subprocess.run(
        [
            str(py),
            "-c",
            (
                "import json, psycopg, psycopg_pool\n"
                "from veltrix_daemon.config import Settings\n"
                "from veltrix_daemon.storage.db import create_database_provider, "
                "create_auth_database_provider, PostgresConnectionManager, "
                "PostgresAuthConnectionManager\n"
                "s = Settings(\n"
                "    env='development',\n"
                "    database_url='postgresql://veltrix_app_login:pw@localhost:5432/t',\n"
                "    auth_database_url='postgresql://veltrix_auth_login:pw@localhost:5432/t',\n"
                ")\n"
                "app_p = create_database_provider(s)\n"
                "auth_p = create_auth_database_provider(s)\n"
                "assert isinstance(app_p, PostgresConnectionManager)\n"
                "assert isinstance(auth_p, PostgresAuthConnectionManager)\n"
                "print(json.dumps({'psycopg': psycopg.__version__, "
                "'psycopg_pool': psycopg_pool.__version__}))\n"
            ),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    versions = json.loads(res.stdout)
    return {"profile": "postgres-extra", "status": "PASSED", **versions}


def _verify_dev_extra(wheel_path: Path, work_root: Path, base_python: str) -> dict[str, Any]:
    """Verify isolated [dev] extra installation and quality/audit tool availability."""
    env_dir = work_root / "dev_extra"
    venv_dir = env_dir / "venv"
    py = _create_isolated_venv(venv_dir, base_python)
    subprocess.run([str(py), "-m", "pip", "install", f"{wheel_path}[dev]"], check=True)

    res = subprocess.run(
        [
            str(py),
            "-c",
            (
                "import json, pytest, mypy.version, pip_audit, piplicenses, piptools, psycopg\n"
                "print(json.dumps({'pytest': pytest.__version__, "
                "'mypy': mypy.version.__version__, 'psycopg': psycopg.__version__}))\n"
            ),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    versions = json.loads(res.stdout)
    for exe_name in ("ruff", "mypy", "pytest"):
        assert _venv_bin(venv_dir, exe_name).is_file(), f"Missing {exe_name} in dev venv"
    return {"profile": "dev-extra", "status": "PASSED", **versions}


def main(argv: Sequence[str] | None = None) -> int:
    """Run requested cross-platform clean-environment distribution verification."""
    parser = argparse.ArgumentParser(
        description="Verify Veltrix wheel/sdist and extras in clean isolated virtualenvs."
    )
    parser.add_argument("--wheel", type=Path, default=None, help="Path to built .whl artifact")
    parser.add_argument("--sdist", type=Path, default=None, help="Path to built .tar.gz artifact")
    parser.add_argument(
        "--dist-dir",
        type=Path,
        default=None,
        help="Directory containing built .whl and .tar.gz artifacts",
    )
    parser.add_argument(
        "--report",
        type=Path,
        default=None,
        help="Optional path to write structured JSON verification summary",
    )
    parser.add_argument(
        "--include-extras",
        action="store_true",
        help="Also verify clean [postgres] and [dev] extra installations",
    )
    args = parser.parse_args(argv)

    repo_root = Path(__file__).resolve().parent.parent
    wheel_arg = args.wheel
    sdist_arg = args.sdist
    if args.dist_dir is not None:
        dist_dir = args.dist_dir.resolve()
        if wheel_arg is None:
            wheels = sorted(dist_dir.glob("veltrix-*.whl"))
            if not wheels:
                raise FileNotFoundError(f"No veltrix-*.whl found in {dist_dir}")
            wheel_arg = wheels[-1]
        if sdist_arg is None:
            sdists = sorted(dist_dir.glob("veltrix-*.tar.gz"))
            if not sdists:
                raise FileNotFoundError(f"No veltrix-*.tar.gz found in {dist_dir}")
            sdist_arg = sdists[-1]

    if wheel_arg is None or sdist_arg is None:
        parser.error("Provide --dist-dir or both --wheel and --sdist")

    wheel_path = wheel_arg.resolve()
    sdist_path = sdist_arg.resolve()
    base_python = getattr(sys, "_base_executable", sys.executable)

    results: list[dict[str, Any]] = []
    with tempfile.TemporaryDirectory(prefix="veltrix_ci_verify_") as tmp_dir:
        tmp_root = Path(tmp_dir)
        results.append(
            _verify_sqlite_install(
                label="sqlite_wheel",
                install_target=str(wheel_path),
                work_root=tmp_root,
                base_python=base_python,
                repo_root=repo_root,
            )
        )
        results.append(
            _verify_sqlite_install(
                label="sqlite_sdist",
                install_target=str(sdist_path),
                work_root=tmp_root,
                base_python=base_python,
                repo_root=repo_root,
            )
        )
        if args.include_extras:
            results.append(_verify_postgres_extra(wheel_path, tmp_root, base_python))
            results.append(_verify_dev_extra(wheel_path, tmp_root, base_python))

    summary = {
        "os": platform.system(),
        "machine": platform.machine(),
        "python": platform.python_version(),
        "checks": results,
    }
    if args.report is not None:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(json.dumps(summary, indent=2), encoding="utf-8")

    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

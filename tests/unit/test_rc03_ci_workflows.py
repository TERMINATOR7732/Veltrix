"""RC-03 workflow validation tests for cross-platform CI, macOS, and PostgreSQL 16 gates."""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml  # type: ignore[import-untyped]

REPO_ROOT = Path(__file__).resolve().parents[2]
SHA_PIN_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+@[0-9a-f]{40}$")


def _load_workflow(name: str) -> dict[str, Any]:
    path = REPO_ROOT / ".github" / "workflows" / name
    assert path.is_file(), f"Missing workflow file: {path}"
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    return data


@pytest.mark.parametrize("workflow_name", ["ci.yml", "postgres-integration.yml"])
def test_workflow_security_permissions_and_pinned_actions(workflow_name: str) -> None:
    """Enforce least-privilege permissions, immutable SHA pins, and safe artifact rules."""
    wf = _load_workflow(workflow_name)

    assert wf.get("permissions") == {"contents": "read"}
    concurrency = wf.get("concurrency", {})
    assert concurrency.get("cancel-in-progress") is True

    jobs: dict[str, Any] = wf["jobs"]
    assert jobs
    for job_name, job in jobs.items():
        for step in job.get("steps", []):
            uses = step.get("uses")
            if uses:
                assert SHA_PIN_RE.match(uses), (
                    f"{workflow_name}/{job_name}: unpinned action '{uses}'; "
                    "must pin to 40-char commit SHA"
                )
                if uses.startswith("actions/checkout@"):
                    with_cfg = step.get("with", {})
                    assert with_cfg.get("persist-credentials") is False, (
                        f"{workflow_name}/{job_name}: checkout must set persist-credentials: false"
                    )
                if uses.startswith("actions/upload-artifact@"):
                    with_cfg = step.get("with", {})
                    assert 1 <= int(with_cfg.get("retention-days", 0)) <= 14
                    art_path = str(with_cfg.get("path", "")).lower()
                    for forbidden in (".env", ".db", ".sqlite", "password", "secret"):
                        assert forbidden not in art_path

            run_script = str(step.get("run", "")).lower()
            assert "twine upload" not in run_script
            assert "ibmcloud " not in run_script


def test_ci_workflow_covers_windows_linux_macos_and_reproducibility() -> None:
    """Verify ci.yml covers Windows, Ubuntu, dedicated macOS, builds, audits, and verifier."""
    ci = _load_workflow("ci.yml")
    jobs = ci["jobs"]

    win_lin = jobs["verify-windows-linux"]
    matrix_os = win_lin["strategy"]["matrix"]["os"]
    assert "windows-latest" in matrix_os
    assert "ubuntu-latest" in matrix_os
    assert "3.12" in win_lin["strategy"]["matrix"]["python-version"]

    win_lin_text = "\n".join(str(s.get("run", "")) for s in win_lin["steps"])
    for expected in (
        "requirements.lock",
        "ruff check packages tests",
        "ruff format --check packages tests",
        "mypy packages/daemon/src",
        "pytest",
        "npm test",
        "npm run build",
        "scripts/build_distribution.py",
        "scripts/verify_cross_platform_dist.py",
        "pip_audit",
        "piplicenses",
        '--fail-on="GPL;AGPL;SSPL"',
    ):
        assert expected in win_lin_text, f"Missing CI step command: {expected}"

    macos = jobs["verify-macos"]
    assert macos["runs-on"] == "macos-latest"
    macos_text = "\n".join(str(s.get("run", "")) for s in macos["steps"])
    assert 'pip install -e ".[dev]"' in macos_text
    assert "scripts/build_distribution.py" in macos_text
    assert "scripts/verify_cross_platform_dist.py" in macos_text


def test_postgres_workflow_enforces_pg16_tls_idempotency_and_zero_skips() -> None:
    """Verify postgres-integration.yml enforces PG 16, TLS, idempotency, and zero silent skips."""
    pg_wf = _load_workflow("postgres-integration.yml")
    job = pg_wf["jobs"]["verify-live-postgres"]

    assert job["runs-on"] == "ubuntu-latest"
    pg_service = job["services"]["postgres"]
    assert pg_service["image"] == "postgres:16-alpine"
    assert "5432:5432" in pg_service["ports"]

    full_run = "\n".join(str(s.get("run", "")) for s in job["steps"])
    for expected in (
        "scripts/verify_disposable_postgres.py --enforce-all",
        "run_postgres_migrations",
        "reapplied == []",
        "test_postgres_connection_integration.py",
        "test_live_a3_verification.py",
        "test_postgres_migrations_integration.py",
        "assert skipped == 0",
        "ssl = on",
    ):
        assert expected in full_run, f"Missing Postgres workflow enforcement: {expected}"


def test_verify_cross_platform_dist_helpers(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Verify cross-platform virtualenv binary resolution and clean env stripping."""
    sys.path.insert(0, str(REPO_ROOT / "scripts"))
    try:
        import verify_cross_platform_dist as vcd
    finally:
        sys.path.pop(0)

    monkeypatch.setenv("PYTHONPATH", "/some/repo/path")
    monkeypatch.setenv("VELTRIX_DATA_DIR", "/some/data")
    cleaned = vcd._clean_subprocess_env()
    assert "PYTHONPATH" not in cleaned
    assert "VELTRIX_DATA_DIR" not in cleaned

    if os.name == "nt":
        assert vcd._venv_bin(tmp_path, "veltrix") == tmp_path / "Scripts" / "veltrix.exe"
    else:
        assert vcd._venv_bin(tmp_path, "veltrix") == tmp_path / "bin" / "veltrix"


def test_requirements_lock_safe_for_cross_platform_require_hashes() -> None:
    """Prevent Linux/macOS --require-hashes failure from unpinned uvicorn[standard] uvloop."""
    lock_path = REPO_ROOT / "requirements.lock"
    assert lock_path.is_file()
    content = lock_path.read_text(encoding="utf-8")
    has_standard_uvicorn = "uvicorn[standard]==" in content
    has_pinned_uvloop = re.search(r"(?m)^uvloop==", content) is not None
    assert not (has_standard_uvicorn and not has_pinned_uvloop), (
        "requirements.lock must not pin uvicorn[standard] without uvloop== for POSIX CI runners"
    )
    assert re.search(r"(?m)^uvicorn==", content) is not None
    for subdep in ("httptools==", "python-dotenv==", "pyyaml==", "watchfiles==", "websockets=="):
        assert subdep in content, f"Missing pinned uvicorn standard dependency: {subdep}"

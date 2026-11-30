"""RC-02 tests for dependency bounds, optional Postgres, audit script, and reproducibility."""

from __future__ import annotations

import gzip
import hashlib
import shutil
import subprocess
import sys
import tarfile
import tomllib
import zipfile
from pathlib import Path
from unittest.mock import MagicMock

import pytest

import veltrix_daemon.storage.db as db_mod
from veltrix_daemon.config import Settings
from veltrix_daemon.storage.db import (
    DatabaseBackend,
    DatabaseConfigurationError,
    DatabaseManager,
    PostgresAuthConnectionManager,
    PostgresConnectionManager,
    configure_app_connection,
    configure_auth_connection,
    create_auth_database_provider,
    create_database_provider,
    reset_app_connection,
    reset_auth_connection,
    select_database_backend,
)

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_pyproject_runtime_bounds_and_optional_extras() -> None:
    """Verify all runtime deps declare upper bounds and psycopg is separated into extras."""
    pyproject = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    deps: list[str] = pyproject["project"]["dependencies"]

    assert deps, "Core runtime dependencies must not be empty"
    for spec in deps:
        assert "<" in spec, f"Runtime dependency lacks upper bound: {spec}"
        assert "psycopg" not in spec.lower(), (
            f"psycopg must be optional under [postgres], not core dependency: {spec}"
        )

    extras = pyproject["project"]["optional-dependencies"]
    assert "postgres" in extras
    assert any("psycopg[binary,pool]" in s and "<4.0.0" in s for s in extras["postgres"])
    assert "dev" in extras
    assert any("psycopg[binary,pool]" in s for s in extras["dev"])
    for dev_spec in extras["dev"]:
        assert "<" in dev_spec, f"Dev dependency lacks upper bound: {dev_spec}"


def test_committed_lockfiles_consistency_and_cleanliness() -> None:
    """Verify lockfiles match split dependency sets and contain no local paths or secrets."""
    prod_text = (REPO_ROOT / "requirements-prod.lock").read_text(encoding="utf-8")
    pg_text = (REPO_ROOT / "requirements-postgres.lock").read_text(encoding="utf-8")
    dev_text = (REPO_ROOT / "requirements.lock").read_text(encoding="utf-8")

    assert "psycopg" not in prod_text.lower()
    assert "python-multipart==0.0.33" in prod_text
    assert "psycopg[binary,pool]==3.3.9" in pg_text
    assert "psycopg[binary,pool]==3.3.9" in dev_text

    for name, content in [
        ("requirements-prod.lock", prod_text),
        ("requirements-postgres.lock", pg_text),
        ("requirements.lock", dev_text),
    ]:
        assert "--hash=sha256:" in content, f"{name} missing SHA-256 hashes"
        assert "file://" not in content, f"{name} contains local file:// path"
        assert "C:\\" not in content, f"{name} contains local Windows path"


def test_sqlite_runs_and_postgres_fails_closed_without_psycopg(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify SQLite operates cleanly without psycopg while Postgres mode fails closed."""
    monkeypatch.setattr(db_mod, "psycopg", None)
    monkeypatch.setattr(db_mod, "ConnectionPool", None)

    sqlite_settings = Settings(
        env="test",
        data_dir=tmp_path / "sqlite_data",
        sqlite_path=tmp_path / "sqlite_data" / "veltrix.db",
    )
    assert select_database_backend(sqlite_settings) == DatabaseBackend.SQLITE
    provider = create_database_provider(sqlite_settings)
    assert isinstance(provider, DatabaseManager)
    provider.initialize()
    try:
        row = provider.execute_one("SELECT 1 AS ok")
        assert row is not None and row["ok"] == 1
    finally:
        provider.close()

    pg_settings = Settings(
        env="test",
        data_dir=tmp_path / "pg_data",
        database_url="postgresql://veltrix_app_login:pw@localhost:5432/veltrix_test?sslmode=require",
        auth_database_url="postgresql://veltrix_auth_login:pw@localhost:5432/veltrix_test?sslmode=require",
    )
    with pytest.raises(DatabaseConfigurationError, match=r"veltrix\[postgres\]"):
        create_database_provider(pg_settings)
    with pytest.raises(DatabaseConfigurationError, match=r"veltrix\[postgres\]"):
        create_auth_database_provider(pg_settings)
    with pytest.raises(DatabaseConfigurationError, match=r"veltrix\[postgres\]"):
        PostgresConnectionManager(pg_settings.database_url or "")
    with pytest.raises(DatabaseConfigurationError, match=r"veltrix\[postgres\]"):
        PostgresAuthConnectionManager(pg_settings.auth_database_url or "")

    fake_conn = MagicMock(closed=False)
    for fn in (
        configure_app_connection,
        reset_app_connection,
        configure_auth_connection,
        reset_auth_connection,
    ):
        with pytest.raises(DatabaseConfigurationError, match=r"veltrix\[postgres\]"):
            fn(fake_conn)


def _create_stub_audit_venv(
    base_dir: Path, audit_json: str, audit_rc: int, lic_rc: int = 0
) -> Path:
    """Create a minimal venv without pip containing deterministic pip_audit/piplicenses stubs."""
    venv_dir = base_dir / "stub_venv"
    subprocess.run(
        [sys.executable, "-m", "venv", "--without-pip", str(venv_dir)],
        check=True,
    )
    site_pkgs = venv_dir / "Lib" / "site-packages"
    site_pkgs.mkdir(parents=True, exist_ok=True)
    (site_pkgs / "pip_audit.py").write_text(
        "import argparse, pathlib, sys\n"
        "def main() -> None:\n"
        "    p = argparse.ArgumentParser()\n"
        "    p.add_argument('--local', action='store_true')\n"
        "    p.add_argument('--format', default='json')\n"
        "    p.add_argument('--output', default='')\n"
        "    args, _ = p.parse_known_args()\n"
        f"    payload = {audit_json!r}\n"
        "    if args.output:\n"
        "        pathlib.Path(args.output).write_text(payload, encoding='utf-8')\n"
        f"    sys.exit({audit_rc})\n"
        "if __name__ == '__main__':\n"
        "    main()\n",
        encoding="utf-8",
    )
    (site_pkgs / "piplicenses.py").write_text(
        "import argparse, json, pathlib, sys\n"
        "def main() -> None:\n"
        "    p = argparse.ArgumentParser()\n"
        "    p.add_argument('--format', default='json')\n"
        "    p.add_argument('--order', default='name')\n"
        "    p.add_argument('--fail-on', default='')\n"
        "    p.add_argument('--output-file', default='')\n"
        "    args, _ = p.parse_known_args()\n"
        "    data = [{'Name': 'fastapi', 'Version': '0.162.2', 'License': 'MIT'}]\n"
        "    if args.output_file:\n"
        "        pathlib.Path(args.output_file).write_text(json.dumps(data), encoding='utf-8')\n"
        "    else:\n"
        "        print('| Name | Version | License |')\n"
        f"    sys.exit({lic_rc})\n"
        "if __name__ == '__main__':\n"
        "    main()\n",
        encoding="utf-8",
    )
    return venv_dir


def test_audit_deps_script_fail_closed_and_skip_handling(tmp_path: Path) -> None:
    """Verify audit_deps.ps1 enforces venv isolation, skip failure, and vuln exit codes."""
    script = REPO_ROOT / "scripts" / "audit_deps.ps1"
    ps_bin = shutil.which("powershell") or shutil.which("pwsh")
    if not ps_bin:
        pytest.skip("PowerShell executable ('powershell' or 'pwsh') not available on this platform")

    def run_ps(*args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [ps_bin, "-ExecutionPolicy", "Bypass", "-File", str(script), *args],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            timeout=60,
        )

    assert run_ps("-Help").returncode == 0
    assert run_ps("-VenvPath", str(tmp_path / "does_not_exist")).returncode == 2

    # Unexpected skipped external package must fail closed (exit 4), not report pass
    skip_venv = _create_stub_audit_venv(
        tmp_path / "skip_case",
        '{"dependencies":[{"name":"httpx","skip_reason":"offline lookup failed"}]}',
        0,
    )
    res_skip = run_ps(
        "-VenvPath",
        str(skip_venv),
        "-JsonReportPath",
        str(tmp_path / "skip_dep.json"),
        "-LicenseReportPath",
        str(tmp_path / "skip_lic.json"),
    )
    assert res_skip.returncode == 4, res_skip.stdout + res_skip.stderr

    # Reported vulnerability must exit non-zero
    vuln_venv = _create_stub_audit_venv(
        tmp_path / "vuln_case",
        '{"dependencies":[{"name":"pkg","version":"1.0","vulns":[{"id":"CVE-9999","fix_versions":["1.1"]}]}]}',
        1,
    )
    res_vuln = run_ps(
        "-VenvPath",
        str(vuln_venv),
        "-JsonReportPath",
        str(tmp_path / "vuln_dep.json"),
        "-LicenseReportPath",
        str(tmp_path / "vuln_lic.json"),
    )
    assert res_vuln.returncode == 1

    # Clean audit skipping only unpublished self-package veltrix passes
    ok_payload = (
        '{"dependencies":[{"name":"fastapi","version":"0.162.2","vulns":[]},'
        '{"name":"veltrix","skip_reason":"Not on PyPI"}]}'
    )
    ok_venv = _create_stub_audit_venv(tmp_path / "ok_case", ok_payload, 0)
    res_ok = run_ps(
        "-VenvPath",
        str(ok_venv),
        "-JsonReportPath",
        str(tmp_path / "ok_dep.json"),
        "-LicenseReportPath",
        str(tmp_path / "ok_lic.json"),
    )
    assert res_ok.returncode == 0, res_ok.stdout + res_ok.stderr
    assert (tmp_path / "ok_dep.json").is_file()
    assert (tmp_path / "ok_lic.json").is_file()


def test_deterministic_archive_normalization(tmp_path: Path) -> None:
    """Verify wheel and sdist normalizers produce identical SHA-256 digests across timestamps."""
    sys.path.insert(0, str(REPO_ROOT / "scripts"))
    try:
        import build_distribution
    finally:
        sys.path.pop(0)

    epoch = 1764144000
    w1, w2 = tmp_path / "a.whl", tmp_path / "b.whl"
    for w, order, dt in [
        (w1, [("b.txt", b"hello"), ("a.txt", b"world")], (2024, 1, 1, 1, 0, 0)),
        (w2, [("a.txt", b"world"), ("b.txt", b"hello")], (2026, 11, 26, 12, 34, 56)),
    ]:
        with zipfile.ZipFile(w, "w") as zf:
            for name, payload in order:
                zi = zipfile.ZipInfo(name, date_time=dt)
                zf.writestr(zi, payload)
        build_distribution.normalize_wheel_archive(w, epoch)

    assert (
        hashlib.sha256(w1.read_bytes()).hexdigest() == hashlib.sha256(w2.read_bytes()).hexdigest()
    )

    s1, s2 = tmp_path / "a.tar.gz", tmp_path / "b.tar.gz"
    for idx, (s, order) in enumerate(
        [
            (s1, [("pkg/b.py", b"x=1"), ("pkg/a.py", b"y=2")]),
            (s2, [("pkg/a.py", b"y=2"), ("pkg/b.py", b"x=1")]),
        ]
    ):
        with (
            s.open("wb") as raw,
            gzip.GzipFile(
                filename=f"orig_{idx}.tar", mode="wb", fileobj=raw, mtime=idx + 100
            ) as gz,
            tarfile.open(fileobj=gz, mode="w") as tf,
        ):
            for name, payload in order:
                ti = tarfile.TarInfo(name)
                ti.size = len(payload)
                ti.mtime = idx * 1000
                tf.addfile(ti, fileobj=__import__("io").BytesIO(payload))
        build_distribution.normalize_sdist_archive(s, epoch)

    assert (
        hashlib.sha256(s1.read_bytes()).hexdigest() == hashlib.sha256(s2.read_bytes()).hexdigest()
    )


def test_readme_reflects_rc02_extras_and_removes_obsolete_ms01_claims() -> None:
    """Verify README documents actual install extras and omits obsolete MS-01.2 claims."""
    readme = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
    assert "MS-01.2" not in readme
    assert "74 installed distributions" not in readme
    assert "veltrix[postgres]" in readme
    assert "veltrix[dev]" in readme
    assert "scripts/build_distribution.py" in readme
    assert "requirements-prod.lock" in readme
    assert "requirements-postgres.lock" in readme

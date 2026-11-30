"""Build reproducible local distribution artifacts (frontend bundle + Python wheel/sdist).

Stages the built Vite SPA bundle into ``veltrix_daemon/frontend_dist`` and writes
deterministic ZIP / tar.gz archives using a fixed SOURCE_DATE_EPOCH so repeated
builds produce byte-for-byte identical SHA-256 digests.
Maintains strict ₹0 local-only tooling without external publishing.
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import io
import os
import shutil
import subprocess
import sys
import tarfile
import time
import zipfile
from collections.abc import Sequence
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
FRONTEND_DIR = REPO_ROOT / "packages" / "frontend"
FRONTEND_DIST_SRC = FRONTEND_DIR / "dist"
PACKAGED_FRONTEND_DIST = (
    REPO_ROOT / "packages" / "daemon" / "src" / "veltrix_daemon" / "frontend_dist"
)
SQLITE_MIGRATIONS_SRC = (
    REPO_ROOT / "packages" / "daemon" / "src" / "veltrix_daemon" / "storage" / "migrations"
)
DEFAULT_REPRODUCIBLE_EPOCH = 1764144000


def resolve_source_date_epoch(explicit_epoch: int | None = None) -> int:
    """Resolve deterministic build timestamp from CLI flag, environment, or Git HEAD."""
    if explicit_epoch is not None:
        return explicit_epoch
    env_epoch = os.environ.get("SOURCE_DATE_EPOCH", "").strip()
    if env_epoch.isdigit():
        return int(env_epoch)
    try:
        res = subprocess.run(
            ["git", "log", "-1", "--format=%ct"],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            check=True,
        )
        txt = res.stdout.strip()
        if txt.isdigit():
            return int(txt)
    except Exception:
        pass
    return DEFAULT_REPRODUCIBLE_EPOCH


def _find_npm_executable() -> str:
    """Resolve npm executable cleanly across Windows and POSIX hosts."""
    candidates = ["npm.cmd", "npm"] if os.name == "nt" else ["npm"]
    for candidate in candidates:
        resolved = shutil.which(candidate)
        if resolved:
            return resolved
    raise FileNotFoundError(
        "Node.js npm executable not found on PATH; cannot build frontend SPA bundle."
    )


def build_frontend_bundle() -> Path:
    """Run Vite production build for the frontend SPA and verify dist output."""
    npm_bin = _find_npm_executable()
    subprocess.run([npm_bin, "run", "build"], cwd=str(FRONTEND_DIR), check=True)
    index_path = FRONTEND_DIST_SRC / "index.html"
    if not index_path.is_file():
        raise RuntimeError(f"Frontend build completed without producing {index_path}.")
    return FRONTEND_DIST_SRC


def sync_frontend_dist(source_dist: Path = FRONTEND_DIST_SRC, epoch: int | None = None) -> Path:
    """Mirror built frontend assets into veltrix_daemon/frontend_dist deterministically."""
    if not (source_dist / "index.html").is_file():
        raise FileNotFoundError(
            f"Built frontend assets missing at {source_dist}. Run frontend build first."
        )
    if PACKAGED_FRONTEND_DIST.exists():
        shutil.rmtree(PACKAGED_FRONTEND_DIST)
    shutil.copytree(source_dist, PACKAGED_FRONTEND_DIST)
    if epoch is not None:
        for path in PACKAGED_FRONTEND_DIST.rglob("*"):
            os.utime(path, (epoch, epoch))
    return PACKAGED_FRONTEND_DIST


def normalize_wheel_archive(wheel_path: Path, epoch: int) -> None:
    """Rewrite a built wheel ZIP archive with sorted entries and fixed ZIP timestamps."""
    utc_tuple = time.gmtime(max(epoch, 315532800))[:6]
    tmp_path = wheel_path.with_suffix(".whl.tmp")

    with zipfile.ZipFile(wheel_path, "r") as src_zf:
        entries: list[tuple[zipfile.ZipInfo, bytes]] = []
        for info in sorted(src_zf.infolist(), key=lambda i: i.filename):
            if info.is_dir():
                continue
            payload = src_zf.read(info.filename)
            norm = zipfile.ZipInfo(filename=info.filename, date_time=utc_tuple)
            norm.compress_type = zipfile.ZIP_DEFLATED
            norm.create_system = 3
            mode = (info.external_attr >> 16) & 0o777
            norm_mode = 0o755 if (mode & 0o111) else 0o644
            norm.external_attr = (0o100000 | norm_mode) << 16
            entries.append((norm, payload))

    with zipfile.ZipFile(tmp_path, "w", compression=zipfile.ZIP_DEFLATED) as dst_zf:
        for norm, payload in entries:
            dst_zf.writestr(norm, payload, compress_type=zipfile.ZIP_DEFLATED)

    tmp_path.replace(wheel_path)


def normalize_sdist_archive(sdist_path: Path, epoch: int) -> None:
    """Rewrite a built .tar.gz sdist with sorted entries, zeroed ownership, and fixed mtime."""
    tmp_path = sdist_path.with_suffix(".gz.tmp")

    members_data: list[tuple[tarfile.TarInfo, bytes | None]] = []
    with tarfile.open(sdist_path, "r:gz") as src_tf:
        for member in sorted(src_tf.getmembers(), key=lambda m: m.name):
            norm = tarfile.TarInfo(name=member.name)
            norm.type = member.type
            norm.mtime = epoch
            norm.uid = 0
            norm.gid = 0
            norm.uname = ""
            norm.gname = ""
            if member.isdir():
                norm.mode = 0o755
                norm.size = 0
                members_data.append((norm, None))
            elif member.isfile():
                raw = src_tf.extractfile(member)
                payload = raw.read() if raw is not None else b""
                norm.mode = 0o755 if (member.mode & 0o111) else 0o644
                norm.size = len(payload)
                members_data.append((norm, payload))

    with (
        tmp_path.open("wb") as raw_out,
        gzip.GzipFile(filename="", mode="wb", compresslevel=9, fileobj=raw_out, mtime=epoch) as gz,
        tarfile.open(fileobj=gz, mode="w") as dst_tf,
    ):
        for norm, member_bytes in members_data:
            if member_bytes is None:
                dst_tf.addfile(norm)
            else:
                dst_tf.addfile(norm, io.BytesIO(member_bytes))

    tmp_path.replace(sdist_path)


def verify_wheel_contents(wheel_path: Path) -> list[str]:
    """Verify the built wheel contains SQL migrations and packaged SPA assets."""
    expected_sqlite_migrations = {
        f"veltrix_daemon/storage/migrations/{p.name}" for p in SQLITE_MIGRATIONS_SRC.glob("*.sql")
    }
    expected_pg_migrations = {
        f"veltrix_daemon/storage/migrations/postgres/{p.name}"
        for p in (SQLITE_MIGRATIONS_SRC / "postgres").glob("*.sql")
    }

    with zipfile.ZipFile(wheel_path) as zf:
        names = set(zf.namelist())

    missing_sqlite = sorted(expected_sqlite_migrations - names)
    missing_pg = sorted(expected_pg_migrations - names)
    missing: list[str] = []
    if missing_sqlite:
        missing.extend(missing_sqlite)
    if missing_pg:
        missing.extend(missing_pg)
    if "veltrix_daemon/frontend_dist/index.html" not in names:
        missing.append("veltrix_daemon/frontend_dist/index.html")
    if not any(n.startswith("veltrix_daemon/frontend_dist/assets/") for n in names):
        missing.append("veltrix_daemon/frontend_dist/assets/*")
    return missing


def compute_sha256(path: Path) -> str:
    """Compute hex-encoded SHA-256 digest of a file."""
    return hashlib.sha256(path.read_bytes()).hexdigest()


def build_packages(
    *,
    output_dir: Path,
    python_exe: str,
    wheel_only: bool = False,
    no_isolation: bool = True,
    source_date_epoch: int | None = None,
) -> list[Path]:
    """Invoke PEP 517 build to create deterministic wheel and optional sdist artifacts."""
    epoch = resolve_source_date_epoch(source_date_epoch)
    output_dir.mkdir(parents=True, exist_ok=True)
    cmd = [python_exe, "-m", "build", "--outdir", str(output_dir)]
    if no_isolation:
        cmd.append("--no-isolation")
    if wheel_only:
        cmd.append("--wheel")
    cmd.append(str(REPO_ROOT))

    build_env = os.environ.copy()
    build_env["SOURCE_DATE_EPOCH"] = str(epoch)
    subprocess.run(cmd, cwd=str(REPO_ROOT), env=build_env, check=True)

    artifacts = sorted(output_dir.glob("veltrix-*"))
    for artifact in artifacts:
        if artifact.suffix == ".whl":
            normalize_wheel_archive(artifact, epoch)
        elif artifact.name.endswith(".tar.gz"):
            normalize_sdist_archive(artifact, epoch)
    return artifacts


def main(argv: Sequence[str] | None = None) -> int:
    """Run local distribution build pipeline."""
    parser = argparse.ArgumentParser(
        description="Build self-contained reproducible Veltrix Python wheel and sdist packages."
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=REPO_ROOT / "dist",
        help="Destination directory for built distribution artifacts (default: dist/)",
    )
    parser.add_argument(
        "--skip-frontend",
        action="store_true",
        help="Reuse existing packages/frontend/dist without invoking npm run build",
    )
    parser.add_argument(
        "--wheel-only",
        action="store_true",
        help="Build wheel only (skip sdist)",
    )
    parser.add_argument(
        "--isolated-build",
        action="store_true",
        help="Use PEP 517 isolated build environment instead of --no-isolation",
    )
    parser.add_argument(
        "--source-date-epoch",
        type=int,
        default=None,
        help="Unix timestamp override for reproducible builds (defaults to Git HEAD timestamp)",
    )
    parser.add_argument(
        "--python",
        type=str,
        default=sys.executable,
        help="Python interpreter used to run python -m build",
    )
    args = parser.parse_args(argv)

    epoch = resolve_source_date_epoch(args.source_date_epoch)
    if not args.skip_frontend:
        build_frontend_bundle()
    sync_frontend_dist(epoch=epoch)

    artifacts = build_packages(
        output_dir=args.output_dir.resolve(),
        python_exe=args.python,
        wheel_only=args.wheel_only,
        no_isolation=not args.isolated_build,
        source_date_epoch=epoch,
    )
    wheels = [a for a in artifacts if a.suffix == ".whl"]
    if not wheels:
        raise RuntimeError(f"No .whl file produced in {args.output_dir}")

    latest_wheel = wheels[-1]
    missing = verify_wheel_contents(latest_wheel)
    if missing:
        raise RuntimeError(
            f"Built wheel {latest_wheel.name} is missing required package data: {missing}"
        )

    print(f"Distribution build verified (SOURCE_DATE_EPOCH={epoch}): {latest_wheel}")
    for artifact in artifacts:
        digest = compute_sha256(artifact)
        print(f"  - {artifact.name} ({artifact.stat().st_size:,} bytes) sha256={digest}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

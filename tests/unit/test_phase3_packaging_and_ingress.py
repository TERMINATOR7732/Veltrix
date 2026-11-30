"""Unit tests for Phase 3 and Phase 3.1: Packaging, Ingress & Routing Hardening.

Validates:
- FIND-03: Root .dockerignore exclusions and retention.
- FIND-08: Container packaging, root install contract, compose storage mounts.
- FIND-04: Frontend Vercel SPA routing and cache headers.
- FIND-07: Ingress network binding, narrowed CIDR allowlisting, and Caddy edge reverse proxy.
- FIND-01 (Correction): python-multipart dependency declaration and locked hashes.
"""

import json
from pathlib import Path

import httpx
import pytest
import yaml
from fastapi import status

from veltrix_daemon.app import _is_allowed_ingress_client, create_app
from veltrix_daemon.config import Settings
from veltrix_daemon.lifecycle import lifespan

REPO_ROOT = Path(__file__).resolve().parent.parent.parent


def test_find03_dockerignore_structure_and_rules() -> None:
    """FIND-03: Verify .dockerignore exists and enforces correct retention and exclusions."""
    dockerignore_path = REPO_ROOT / ".dockerignore"
    assert dockerignore_path.is_file(), ".dockerignore must exist at repository root"

    content = dockerignore_path.read_text(encoding="utf-8")
    lines = [
        line.strip() for line in content.splitlines() if line.strip() and not line.startswith("#")
    ]

    # Critical exclusions must be present
    assert ".git" in lines
    assert ".venv" in lines
    assert "node_modules" in lines or "**/node_modules/" in lines
    assert "data/" in lines or "**/data/" in lines
    assert "*.db" in lines
    assert "*.duckdb" in lines
    assert ".env" in lines
    assert "secrets/" in lines
    assert "tests/" in lines

    # Must NOT exclude essential source or packaging metadata
    assert "pyproject.toml" not in lines
    assert "requirements-prod.lock" not in lines
    assert "packages" not in lines
    assert "packages/daemon" not in lines


def test_find08_dockerfile_packaging_contract() -> None:
    """FIND-08: Verify Dockerfile uses standard root install and persistent volume setup."""
    dockerfile_path = REPO_ROOT / "deploy" / "docker" / "Dockerfile"
    assert dockerfile_path.is_file()

    content = dockerfile_path.read_text(encoding="utf-8")

    # Must NOT use editable install in production container
    assert "pip install --no-cache-dir -e ./packages/daemon" not in content

    # Must use standard root install
    assert "pip install --no-cache-dir --no-deps ." in content

    # Must copy pyproject.toml and README.md for packaging
    assert "COPY pyproject.toml README.md ./" in content

    # Must run as unprivileged user
    assert "USER 10001:10001" in content

    # Must target /data
    assert "VELTRIX_DATA_DIR=/data" in content
    assert "VELTRIX_SQLITE_PATH=/data/veltrix.db" in content
    assert "VELTRIX_LAKEHOUSE_DIR=/data/lakehouse" in content


def test_find08_docker_compose_specification() -> None:
    """FIND-08: Verify docker-compose.yml defines persistent mounts and zero committed secrets."""
    compose_path = REPO_ROOT / "deploy" / "docker" / "docker-compose.yml"
    assert compose_path.is_file()

    content = compose_path.read_text(encoding="utf-8")

    # Host path must be explicitly supplied by operator via VELTRIX_DATA_MOUNT
    assert "VELTRIX_DATA_MOUNT" in content
    assert "${VELTRIX_DATA_MOUNT" in content
    assert ":/data" in content

    # Network must be isolated to dedicated 172.28.0.0/24 subnet
    assert "172.28.0.0/24" in content

    # Ingress allowlist must be narrowed to dedicated subnet and loopback without testclient
    assert "VELTRIX_ALLOWED_INGRESS_HOSTS=127.0.0.1,::1,172.28.0.0/24" in content
    assert "testclient" not in content

    with open(compose_path, encoding="utf-8") as f:
        spec = yaml.safe_load(f)

    app = spec["services"]["veltrix-app"]
    proxy = spec["services"]["veltrix-proxy"]

    # Verify Caddy persistent TLS certificate volume
    assert "caddy_data:/data" in proxy["volumes"]

    # Verify port isolation: veltrix-app must not publish host ports directly
    assert "ports" not in app

    # Verify zero committed secrets
    assert "development_master_key_secret" not in content
    assert "Admin@Veltrix2026!" not in content
    assert "${VELTRIX_MASTER_KEY_SECRET" in content
    assert "${VELTRIX_JWT_SECRET" in content


def test_find04_vercel_routing_and_caching() -> None:
    """FIND-04: Verify packages/frontend/vercel.json configuration."""
    vercel_path = REPO_ROOT / "packages" / "frontend" / "vercel.json"
    assert vercel_path.is_file(), "vercel.json must exist in packages/frontend"

    with open(vercel_path, encoding="utf-8") as f:
        config = json.load(f)

    # Verify SPA fallback
    rewrites = config.get("rewrites", [])
    assert len(rewrites) >= 1
    assert rewrites[0]["destination"] == "/index.html"
    # Verify API paths are not swallowed by SPA fallback
    assert "(?!api/)" in rewrites[0]["source"]

    # Verify cache headers
    headers = {
        h["source"]: {item["key"]: item["value"] for item in h["headers"]}
        for h in config.get("headers", [])
    }

    assert "/assets/(.*)" in headers
    assert "immutable" in headers["/assets/(.*)"]["Cache-Control"]

    assert "/index.html" in headers
    assert "max-age=0" in headers["/index.html"]["Cache-Control"]


def test_find07_caddyfile_ingress_specification() -> None:
    """FIND-07: Verify Caddyfile ingress, CORS, and upstream proxy specification."""
    caddy_path = REPO_ROOT / "deploy" / "caddy" / "Caddyfile"
    assert caddy_path.is_file()

    content = caddy_path.read_text(encoding="utf-8")

    # Domain must be required without accidental fallback to localhost
    assert "{$VELTRIX_API_DOMAIN} {" in content
    assert "{$VELTRIX_API_DOMAIN:localhost}" not in content
    assert "{$VELTRIX_FRONTEND_ORIGIN}" in content

    # Upstream container routing
    assert "veltrix-app:8000" in content

    # Strict CORS (No wildcard origin)
    assert 'Access-Control-Allow-Origin "*"' not in content
    assert 'Access-Control-Allow-Origin "{$VELTRIX_FRONTEND_ORIGIN}"' in content
    assert 'Access-Control-Allow-Credentials "true"' in content
    assert 'Vary "Origin"' in content


def test_find01_python_multipart_runtime_dependency() -> None:
    """FIND-01: Verify python-multipart is declared in pyproject.toml and locked with hashes."""
    pyproject_path = REPO_ROOT / "pyproject.toml"
    assert "python-multipart" in pyproject_path.read_text(encoding="utf-8")

    lock_path = REPO_ROOT / "requirements-prod.lock"
    content = lock_path.read_text(encoding="utf-8")
    assert "python-multipart==0.0.33" in content
    expected_hash = "--hash=sha256:8f16c07b36add9da6b2ee87d3efcaf0a45a6de9c3d0a5dd94e9ccf7675a7bc45"
    assert expected_hash in content


@pytest.mark.parametrize(
    ("client_host", "allowed_spec", "is_test_env", "expected"),
    [
        # Loopback IPs always allowed regardless of environment
        ("127.0.0.1", "127.0.0.1,::1,172.28.0.0/24", False, True),
        ("::1", "127.0.0.1,::1,172.28.0.0/24", False, True),
        ("127.0.0.1", "127.0.0.1,::1,172.28.0.0/24", True, True),
        ("::1", "127.0.0.1,::1,172.28.0.0/24", True, True),
        # Synthetic test identities strictly forbidden in production (is_test_env=False)
        ("localhost", "127.0.0.1,::1,localhost,testclient", False, False),
        ("testclient", "127.0.0.1,::1,localhost,testclient", False, False),
        ("localhost", "127.0.0.1,::1,172.28.0.0/24", False, False),
        ("testclient", "127.0.0.1,::1,172.28.0.0/24", False, False),
        # Synthetic test identities permitted ONLY when is_test_env=True
        ("localhost", "127.0.0.1,::1,localhost,testclient", True, True),
        ("testclient", "127.0.0.1,::1,localhost,testclient", True, True),
        # With narrowed dedicated Docker subnet 172.28.0.0/24
        ("172.28.0.2", "127.0.0.1,::1,172.28.0.0/24", False, True),
        ("172.28.0.254", "127.0.0.1,::1,172.28.0.0/24", False, True),
        ("172.28.0.2", "127.0.0.1,::1,172.28.0.0/24", True, True),
        # Unrelated private subnets must be REJECTED in all environments
        ("172.16.5.1", "127.0.0.1,::1,172.28.0.0/24", False, False),
        ("10.0.2.15", "127.0.0.1,::1,172.28.0.0/24", False, False),
        ("192.168.1.150", "127.0.0.1,::1,172.28.0.0/24", False, False),
        # Public IP must be REJECTED in all environments
        ("203.0.113.195", "127.0.0.1,::1,172.28.0.0/24", False, False),
        ("203.0.113.195", "127.0.0.1,::1,172.28.0.0/24", True, False),
        # Malformed / invalid CIDR must fail safely
        ("172.28.0.2", "127.0.0.1,invalid-cidr/999,bad_syntax", False, False),
        ("invalid-ip", "127.0.0.1,::1,172.28.0.0/24", False, False),
        ("", "127.0.0.1,::1,172.28.0.0/24", False, False),
        # Empty allowlist fails safely (loopbacks still allowed, external rejected)
        ("127.0.0.1", "", False, True),
        ("172.28.0.2", "", False, False),
    ],
)
def test_is_allowed_ingress_client_logic(
    client_host: str, allowed_spec: str, is_test_env: bool, expected: bool
) -> None:
    """FIND-07: Verify ingress validation across loopbacks, synthetic IDs, and CIDR."""
    assert (
        _is_allowed_ingress_client(client_host, allowed_spec, is_test_env=is_test_env) is expected
    )


@pytest.mark.asyncio
async def test_production_ingress_guard_with_narrowed_docker_bridge() -> None:
    """FIND-07: Verify FastAPI ingress guard permits dedicated Caddy proxy and rejects others."""
    settings = Settings(
        env="production",
        host="0.0.0.0",
        master_key_secret="p" * 32,
        jwt_secret="j" * 32,
        bootstrap_admin_password="ProductionAdminSecret2026!",
        allowed_ingress_hosts="127.0.0.1,::1,172.28.0.0/24",
    )
    app = create_app(settings)

    async with (
        lifespan(app),
        # 1. Packet from Caddy over dedicated bridge (172.28.0.2)
        httpx.AsyncClient(
            transport=httpx.ASGITransport(
                app=app,
                client=("172.28.0.2", 54321),
            ),
            base_url="http://127.0.0.1:8000",
        ) as caddy_client,
        # 2. Packet from unrelated private subnet (10.0.0.5)
        httpx.AsyncClient(
            transport=httpx.ASGITransport(
                app=app,
                client=("10.0.0.5", 54321),
            ),
            base_url="http://127.0.0.1:8000",
        ) as unrelated_private_client,
        # 3. Packet from public Internet host (203.0.113.195)
        httpx.AsyncClient(
            transport=httpx.ASGITransport(
                app=app,
                client=("203.0.113.195", 54321),
            ),
            base_url="http://127.0.0.1:8000",
        ) as public_client,
    ):
        res_proxy = await caddy_client.get("/healthz")
        assert res_proxy.status_code == status.HTTP_200_OK
        assert "Access-Control-Allow-Origin" not in res_proxy.headers

        res_unrelated = await unrelated_private_client.get("/healthz")
        assert res_unrelated.status_code == status.HTTP_403_FORBIDDEN
        assert "Direct external ingress rejected" in res_unrelated.json()["message"]

        res_public = await public_client.get("/healthz")
        assert res_public.status_code == status.HTTP_403_FORBIDDEN
        assert "Direct external ingress rejected" in res_public.json()["message"]

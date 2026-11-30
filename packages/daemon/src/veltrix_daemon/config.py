"""Configuration Management for Veltrix Daemon.

Provides strongly-typed settings using Pydantic Settings, centralized defaults,
environment variable overrides, and resilient fallback mechanisms.
"""

import logging
import os
import re
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal, Self
from urllib.parse import parse_qs, unquote, urlencode, urlsplit, urlunsplit

from pydantic import AliasChoices, Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

logger = logging.getLogger(__name__)

ALLOWED_PG_SSLMODES: frozenset[str] = frozenset({"require", "verify-ca", "verify-full"})
_SENSITIVE_QUERY_PARAM_RE = re.compile(r"(password|secret|token|key|pass|auth)", re.IGNORECASE)

FORBIDDEN_RUNTIME_ROLES: frozenset[str] = frozenset(
    {
        "veltrix_admin",
        "postgres",
        "neondb_owner",
        "cloudsqladmin",
        "root",
        "admin",
    }
)
APP_EXPECTED_LOGIN_ROLE: str = "veltrix_app_login"
AUTH_EXPECTED_LOGIN_ROLE: str = "veltrix_auth_login"


def mask_database_url(url: str) -> str:
    """Return a secret-safe representation of a database URL with credentials redacted."""
    stripped = url.strip()
    if not stripped:
        return "<empty-database-url>"
    try:
        parsed = urlsplit(stripped)
    except ValueError:
        return "<redacted-database-url>"

    scheme = parsed.scheme or "postgresql"
    if not parsed.hostname:
        return f"{scheme}://<redacted>"

    host = parsed.hostname
    if ":" in host:
        host = f"[{host}]"

    port_suffix = ""
    try:
        if parsed.port is not None:
            port_suffix = f":{parsed.port}"
    except ValueError:
        port_suffix = ":<invalid-port>"

    has_credentials = parsed.username is not None or parsed.password is not None
    auth_prefix = "***:***@" if has_credentials else ""
    netloc = f"{auth_prefix}{host}{port_suffix}"

    safe_query = ""
    if parsed.query:
        params = parse_qs(parsed.query, keep_blank_values=True)
        redacted_params: dict[str, list[str]] = {}
        for k, vals in params.items():
            if _SENSITIVE_QUERY_PARAM_RE.search(k):
                redacted_params[k] = ["[REDACTED]"]
            else:
                redacted_params[k] = vals
        safe_query = urlencode(redacted_params, doseq=True)

    return urlunsplit((scheme, netloc, parsed.path, safe_query, ""))


def validate_and_normalize_postgres_url(
    url: str,
    sslmode: str = "require",
    connect_timeout_sec: int | None = None,
) -> str:
    """Validate a PostgreSQL connection URL and enforce TLS sslmode without leaking secrets."""
    if sslmode not in ALLOWED_PG_SSLMODES:
        raise ValueError(
            f"Unsupported PostgreSQL sslmode '{sslmode}'. "
            f"Must be one of: {', '.join(sorted(ALLOWED_PG_SSLMODES))}."
        )

    stripped = url.strip()
    if not stripped:
        raise ValueError("PostgreSQL connection URL cannot be empty.")

    try:
        parsed = urlsplit(stripped)
    except ValueError as exc:
        raise ValueError("Invalid PostgreSQL connection URL format.") from exc

    scheme = parsed.scheme.lower()
    if scheme not in {"postgresql", "postgres"}:
        shown_scheme = parsed.scheme if parsed.scheme else "<missing>"
        raise ValueError(
            f"Unsupported database URL scheme '{shown_scheme}'. "
            "Expected 'postgresql' or 'postgres'."
        )

    if not parsed.hostname:
        raise ValueError("Invalid PostgreSQL connection URL: missing hostname.")

    try:
        port = parsed.port
    except ValueError as exc:
        raise ValueError("Invalid PostgreSQL connection URL: invalid port number.") from exc

    db_name = parsed.path.lstrip("/")
    if not db_name:
        raise ValueError("Invalid PostgreSQL connection URL: missing database name.")

    query_params = parse_qs(parsed.query, keep_blank_values=True)
    # Check case-insensitively for sslmode parameters in URL query string
    sslmode_keys = [k for k in query_params if k.lower() == "sslmode"]
    effective_sslmode = sslmode
    if sslmode_keys:
        raw_modes = [
            m.strip().lower() for key in sslmode_keys for m in query_params[key] if m.strip()
        ]
        if not raw_modes:
            raise ValueError("Invalid PostgreSQL connection URL: empty sslmode parameter.")
        for mode in raw_modes:
            if mode not in ALLOWED_PG_SSLMODES:
                raise ValueError(
                    f"Insecure or unsupported PostgreSQL sslmode '{mode}'. "
                    f"TLS is mandatory ({', '.join(sorted(ALLOWED_PG_SSLMODES))})."
                )
        effective_sslmode = raw_modes[-1]
        for key in sslmode_keys:
            del query_params[key]

    query_params["sslmode"] = [effective_sslmode]

    if connect_timeout_sec is not None:
        has_timeout = any(k.lower() == "connect_timeout" for k in query_params)
        if not has_timeout:
            query_params["connect_timeout"] = [str(connect_timeout_sec)]

    normalized_scheme = "postgresql"
    host = parsed.hostname
    if ":" in host:
        host = f"[{host}]"
    port_suffix = f":{port}" if port is not None else ""
    auth_prefix = ""
    if parsed.username is not None or parsed.password is not None:
        user_part = parsed.username or ""
        pass_part = f":{parsed.password}" if parsed.password is not None else ""
        auth_prefix = f"{user_part}{pass_part}@"
    netloc = f"{auth_prefix}{host}{port_suffix}"

    normalized_query = urlencode(query_params, doseq=True)
    return urlunsplit((normalized_scheme, netloc, parsed.path, normalized_query, ""))


def normalize_url_for_identity_check(url: str) -> dict[str, Any]:
    """Parse and normalize PostgreSQL URL components for identity and endpoint comparison.

    Important limitation:
    Static configuration cannot reliably establish that 'localhost', '127.0.0.1', a hostname
    alias, and a remote address resolve to the same PostgreSQL server. Static validation enforces
    syntactic, username, and endpoint parameter separation without performing network DNS
    resolution.
    """
    stripped = url.strip()
    parsed = urlsplit(stripped)
    scheme = parsed.scheme.lower()
    host = (parsed.hostname or "").strip().lower()
    if host.startswith("[") and host.endswith("]"):
        host = host[1:-1]
    port = parsed.port if parsed.port is not None else 5432
    db = parsed.path.lstrip("/").strip().lower()
    username = unquote(parsed.username or "").strip().lower() if parsed.username else None

    # Parse and sort query parameters
    query_params = parse_qs(parsed.query, keep_blank_values=True)
    sorted_query_items = sorted((k.lower(), sorted(v)) for k, v in query_params.items())

    return {
        "scheme": scheme,
        "host": host,
        "port": port,
        "db": db,
        "username": username,
        "query": sorted_query_items,
    }


class Settings(BaseSettings):
    """Veltrix Daemon Application Settings."""

    model_config = SettingsConfigDict(
        env_prefix="VELTRIX_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        hide_input_in_errors=True,
        populate_by_name=True,
    )

    # Runtime Environment
    env: Literal["development", "test", "production"] = "development"
    profile: Literal["standard", "constrained"] = "standard"

    # Daemon Network Binding (Localhost loopback by default)
    host: str = Field(default="127.0.0.1", description="FastAPI bind address")
    port: int = Field(default=8000, description="FastAPI listen port")

    # Ingress Reverse Proxy (Caddy)
    ingress_host: str = Field(default="127.0.0.1", description="Caddy bind address")
    ingress_port: int = Field(default=8080, description="Caddy listen port")
    max_body_size_mb: int = Field(default=100, description="Ratified ingress request ceiling in MB")
    allowed_ingress_hosts: str = Field(
        default="127.0.0.1,::1,localhost,testclient",
        description="Comma-separated allowed client IPs, hostnames, or CIDRs for direct ingress",
    )
    trusted_origins: list[str] = Field(
        default_factory=lambda: [
            "http://127.0.0.1:8080",
            "http://localhost:8080",
            "http://127.0.0.1:8000",
            "http://localhost:8000",
            "http://127.0.0.1:5173",
            "http://localhost:5173",
        ],
        validation_alias=AliasChoices("VELTRIX_TRUSTED_ORIGINS", "TRUSTED_ORIGINS"),
        description="Allowed web origins for CSRF origin validation",
    )

    # Structured Logging
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO"
    log_format: Literal["json", "text"] = "json"

    # Storage Paths
    data_dir: Path = Field(default=Path("data"), description="Base persistent data directory")
    lakehouse_dir: Path = Field(
        default=Path("data/lakehouse"), description="FOCUS 1.2 Parquet store"
    )
    sqlite_path: Path = Field(
        default=Path("data/veltrix.db"), description="Transactional SQLite file"
    )
    frontend_dist_dir: Path | None = Field(
        default=None,
        description="Optional override directory containing built frontend SPA assets",
    )

    # Database Backend Configuration (SQLite default; PostgreSQL when database_url is set)
    database_url: str | None = Field(
        default=None,
        validation_alias=AliasChoices("VELTRIX_DATABASE_URL", "DATABASE_URL"),
        description=(
            "Optional PostgreSQL runtime connection URL (defaults to local SQLite when unset)"
        ),
    )
    auth_database_url: str | None = Field(
        default=None,
        validation_alias=AliasChoices("VELTRIX_AUTH_DATABASE_URL", "AUTH_DATABASE_URL"),
        description=(
            "Dedicated PostgreSQL authentication connection URL (must connect using a distinct "
            "login role granted membership in 'veltrix_auth')"
        ),
    )
    postgres_auth_enabled: bool | None = Field(
        default=None,
        validation_alias=AliasChoices("VELTRIX_POSTGRES_AUTH_ENABLED", "POSTGRES_AUTH_ENABLED"),
        description=(
            "Explicit toggle for PostgreSQL authentication pool requirement. When true, "
            "VELTRIX_AUTH_DATABASE_URL is mandatory and cannot fall back to SQLite or ordinary URL."
        ),
    )
    migration_database_url: str | None = Field(
        default=None,
        validation_alias=AliasChoices("VELTRIX_MIGRATION_DATABASE_URL", "MIGRATION_DATABASE_URL"),
        description=(
            "Privileged PostgreSQL migration-owner URL used ONLY by explicit migration commands"
        ),
    )
    db_pool_min_size: int = Field(default=1, description="Minimum PostgreSQL connection pool size")
    db_pool_max_size: int = Field(default=5, description="Maximum PostgreSQL connection pool size")
    db_pool_timeout_sec: float = Field(
        default=10.0, description="Maximum seconds to wait for a pooled connection"
    )
    db_connect_timeout_sec: int = Field(
        default=10, description="PostgreSQL TCP/TLS connection timeout in seconds"
    )
    db_sslmode: Literal["require", "verify-ca", "verify-full"] = Field(
        default="require", description="Enforced PostgreSQL TLS sslmode"
    )
    auth_db_pool_min_size: int = Field(
        default=1, description="Minimum PostgreSQL authentication connection pool size"
    )
    auth_db_pool_max_size: int = Field(
        default=3, description="Maximum PostgreSQL authentication connection pool size"
    )
    auth_db_pool_timeout_sec: float = Field(
        default=10.0, description="Maximum seconds to wait for a pooled authentication connection"
    )
    auth_db_connect_timeout_sec: int = Field(
        default=10, description="PostgreSQL TCP/TLS authentication connection timeout in seconds"
    )
    auth_db_sslmode: Literal["require", "verify-ca", "verify-full"] = Field(
        default="require",
        description="Enforced PostgreSQL TLS sslmode for authentication connection",
    )
    db_expected_login_role: str = Field(
        default="veltrix_app_login",
        validation_alias=AliasChoices("VELTRIX_DB_EXPECTED_LOGIN_ROLE", "DB_EXPECTED_LOGIN_ROLE"),
        description="Expected PostgreSQL login role identity for ordinary database pool",
    )
    auth_db_expected_login_role: str = Field(
        default="veltrix_auth_login",
        validation_alias=AliasChoices(
            "VELTRIX_AUTH_DB_EXPECTED_LOGIN_ROLE", "AUTH_DB_EXPECTED_LOGIN_ROLE"
        ),
        description="Expected PostgreSQL login role identity for authentication pool",
    )

    # Security & Keys (Development defaults; must be overridden in production)
    master_key_secret: str = Field(
        default="development_master_key_secret_not_for_prod",
        description="Argon2id Master Key Derivation Secret",
    )
    jwt_secret: str = Field(
        default="development_jwt_secret_not_for_prod",
        description="JWT Local Auth Token Signing Secret",
    )
    access_token_expire_minutes: int = Field(
        default=60, description="Token expiration window in minutes"
    )
    session_idle_hours: int = Field(default=8, description="Session idle timeout in hours")
    session_max_hours: int = Field(
        default=24, description="Session absolute maximum lifetime in hours"
    )
    bootstrap_admin_email: str = Field(
        default="admin@veltrix.local", description="Initial platform admin email"
    )
    bootstrap_admin_password: str = Field(
        default="Admin@Veltrix2026!", description="Initial platform admin password"
    )
    bootstrap_admin_org: str = Field(
        default="Default Organization", description="Initial platform organization name"
    )
    bootstrap_admin_org_slug: str = Field(
        default="default-org", description="Initial platform organization slug"
    )

    # Process Management
    pid_file: Path = Field(default=Path("daemon.pid"), description="Daemon PID lockfile path")
    graceful_shutdown_timeout_sec: int = Field(
        default=15, description="Maximum wait time for graceful drain"
    )

    @field_validator("port", "ingress_port")
    @classmethod
    def validate_port_range(cls, v: int) -> int:
        """Validate TCP port range."""
        if not (1 <= v <= 65535):
            raise ValueError(f"Port must be between 1 and 65535, got {v}")
        return v

    @field_validator("max_body_size_mb")
    @classmethod
    def validate_max_body_size(cls, v: int) -> int:
        """Validate max body size is positive."""
        if v <= 0:
            raise ValueError(f"Max body size must be positive, got {v}")
        return v

    @field_validator("trusted_origins", mode="before")
    @classmethod
    def normalize_trusted_origins(cls, v: object) -> list[str]:
        """Parse trusted origins from comma-separated string, JSON list, or iterable."""
        if v is None:
            return []
        if isinstance(v, str):
            clean_str = v.strip()
            if clean_str.startswith("[") and clean_str.endswith("]"):
                import json

                try:
                    parsed = json.loads(clean_str)
                    if isinstance(parsed, list):
                        return [
                            str(item).strip().rstrip("/") for item in parsed if str(item).strip()
                        ]
                except Exception:
                    pass
            return [part.strip().rstrip("/") for part in clean_str.split(",") if part.strip()]
        if isinstance(v, (list, tuple, set)):
            return [str(item).strip().rstrip("/") for item in v if str(item).strip()]
        return []

    @field_validator("database_url", "migration_database_url", "auth_database_url", mode="before")
    @classmethod
    def normalize_empty_database_url(cls, v: object) -> str | None:
        """Treat empty or whitespace-only database URLs as unset."""
        if v is None:
            return None
        if not isinstance(v, str):
            raise ValueError("database URL must be a string")
        stripped = v.strip()
        return stripped if stripped else None

    @field_validator(
        "db_pool_min_size",
        "db_pool_max_size",
        "db_connect_timeout_sec",
        "auth_db_pool_min_size",
        "auth_db_pool_max_size",
        "auth_db_connect_timeout_sec",
    )
    @classmethod
    def validate_positive_db_ints(cls, v: int) -> int:
        """Validate positive integer database pool and timeout parameters."""
        if v < 1:
            raise ValueError(f"Database configuration parameter must be >= 1, got {v}")
        return v

    @field_validator("db_pool_timeout_sec", "auth_db_pool_timeout_sec")
    @classmethod
    def validate_db_pool_timeout(cls, v: float) -> float:
        """Validate positive pool acquisition timeout."""
        if v <= 0:
            raise ValueError(f"db_pool_timeout_sec must be positive, got {v}")
        return v

    @property
    def is_postgres_auth_enabled(self) -> bool:
        """Return True if PostgreSQL authentication pool is enabled.

        When database_url is configured, PostgreSQL auth is mandatory across all
        environment modes (development, test, production).
        """
        if self.postgres_auth_enabled is not None:
            return self.postgres_auth_enabled
        return bool(self.database_url is not None or self.auth_database_url is not None)

    @model_validator(mode="after")
    def validate_database_configuration(self) -> Self:
        """Validate PostgreSQL pool bounds and connection URL when PostgreSQL is configured."""
        if self.db_pool_max_size < self.db_pool_min_size:
            raise ValueError(
                "Invalid database pool sizing: db_pool_max_size "
                f"({self.db_pool_max_size}) must be >= db_pool_min_size ({self.db_pool_min_size})."
            )
        if self.auth_db_pool_max_size < self.auth_db_pool_min_size:
            raise ValueError(
                "Invalid database pool sizing: auth_db_pool_max_size "
                f"({self.auth_db_pool_max_size}) must be >= "
                f"auth_db_pool_min_size ({self.auth_db_pool_min_size})."
            )

        # F-01: Validate expected login roles
        if not self.db_expected_login_role or not self.db_expected_login_role.strip():
            raise ValueError("db_expected_login_role cannot be empty or blank.")
        if not self.auth_db_expected_login_role or not self.auth_db_expected_login_role.strip():
            raise ValueError("auth_db_expected_login_role cannot be empty or blank.")

        self.db_expected_login_role = self.db_expected_login_role.strip()
        self.auth_db_expected_login_role = self.auth_db_expected_login_role.strip()

        if self.db_expected_login_role.lower() in FORBIDDEN_RUNTIME_ROLES:
            raise ValueError(
                f"Security violation: db_expected_login_role cannot be administrative role "
                f"'{self.db_expected_login_role}'."
            )
        if self.auth_db_expected_login_role.lower() in FORBIDDEN_RUNTIME_ROLES:
            raise ValueError(
                f"Security violation: auth_db_expected_login_role cannot be administrative role "
                f"'{self.auth_db_expected_login_role}'."
            )
        if self.db_expected_login_role.lower() in {
            "veltrix_auth",
            "veltrix_auth_login",
            "veltrix_auth_definer",
        }:
            raise ValueError(
                f"Security violation: db_expected_login_role cannot be authentication role "
                f"'{self.db_expected_login_role}'."
            )
        if self.auth_db_expected_login_role.lower() in {
            "veltrix_app",
            "veltrix_app_login",
            "veltrix_auth_definer",
        }:
            raise ValueError(
                f"Security violation: auth_db_expected_login_role cannot be application role "
                f"'{self.auth_db_expected_login_role}'."
            )
        if self.db_expected_login_role.lower() == self.auth_db_expected_login_role.lower():
            raise ValueError(
                f"Security violation: auth_db_expected_login_role cannot be identical to "
                f"db_expected_login_role ('{self.auth_db_expected_login_role}'). "
                "Dedicated credentials and distinct login identities are mandatory."
            )

        if (
            self.database_url is not None
            and self.auth_database_url is not None
            and self.database_url.strip() == self.auth_database_url.strip()
        ):
            raise ValueError(
                "Security violation: VELTRIX_AUTH_DATABASE_URL cannot be identical to "
                "VELTRIX_DATABASE_URL. Authentication must connect using a dedicated "
                "identity granted membership in 'veltrix_auth'."
            )

        if self.database_url is not None and self.postgres_auth_enabled is False:
            raise ValueError(
                "Security violation: PostgreSQL backend requires a dedicated authentication pool; "
                "postgres_auth_enabled cannot be False when database_url is configured."
            )

        if self.database_url is not None:
            self.database_url = validate_and_normalize_postgres_url(
                self.database_url,
                sslmode=self.db_sslmode,
                connect_timeout_sec=self.db_connect_timeout_sec,
            )
            parsed_db = urlsplit(self.database_url)
            if parsed_db.username:
                db_user = unquote(parsed_db.username).strip().lower()
                if db_user != self.db_expected_login_role.lower():
                    raise ValueError(
                        f"Configuration mismatch: VELTRIX_DATABASE_URL username ('{db_user}') "
                        f"does not match expected ordinary login role "
                        f"('{self.db_expected_login_role}')."
                    )

        if self.auth_database_url is not None:
            self.auth_database_url = validate_and_normalize_postgres_url(
                self.auth_database_url,
                sslmode=self.auth_db_sslmode,
                connect_timeout_sec=self.auth_db_connect_timeout_sec,
            )
            parsed_auth = urlsplit(self.auth_database_url)
            if parsed_auth.username:
                auth_user = unquote(parsed_auth.username).strip().lower()
                if auth_user != self.auth_db_expected_login_role.lower():
                    raise ValueError(
                        "Configuration mismatch: VELTRIX_AUTH_DATABASE_URL username "
                        f"('{auth_user}') does not match expected authentication login role "
                        f"('{self.auth_db_expected_login_role}')."
                    )

        # F-03: Strengthened connection identity and endpoint collision validation
        if self.database_url is not None and self.auth_database_url is not None:
            norm_db = normalize_url_for_identity_check(self.database_url)
            norm_auth = normalize_url_for_identity_check(self.auth_database_url)

            # Check identical usernames
            if (
                norm_db["username"]
                and norm_auth["username"]
                and norm_db["username"] == norm_auth["username"]
            ):
                raise ValueError(
                    f"Security violation: VELTRIX_AUTH_DATABASE_URL and VELTRIX_DATABASE_URL "
                    f"cannot use the same login identity ('{norm_auth['username']}'). "
                    "Dedicated authentication credentials required."
                )

            # Check identical normalized connection endpoint and parameters
            is_same_host = norm_db["host"] == norm_auth["host"]
            is_same_port = norm_db["port"] == norm_auth["port"]
            is_same_db = norm_db["db"] == norm_auth["db"]
            is_same_user = norm_db["username"] == norm_auth["username"]
            is_same_query = norm_db["query"] == norm_auth["query"]

            if is_same_host and is_same_port and is_same_db and is_same_user and is_same_query:
                raise ValueError(
                    "Security violation: VELTRIX_AUTH_DATABASE_URL cannot connect to the "
                    "identical identity and endpoint as VELTRIX_DATABASE_URL."
                )

            if self.auth_database_url == self.database_url:
                raise ValueError(
                    "Security violation: VELTRIX_AUTH_DATABASE_URL cannot be identical to "
                    "VELTRIX_DATABASE_URL. Authentication must connect using a dedicated "
                    "identity granted membership in 'veltrix_auth'."
                )

        if self.migration_database_url is not None:
            self.migration_database_url = validate_and_normalize_postgres_url(
                self.migration_database_url,
                sslmode=self.db_sslmode,
                connect_timeout_sec=self.db_connect_timeout_sec,
            )
        return self

    @model_validator(mode="after")
    def adjust_test_paths(self) -> Self:
        """Isolate PID lockfile under data_dir in test mode or pytest runs."""
        is_test = self.env == "test" or os.environ.get("PYTEST_CURRENT_TEST")
        if is_test and self.pid_file == Path("daemon.pid"):
            self.pid_file = self.data_dir / "daemon.pid"
        return self

    @model_validator(mode="after")
    def derive_storage_paths(self) -> Self:
        """Ensure sub-paths dynamically derive from data_dir when not explicitly overridden."""
        if self.lakehouse_dir == Path("data/lakehouse") and self.data_dir != Path("data"):
            self.lakehouse_dir = self.data_dir / "lakehouse"
        if self.sqlite_path == Path("data/veltrix.db") and self.data_dir != Path("data"):
            self.sqlite_path = self.data_dir / "veltrix.db"
        if self.pid_file == Path("daemon.pid") and self.data_dir != Path("data"):
            self.pid_file = self.data_dir / "daemon.pid"
        return self

    @model_validator(mode="after")
    def include_frontend_origin(self) -> Self:
        """Ensure VELTRIX_FRONTEND_ORIGIN is included in trusted_origins if set."""
        frontend_env = os.environ.get("VELTRIX_FRONTEND_ORIGIN")
        if frontend_env and frontend_env.strip():
            origin = frontend_env.strip().rstrip("/")
            if origin not in self.trusted_origins:
                self.trusted_origins.append(origin)
        return self

    @model_validator(mode="after")
    def enforce_production_security(self) -> Self:
        """Enforce strict fail-closed security controls when running in production."""
        if self.env == "production":
            insecure_master = "development_master_key_secret_not_for_prod"
            insecure_jwt = "development_jwt_secret_not_for_prod"

            # 1. Master Key Validation
            if not self.master_key_secret or self.master_key_secret == insecure_master:
                raise ValueError(
                    "Production security violation: VELTRIX_MASTER_KEY_SECRET must be configured "
                    "with a strong, non-default 256-bit secret when VELTRIX_ENV=production."
                )
            if len(self.master_key_secret) < 32:
                raise ValueError(
                    "Production security violation: VELTRIX_MASTER_KEY_SECRET "
                    "must be at least 32 characters."
                )

            # 2. JWT Secret Validation
            if not self.jwt_secret or self.jwt_secret == insecure_jwt:
                raise ValueError(
                    "Production security violation: VELTRIX_JWT_SECRET must be configured "
                    "with a strong, non-default secret when VELTRIX_ENV=production."
                )
            if len(self.jwt_secret) < 32:
                raise ValueError(
                    "Production security violation: VELTRIX_JWT_SECRET "
                    "must be at least 32 characters."
                )

            # 3. Session Lifetime Safeguards
            if self.session_idle_hours > 24:
                raise ValueError(
                    "Production configuration error: session_idle_hours cannot exceed 24 hours."
                )
            if self.session_max_hours > 72:
                raise ValueError(
                    "Production configuration error: session_max_hours cannot exceed 72 hours."
                )

            # 4. Bootstrap Admin Credentials Validation
            if (
                not self.bootstrap_admin_password
                or self.bootstrap_admin_password == "Admin@Veltrix2026!"
            ):
                raise ValueError(
                    "Production security violation: VELTRIX_BOOTSTRAP_ADMIN_PASSWORD must be "
                    "configured with a strong, non-default password when VELTRIX_ENV=production."
                )
            if len(self.bootstrap_admin_password) < 12:
                raise ValueError(
                    "Production security violation: VELTRIX_BOOTSTRAP_ADMIN_PASSWORD "
                    "must be at least 12 characters."
                )
            if not self.bootstrap_admin_email or "@" not in self.bootstrap_admin_email:
                raise ValueError(
                    "Production configuration error: VELTRIX_BOOTSTRAP_ADMIN_EMAIL "
                    "must be a valid email address."
                )

            # 5. Dedicated PostgreSQL Auth Connection in Production
            if self.database_url is not None and not self.auth_database_url:
                raise ValueError(
                    "Production security violation: VELTRIX_AUTH_DATABASE_URL must be configured "
                    "when running under PostgreSQL in production."
                )

        return self


@lru_cache
def get_settings() -> Settings:
    """Retrieve cached application settings singleton."""
    return load_settings_safe()


def load_settings_safe() -> Settings:
    """Load settings with automatic fallback to safe defaults on corrupted env.

    Implements SCN-P07-2-002: Corrupted Environment Configuration Fallback to Safe Defaults.
    In production (VELTRIX_ENV=production), fails closed immediately.
    """
    try:
        return Settings()
    except Exception as exc:
        if os.environ.get("VELTRIX_ENV") == "production":
            logger.critical("Fatal production configuration error: %s", exc)
            raise
        explicit_db_url = (
            os.environ.get("VELTRIX_DATABASE_URL", "").strip()
            or os.environ.get("DATABASE_URL", "").strip()
            or os.environ.get("VELTRIX_AUTH_DATABASE_URL", "").strip()
            or os.environ.get("AUTH_DATABASE_URL", "").strip()
            or os.environ.get("VELTRIX_MIGRATION_DATABASE_URL", "").strip()
            or os.environ.get("MIGRATION_DATABASE_URL", "").strip()
        )
        if explicit_db_url:
            logger.critical(
                "Fatal database configuration error for explicitly configured URL (%s): %s",
                mask_database_url(explicit_db_url),
                exc,
            )
            raise
        logger.warning(
            "Corrupted or invalid environment configuration encountered (%s). "
            "Falling back to safe built-in defaults.",
            exc,
        )
        return Settings.model_construct(
            env="development",
            profile="standard",
            host="127.0.0.1",
            port=8000,
            ingress_host="127.0.0.1",
            ingress_port=8080,
            max_body_size_mb=100,
            allowed_ingress_hosts="127.0.0.1,::1,localhost,testclient",
            log_level="INFO",
            log_format="json",
            data_dir=Path("data"),
            lakehouse_dir=Path("data/lakehouse"),
            sqlite_path=Path("data/veltrix.db"),
            database_url=None,
            migration_database_url=None,
            db_pool_min_size=1,
            db_pool_max_size=5,
            db_pool_timeout_sec=10.0,
            db_connect_timeout_sec=10,
            db_sslmode="require",
            master_key_secret=str(Settings.model_fields["master_key_secret"].default),
            jwt_secret=str(Settings.model_fields["jwt_secret"].default),
            access_token_expire_minutes=60,
            pid_file=Path("daemon.pid"),
            graceful_shutdown_timeout_sec=15,
        )

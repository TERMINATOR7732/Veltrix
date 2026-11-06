"""Configuration Management for Veltrix Daemon.

Provides strongly-typed settings using Pydantic Settings, centralized defaults,
environment variable overrides, and resilient fallback mechanisms.
"""

import logging
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

logger = logging.getLogger(__name__)


class Settings(BaseSettings):
    """Veltrix Daemon Application Settings."""

    model_config = SettingsConfigDict(
        env_prefix="VELTRIX_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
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


@lru_cache
def get_settings() -> Settings:
    """Retrieve cached application settings singleton."""
    return load_settings_safe()


def load_settings_safe() -> Settings:
    """Load settings with automatic fallback to safe defaults on corrupted env.

    Implements SCN-P07-2-002: Corrupted Environment Configuration Fallback to Safe Defaults.
    """
    try:
        return Settings()
    except Exception as exc:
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
            log_level="INFO",
            log_format="json",
            data_dir=Path("data"),
            lakehouse_dir=Path("data/lakehouse"),
            sqlite_path=Path("data/veltrix.db"),
            master_key_secret="development_master_key_secret_not_for_prod",
            jwt_secret="development_jwt_secret_not_for_prod",
            access_token_expire_minutes=60,
            pid_file=Path("daemon.pid"),
            graceful_shutdown_timeout_sec=15,
        )

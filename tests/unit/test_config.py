"""Unit Tests for Veltrix Configuration Management."""

import os
from unittest.mock import patch

import pytest
from pydantic import ValidationError

from veltrix_daemon.config import Settings, get_settings, load_settings_safe


def test_default_settings() -> None:
    """Verify default configuration values."""
    settings = Settings()
    assert settings.env == "development"
    assert settings.profile == "standard"
    assert settings.host == "127.0.0.1"
    assert settings.port == 8000
    assert settings.ingress_host == "127.0.0.1"
    assert settings.ingress_port == 8080
    assert settings.max_body_size_mb == 100
    assert settings.log_level == "INFO"
    assert settings.log_format == "json"


def test_port_validation() -> None:
    """Verify that invalid TCP ports raise ValidationError."""
    with pytest.raises(ValidationError):
        Settings(port=0)

    with pytest.raises(ValidationError):
        Settings(port=70000)

    with pytest.raises(ValidationError):
        Settings(ingress_port=-1)


def test_max_body_size_validation() -> None:
    """Verify that non-positive max body sizes raise ValidationError."""
    with pytest.raises(ValidationError):
        Settings(max_body_size_mb=0)

    with pytest.raises(ValidationError):
        Settings(max_body_size_mb=-50)


def test_env_variable_overrides() -> None:
    """Verify that environment variables properly override defaults."""
    env_vars = {
        "VELTRIX_ENV": "production",
        "VELTRIX_PROFILE": "constrained",
        "VELTRIX_PORT": "9000",
        "VELTRIX_MAX_BODY_SIZE_MB": "200",
        "VELTRIX_LOG_LEVEL": "WARNING",
        "VELTRIX_MASTER_KEY_SECRET": "a" * 32,
        "VELTRIX_JWT_SECRET": "b" * 32,
        "VELTRIX_BOOTSTRAP_ADMIN_PASSWORD": "ProductionAdminSecret2026!",
    }
    with patch.dict(os.environ, env_vars):
        settings = Settings()
        assert settings.env == "production"
        assert settings.profile == "constrained"
        assert settings.port == 9000
        assert settings.max_body_size_mb == 200
        assert settings.log_level == "WARNING"


def test_corrupted_env_fallback_to_safe_defaults() -> None:
    """Verify SCN-P07-2-002: Corrupted environment falls back to safe defaults."""
    # Inject an invalid non-integer port into the environment
    with patch.dict(os.environ, {"VELTRIX_PORT": "not_an_int"}):
        settings = load_settings_safe()
        # Should gracefully return defaults rather than crashing
        assert settings.port == 8000
        assert settings.host == "127.0.0.1"
        assert settings.max_body_size_mb == 100


def test_get_settings_cached() -> None:
    """Verify get_settings returns a cached instance."""
    s1 = get_settings()
    s2 = get_settings()
    assert s1 is s2


def test_allowed_ingress_hosts_configuration() -> None:
    """Verify default and overridden allowed_ingress_hosts."""
    default_settings = Settings()
    assert "127.0.0.1" in default_settings.allowed_ingress_hosts
    assert "::1" in default_settings.allowed_ingress_hosts
    assert "localhost" in default_settings.allowed_ingress_hosts

    with patch.dict(os.environ, {"VELTRIX_ALLOWED_INGRESS_HOSTS": "10.0.0.0/8,172.16.0.0/12"}):
        custom_settings = Settings()
        assert "172.16.0.0/12" in custom_settings.allowed_ingress_hosts
        assert "10.0.0.0/8" in custom_settings.allowed_ingress_hosts

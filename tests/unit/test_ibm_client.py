"""Unit Tests for Read-Only IBM Cloud API Client.

Validates:
- Strict read-only boundary allowlist (POST/PUT/DELETE rejected).
- Path allowlist enforcement (unapproved endpoints rejected).
- Credential and IAM token redaction across logs and error messages.
- Retry with exponential backoff on HTTP 429 and 503.
- Offline mock transport execution for FOCUS CSV, monthly summary, and resource usage.
- Multi-page pagination termination.
"""

import httpx
import pytest

from veltrix_daemon.ingestion.ibm_client import (
    IBMCloudClient,
    ReadOnlyBoundaryViolationError,
    redact_sensitive_text,
)


@pytest.mark.asyncio
async def test_read_only_boundary_rejection_on_write_methods() -> None:
    """Verify that any non-GET HTTP operation is immediately rejected."""
    client = IBMCloudClient(api_key="mock_secret_key_123456789012345678901234")

    # Attempting to call boundary check with POST or DELETE
    with pytest.raises(
        ReadOnlyBoundaryViolationError,
        match="Security Covenant Violation: Method 'POST' is prohibited",
    ):
        client._validate_boundary("POST", "/v4/accounts/test-acc/focus/2026-11")

    with pytest.raises(ReadOnlyBoundaryViolationError, match="Method 'DELETE' is prohibited"):
        client._validate_boundary("DELETE", "/v4/accounts/test-acc/focus/2026-11")


@pytest.mark.asyncio
async def test_unapproved_path_rejection() -> None:
    """Verify that non-allowlisted endpoint paths are rejected."""
    client = IBMCloudClient(api_key="mock_secret_key_123456789012345678901234")

    unapproved_paths = [
        "/v1/billing-reports-snapshot-config",
        "/v1/vpc/instances/reboot",
        "/v4/accounts/test-acc/delete",
        "/v2/resource_controller/instances",
    ]
    for path in unapproved_paths:
        with pytest.raises(
            ReadOnlyBoundaryViolationError, match="not in the approved read-only allowlist"
        ):
            client._validate_boundary("GET", path)


def test_credential_redaction() -> None:
    """Verify API keys and Bearer tokens are redacted from error output."""
    raw_secret_token = "Bearer eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.secretpayload.signature"
    raw_apikey = "a1b2c3d4e5f6g7h8i9j0k1l2m3n4o5p6q7r8s9t0u1v2"
    error_str = f"Failed to authenticate with {raw_secret_token} and key {raw_apikey}"

    redacted = redact_sensitive_text(error_str)
    assert "Bearer [REDACTED]" in redacted
    assert "secretpayload" not in redacted
    assert raw_apikey not in redacted
    assert "[REDACTED_APIKEY]" in redacted


@pytest.mark.asyncio
async def test_ibm_client_mock_focus_export() -> None:
    """Verify client retrieves FOCUS billing CSV via mock transport."""
    mock_csv = (
        "ChargePeriodStart,ChargePeriodEnd,BilledCost,EffectiveCost,BillingCurrency,ServiceName\n"
        "2026-11-01,2026-11-30,500.0,500.0,USD,Virtual Server\n"
    )

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        assert request.url.path == "/v4/accounts/acc123/focus/2026-11"
        assert request.headers.get("x-focus-version") == "1.2"
        return httpx.Response(200, text=mock_csv)

    transport = httpx.MockTransport(handler)
    client = IBMCloudClient(
        api_key="test-key",
        transport=transport,
    )

    data = await client.get_monthly_focus_export("acc123", "2026-11")
    assert "Virtual Server" in data
    assert "500.0" in data


@pytest.mark.asyncio
async def test_ibm_client_mock_monthly_summary() -> None:
    """Verify client retrieves monthly summary JSON via mock transport."""
    summary_data = {
        "account_id": "acc123",
        "billing_month": "2026-11",
        "currency": "USD",
        "resources": {"billable_cost": 12500.0, "non_billable_cost": 0.0},
    }

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        assert request.url.path == "/v4/accounts/acc123/summary/2026-11"
        return httpx.Response(200, json=summary_data)

    transport = httpx.MockTransport(handler)
    client = IBMCloudClient(api_key="test-key", transport=transport)

    res = await client.get_monthly_summary("acc123", "2026-11")
    assert res["account_id"] == "acc123"
    assert res["resources"]["billable_cost"] == 12500.0


@pytest.mark.asyncio
async def test_ibm_client_pagination() -> None:
    """Verify automatic pagination over resource usage records."""
    page_1 = {
        "limit": 2,
        "count": 2,
        "next": {"href": "/v4/accounts/acc123/resource_instances/usage/2026-11?_start=token2"},
        "resources": [{"resource_id": "res_1"}, {"resource_id": "res_2"}],
    }
    page_2 = {
        "limit": 2,
        "count": 1,
        "next": None,
        "resources": [{"resource_id": "res_3"}],
    }

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        if "_start=token2" in str(request.url):
            return httpx.Response(200, json=page_2)
        return httpx.Response(200, json=page_1)

    transport = httpx.MockTransport(handler)
    client = IBMCloudClient(api_key="test-key", transport=transport)

    resources = await client.get_resource_instance_usage("acc123", "2026-11")
    assert len(resources) == 3
    assert resources[0]["resource_id"] == "res_1"
    assert resources[2]["resource_id"] == "res_3"


@pytest.mark.asyncio
async def test_ibm_client_retry_on_429() -> None:
    """Verify exponential backoff retry on HTTP 429 status."""
    attempts = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        if attempts < 2:
            return httpx.Response(429, headers={"Retry-After": "0.01"})
        return httpx.Response(200, json={"status": "recovered"})

    transport = httpx.MockTransport(handler)
    client = IBMCloudClient(
        api_key="test-key",
        transport=transport,
        backoff_factor=0.01,
        max_retries=2,
    )

    res = await client.get_monthly_summary("acc123", "2026-11")
    assert res == {"status": "recovered"}
    assert attempts == 2

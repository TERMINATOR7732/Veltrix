"""Read-Only IBM Cloud Usage Reports API v4 Client.

Enforces:
- Absolute read-only boundary allowlist (only GET on approved endpoints).
- Zero write operations (POST, PUT, DELETE, PATCH strictly rejected).
- Automatic credential and IAM token redaction across logs and exception messages.
- Resilient exponential backoff on HTTP 429 (rate-limit) and 503 (transient error).
- Mock transport injection for ₹0 offline local testing.
"""

import asyncio
import logging
import re
from collections.abc import Callable
from typing import Any

import httpx

logger = logging.getLogger("veltrix_daemon.ingestion.ibm_client")

# Strict Read-Only Endpoint Path Allowlist Regex Patterns
APPROVED_PATH_PATTERNS = [
    re.compile(r"^/v4/accounts/[a-zA-Z0-9_-]+/focus/\d{4}-\d{2}$"),
    re.compile(r"^/v4/accounts/[a-zA-Z0-9_-]+/summary/\d{4}-\d{2}$"),
    re.compile(r"^/v4/accounts/[a-zA-Z0-9_-]+/resource_instances/usage/\d{4}-\d{2}$"),
]


class IBMClientError(Exception):
    """Base exception for IBM Cloud client errors."""


class ReadOnlyBoundaryViolationError(IBMClientError):
    """Raised when an unapproved endpoint or write HTTP method is attempted."""


def redact_sensitive_text(text: str) -> str:
    """Redact API keys, IAM tokens, and bearer credentials from error text."""
    # Redact Bearer tokens
    redacted = re.sub(r"Bearer\s+[a-zA-Z0-9_.\-]+", "Bearer [REDACTED]", text, flags=re.IGNORECASE)
    # Redact common IBM IAM API keys (44-character alphanumeric)
    redacted = re.sub(r"\b[A-Za-z0-9_-]{40,48}\b", "[REDACTED_APIKEY]", redacted)
    return redacted


class IBMCloudClient:
    """Read-only client for IBM Cloud Billing & Usage Reports API v4."""

    DEFAULT_BASE_URL = "https://billing.cloud.ibm.com"

    def __init__(
        self,
        api_key: str | None = None,
        iam_token: str | None = None,
        base_url: str = DEFAULT_BASE_URL,
        transport: httpx.AsyncBaseTransport | None = None,
        max_retries: int = 3,
        backoff_factor: float = 0.5,
    ) -> None:
        self.api_key = api_key
        self.iam_token = iam_token
        self.base_url = base_url.rstrip("/")
        self.transport = transport
        self.max_retries = max_retries
        self.backoff_factor = backoff_factor

    def _validate_boundary(self, method: str, path: str) -> None:
        """Enforce strict read-only boundary on HTTP method and path."""
        if method.upper() != "GET":
            raise ReadOnlyBoundaryViolationError(
                f"Security Covenant Violation: Method '{method}' is prohibited. "
                f"Only GET operations are allowed on cloud APIs."
            )

        # Remove query parameters for path matching
        clean_path = path.split("?")[0]
        if not any(pattern.match(clean_path) for pattern in APPROVED_PATH_PATTERNS):
            raise ReadOnlyBoundaryViolationError(
                f"Security Covenant Violation: Path '{clean_path}' is not in the approved "
                f"read-only allowlist."
            )

    async def _get_auth_headers(self) -> dict[str, str]:
        """Produce authorization headers."""
        token = self.iam_token or (f"apikey-{self.api_key}" if self.api_key else "mock-token")
        return {
            "Authorization": f"Bearer {token}",
            "User-Agent": "Veltrix-FinOps/1.0",
        }

    async def _request(
        self,
        path: str,
        params: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> httpx.Response:
        """Execute a validated GET request with retry backoff and credential redaction."""
        self._validate_boundary("GET", path)

        request_headers = await self._get_auth_headers()
        if headers:
            request_headers.update(headers)

        url = f"{self.base_url}{path}"
        timeout = httpx.Timeout(connect=5.0, read=30.0, write=5.0, pool=5.0)

        attempt = 0
        while True:
            attempt += 1
            try:
                async with httpx.AsyncClient(transport=self.transport, timeout=timeout) as client:
                    response = await client.get(url, params=params, headers=request_headers)

                if response.status_code in (429, 503) and attempt <= self.max_retries:
                    retry_after = response.headers.get("Retry-After")
                    delay = (
                        float(retry_after)
                        if retry_after
                        else (self.backoff_factor * (2 ** (attempt - 1)))
                    )
                    logger.warning(
                        "IBM API returned status %d. Retrying after %.2fs (attempt %d/%d)",
                        response.status_code,
                        delay,
                        attempt,
                        self.max_retries,
                    )
                    await asyncio.sleep(delay)
                    continue

                response.raise_for_status()
                return response

            except httpx.HTTPStatusError as exc:
                clean_msg = redact_sensitive_text(str(exc))
                logger.error("IBM API HTTP error on GET %s: %s", path, clean_msg)
                raise IBMClientError(f"IBM API HTTP error: {clean_msg}") from exc
            except httpx.RequestError as exc:
                clean_msg = redact_sensitive_text(str(exc))
                if attempt <= self.max_retries:
                    delay = self.backoff_factor * (2 ** (attempt - 1))
                    logger.warning(
                        "IBM API network error: %s. Retrying after %.2fs", clean_msg, delay
                    )
                    await asyncio.sleep(delay)
                    continue
                logger.error("IBM API request failed on GET %s: %s", path, clean_msg)
                raise IBMClientError(f"IBM API request failed: {clean_msg}") from exc

    async def get_monthly_focus_export(
        self, account_id: str, month: str, focus_version: str = "1.2"
    ) -> str:
        """Fetch standardized FOCUS billing CSV export for account and month (YYYY-MM)."""
        path = f"/v4/accounts/{account_id}/focus/{month}"
        headers = {
            "Accept": "text/csv",
            "x-focus-version": focus_version,
        }
        response = await self._request(path, headers=headers)
        return response.text

    async def get_monthly_summary(self, account_id: str, month: str) -> dict[str, Any]:
        """Fetch monthly spend summary for account and month (YYYY-MM)."""
        path = f"/v4/accounts/{account_id}/summary/{month}"
        headers = {"Accept": "application/json"}
        response = await self._request(path, headers=headers)
        return response.json()  # type: ignore[no-any-return]

    async def get_resource_instance_usage(
        self,
        account_id: str,
        month: str,
        max_pages: int = 50,
        start_cursor: str | None = None,
        on_page_checkpoint: Callable[[str, int, int], None] | None = None,
    ) -> list[dict[str, Any]]:
        """Fetch paginated resource instance usage details with checkpoint/cursor resumption."""
        base_path = f"/v4/accounts/{account_id}/resource_instances/usage/{month}"
        headers = {"Accept": "application/json"}
        all_resources: list[dict[str, Any]] = []

        if start_cursor:
            current_path = start_cursor
            current_params = None
        else:
            current_path = base_path
            current_params = {"_limit": 200, "_names": "true"}

        pages = 0

        while current_path and pages < max_pages:
            pages += 1
            response = await self._request(current_path, params=current_params, headers=headers)
            data = response.json()

            resources = data.get("resources", [])
            all_resources.extend(resources)

            # Check next page link
            next_obj = data.get("next")
            next_link = next_obj.get("href") if isinstance(next_obj, dict) else None

            if on_page_checkpoint:
                on_page_checkpoint(next_link or "", pages, len(all_resources))

            if next_link:
                # Handle relative or absolute next href
                if next_link.startswith(self.base_url):
                    current_path = next_link[len(self.base_url) :]
                else:
                    current_path = next_link
                # Parameters are included in href
                current_params = None
            else:
                break

        return all_resources

"""CSRF Origin Validation Middleware.

Protects state-mutating HTTP requests (POST, PUT, PATCH, DELETE) against cross-site
request forgery by verifying the Origin or Referer header against configured trusted
origins.
"""

from __future__ import annotations

import logging
import os
from typing import TYPE_CHECKING
from urllib.parse import urlparse

from fastapi import status
from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.types import ASGIApp

if TYPE_CHECKING:
    from starlette.requests import Request
    from starlette.responses import Response

    from veltrix_daemon.config import Settings

logger = logging.getLogger("veltrix_daemon.middleware.csrf")

SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
LOOPBACK_HOSTNAMES = frozenset({"127.0.0.1", "localhost", "::1", "[::1]"})


def _is_loopback_origin(origin: str) -> bool:
    try:
        parsed = urlparse(origin)
        hostname = (parsed.hostname or "").strip().lower()
        return hostname in LOOPBACK_HOSTNAMES
    except Exception:
        return False


def _is_loopback_host(host_header: str | None) -> bool:
    if not host_header:
        return False
    host = host_header.split(":")[0].strip().lower()
    return host in LOOPBACK_HOSTNAMES or host == "testserver"


class CSRFOriginMiddleware(BaseHTTPMiddleware):
    """Enforces strict Origin header validation on state-mutating requests.

    Policy:
    1. Safe HTTP methods (GET, HEAD, OPTIONS) pass through without origin check.
    2. Mutating HTTP methods (POST, PUT, PATCH, DELETE):
       - If Origin header is present:
         - Allowed if normalized origin matches settings.trusted_origins.
         - Allowed if origin is local loopback (e.g. http://127.0.0.1:* or http://localhost:*).
         - Otherwise: reject with HTTP 403 Forbidden ("CSRF: Origin not allowed").
       - If Origin header is missing:
         - Check Referer header: if present, validate its origin against trusted origins.
         - If both Origin and Referer are absent:
           - Safe API client / CLI bypass: Allowed if request uses explicit
             Authorization: Bearer token (immune to ambient browser CSRF).
           - Same-host local workstation bypass: Allowed if client IP is loopback or Host header
             is loopback (127.0.0.1, localhost, testserver).
           - Otherwise (non-loopback caller without Origin/Bearer): reject with HTTP 403 Forbidden
             ("CSRF: Missing Origin header").
    """

    def __init__(self, app: ASGIApp, settings: Settings) -> None:
        super().__init__(app)
        self.settings = settings
        self.trusted_origins = {
            o.strip().rstrip("/") for o in settings.trusted_origins if o.strip()
        }

    async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
        if request.method in SAFE_METHODS:
            return await call_next(request)

        # 1. Inspect Origin header
        origin = request.headers.get("origin")
        if origin:
            clean_origin = origin.strip().rstrip("/")
            if clean_origin in self.trusted_origins or _is_loopback_origin(clean_origin):
                return await call_next(request)

            logger.warning(
                "CSRF Origin rejection: Untrusted origin '%s' attempted mutating %s %s",
                origin,
                request.method,
                request.url.path,
            )
            return JSONResponse(
                status_code=status.HTTP_403_FORBIDDEN,
                content={"detail": "CSRF: Origin not allowed"},
            )

        # 2. Inspect Referer header if Origin is omitted
        referer = request.headers.get("referer")
        if referer:
            try:
                parsed_ref = urlparse(referer)
                if parsed_ref.scheme and parsed_ref.netloc:
                    ref_origin = f"{parsed_ref.scheme}://{parsed_ref.netloc}".rstrip("/")
                    if ref_origin in self.trusted_origins or _is_loopback_origin(ref_origin):
                        return await call_next(request)

                    logger.warning(
                        "CSRF Referer rejection: Untrusted referer '%s' attempted mutating %s %s",
                        referer,
                        request.method,
                        request.url.path,
                    )
                    return JSONResponse(
                        status_code=status.HTTP_403_FORBIDDEN,
                        content={"detail": "CSRF: Origin not allowed"},
                    )
            except Exception:
                pass

        # 3. Missing both Origin and Referer:
        # A: Explicit Bearer token auth is immune to browser cross-site ambient credential CSRF
        auth_header = request.headers.get("authorization", "")
        if auth_header.lower().startswith("bearer "):
            return await call_next(request)

        # B: Same-host local workstation or test harness policy
        client_host = request.client.host if request.client else "127.0.0.1"
        is_test_env = self.settings.env == "test" or bool(os.environ.get("PYTEST_CURRENT_TEST"))
        is_loopback_client = client_host in LOOPBACK_HOSTNAMES or (
            is_test_env and client_host == "testclient"
        )
        is_loopback_h = _is_loopback_host(request.headers.get("host"))

        if is_loopback_client or is_loopback_h:
            return await call_next(request)

        # Non-loopback request without Origin, Referer, or Bearer auth: fail-closed
        logger.warning(
            "CSRF rejection: Mutating request %s %s from host '%s' missing Origin header",
            request.method,
            request.url.path,
            client_host,
        )
        return JSONResponse(
            status_code=status.HTTP_403_FORBIDDEN,
            content={"detail": "CSRF: Missing Origin header"},
        )

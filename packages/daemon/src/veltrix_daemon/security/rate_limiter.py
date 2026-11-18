"""In-Memory Sliding Window Rate Limiter for Authentication Protection.

Mitigates credential stuffing, password spraying, and CPU exhaustion
denial-of-service attacks by enforcing rate limits before Argon2id execution.
"""

import threading
import time
from collections import defaultdict


class RateLimitExceededError(Exception):
    """Raised when request rate exceeds allowable velocity thresholds."""

    def __init__(
        self,
        message: str = "Too many login attempts. Please try again later.",
        retry_after: int = 60,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.retry_after = retry_after


class AuthRateLimiter:
    """Sliding-window rate limiter for sensitive authentication endpoints."""

    def __init__(
        self,
        max_attempts: int = 10,
        window_seconds: int = 60,
    ) -> None:
        self.max_attempts = max_attempts
        self.window_seconds = window_seconds
        self._lock = threading.Lock()
        self._ip_history: dict[str, list[float]] = defaultdict(list)
        self._email_history: dict[str, list[float]] = defaultdict(list)

    def check_and_record(self, ip_address: str, email: str) -> None:
        """Verify rate limits for the given client IP and email, recording this attempt.

        Raises RateLimitExceededError if limit is reached within the active sliding window.
        """
        now = time.monotonic()
        cutoff = now - self.window_seconds
        normalized_email = email.strip().lower()

        with self._lock:
            # Purge expired entries for this IP
            ip_attempts = [t for t in self._ip_history[ip_address] if t > cutoff]
            self._ip_history[ip_address] = ip_attempts

            # Purge expired entries for this email
            email_attempts = [t for t in self._email_history[normalized_email] if t > cutoff]
            self._email_history[normalized_email] = email_attempts

            # Check threshold
            if len(ip_attempts) >= self.max_attempts or len(email_attempts) >= self.max_attempts:
                # Compute remaining retry after
                earliest = min(
                    ip_attempts[0] if ip_attempts else now,
                    email_attempts[0] if email_attempts else now,
                )
                retry_after = max(1, int(self.window_seconds - (now - earliest)))
                raise RateLimitExceededError(
                    message="Too many login attempts. Please try again later.",
                    retry_after=retry_after,
                )

            # Record current attempt
            self._ip_history[ip_address].append(now)
            self._email_history[normalized_email].append(now)

    def reset(self) -> None:
        """Reset all rate limiter tracking history (primarily for tests)."""
        with self._lock:
            self._ip_history.clear()
            self._email_history.clear()


# Default singleton rate limiter for auth routes
default_auth_rate_limiter = AuthRateLimiter()

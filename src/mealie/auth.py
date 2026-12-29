"""Authentication providers for the Mealie API.

The client no longer owns a static bearer token; instead an ``AuthProvider``
applies the ``Authorization`` header per request and decides whether a 401 is
worth retrying (e.g. after a token refresh). Secrets must never be logged and
must not appear in ``repr`` output.
"""

from typing import Protocol

import httpx


class AuthError(ValueError):
    """Authentication failure with a static, secret-free message.

    Subclasses ValueError so the shared tool error boundary translates it into
    the established structured ToolError form.
    """


class AuthRequiredError(AuthError):
    """Raised when a request needs a session token that does not exist yet."""


class AuthProvider(Protocol):
    """Applies credentials to outgoing requests and handles 401 responses."""

    def apply_headers(self, headers: httpx.Headers) -> None:
        """Set the ``Authorization`` header or raise ``AuthRequiredError``."""
        ...

    def handle_unauthorized(self) -> bool:
        """Attempt to recover from a 401; return True if a retry may succeed."""
        ...


class StaticKeyAuth:
    """Long-lived Mealie API token, sent unchanged on every request."""

    def __init__(self, api_key: str):
        if not api_key:
            raise ValueError("API key cannot be empty")
        self._api_key = api_key

    def __repr__(self) -> str:  # never leak the key
        return "StaticKeyAuth(<redacted>)"

    def apply_headers(self, headers: httpx.Headers) -> None:
        headers["Authorization"] = f"Bearer {self._api_key}"

    def handle_unauthorized(self) -> bool:
        return False

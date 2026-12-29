import json
import logging
import re
from typing import Any, Dict

import httpx

from .auth import AuthProvider, AuthRequiredError

logger = logging.getLogger("mealie-mcp")


def path_segment(value: str | int) -> str:
    """Validate one identifier before interpolation; never repair a route."""
    if type(value) not in (str, int) or not re.fullmatch(r"[\w-]+", str(value)):
        raise ValueError("Invalid API path segment")
    return str(value)


class MealieApiError(Exception):
    """Custom exception for Mealie API errors with status code and response details."""

    def __init__(self, status_code: int, message: str, response_text: str | None = None):
        self.status_code = status_code
        self.message = message
        self.response_text = response_text
        super().__init__(f"{message} (Status Code: {status_code})")


class MealieClient:

    def __init__(self, base_url: str, auth: AuthProvider):
        if not base_url:
            raise ValueError("Base URL cannot be empty")
        if auth is None:
            raise ValueError("Auth provider cannot be empty")
        self._auth = auth

        # Third-party debug/info logs include request URLs and connection details.
        logging.getLogger("httpx").setLevel(logging.WARNING)
        logging.getLogger("httpcore").setLevel(logging.WARNING)
        logger.debug({"operation": "Initializing Mealie client"})
        # Credentials are applied per request, never stored on the client, so a
        # provider can rotate tokens between requests.
        self._client = httpx.Client(base_url=base_url, timeout=30.0)
        try:
            headers = self._auth_headers()
        except AuthRequiredError:
            # OIDC login still pending (streamable-http mode): defer the health
            # check until the login completes. Static keys never take this path,
            # so startup still fails on unsuccessful health checks there.
            logger.info({"operation": "Deferring Mealie health check until login"})
            return
        try:
            response = self._client.get("/api/app/about", headers=headers)
            response.raise_for_status()
            identity = self._client.get("/api/users/self", headers=headers)
            identity.raise_for_status()
            user = identity.json()
            if not isinstance(user, dict) or type(user.get("admin")) is not bool:
                raise ValueError("Mealie returned an invalid user identity")
        except BaseException as error:
            self._client.close()
            self._log_failure("Checking Mealie health", error)
            if isinstance(error, httpx.HTTPStatusError):
                raise httpx.HTTPStatusError(
                    "Mealie API health check failed",
                    request=error.request,
                    response=error.response,
                ) from None
            if isinstance(error, httpx.TimeoutException):
                raise TimeoutError("Mealie API health check timed out") from None
            if isinstance(error, httpx.RequestError):
                raise ConnectionError("Could not connect to the Mealie API") from None
            raise
        logger.info({"operation": "Connected to Mealie API"})

    def _auth_headers(self) -> httpx.Headers:
        headers = httpx.Headers()
        self._auth.apply_headers(headers)
        return headers

    @staticmethod
    def _log_failure(operation: str, error: BaseException) -> None:
        metadata = {"operation": operation, "error_type": type(error).__name__}
        if isinstance(error, httpx.HTTPStatusError):
            metadata["status_code"] = error.response.status_code
        logger.error(metadata)

    def _handle_request(self, method: str, url: str, **kwargs) -> Dict[str, Any] | str:
        """Common request handler with error handling for all API calls.

        Supports:
        - JSON requests via json= parameter
        - Multipart uploads via files= parameter
        - Form data via data= parameter
        """
        if not re.fullmatch(r"(/[\w-]+)+", url):
            raise ValueError("Invalid API path")
        try:
            logger.debug({"operation": "Making Mealie API request"})
            # Leave multipart boundaries to httpx and do not mutate caller headers.
            headers = httpx.Headers(kwargs.get("headers"))
            self._auth.apply_headers(headers)
            if "json" in kwargs and "files" not in kwargs:
                headers["Content-Type"] = "application/json"
            kwargs["headers"] = headers

            response = self._client.request(method, url, **kwargs)
            if response.status_code == 401 and self._auth.handle_unauthorized():
                # Credentials were renewed; rebuild headers so the single retry
                # carries the new token.
                headers = httpx.Headers(kwargs["headers"])
                self._auth.apply_headers(headers)
                kwargs["headers"] = headers
                response = self._client.request(method, url, **kwargs)
            response.raise_for_status()  # Raise an exception for 4XX/5XX responses

            logger.debug(
                {"operation": "Mealie API request succeeded", "status_code": response.status_code}
            )

            # Handle empty responses (common for DELETE operations)
            if response.status_code == 204 or not response.content:
                return {"success": True, "message": "Operation completed successfully"}

            try:
                response_data = response.json()
                # Normalize JSON null to success dict (common for DELETE operations)
                if response_data is None:
                    return {"success": True, "message": "Operation completed successfully"}

                return response_data
            except json.JSONDecodeError:
                if not response.text.strip():
                    return {"success": True, "message": "Operation completed successfully"}
                return response.text

        except httpx.HTTPStatusError as error:
            self._log_failure("Requesting Mealie API", error)
            raise MealieApiError(
                error.response.status_code,
                "Mealie API request failed",
                error.response.text,
            ) from None
        except httpx.TimeoutException as error:
            self._log_failure("Requesting Mealie API", error)
            raise TimeoutError("Mealie API request timed out") from None
        except httpx.RequestError as error:
            self._log_failure("Requesting Mealie API", error)
            raise ConnectionError("Could not communicate with the Mealie API") from None
        except Exception as error:
            self._log_failure("Requesting Mealie API", error)
            raise

    def close(self) -> None:
        """Release the underlying HTTP connection pool."""
        self._client.close()

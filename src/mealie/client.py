import json
import logging
import re
from typing import Any, Dict

import httpx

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


def _normalize_health_error(error: BaseException) -> BaseException:
    if isinstance(error, httpx.HTTPStatusError):
        return httpx.HTTPStatusError(
            "Mealie API health check failed",
            request=error.request,
            response=error.response,
        )
    if isinstance(error, httpx.TimeoutException):
        return TimeoutError("Mealie API health check timed out")
    if isinstance(error, httpx.RequestError):
        return ConnectionError("Could not connect to the Mealie API")
    return error


def check_mealie_health(base_url: str) -> None:
    """Verify Mealie is reachable without using an API key.

    Used for startup health checks when each HTTP request supplies its own
    Mealie API key. ``/api/app/about`` is public; individual credentials are
    validated the first time a per-request client is created.
    """
    if not base_url:
        raise ValueError("Base URL cannot be empty")

    # Third-party debug/info logs include request URLs and connection details.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    logger.debug({"operation": "Checking Mealie server health"})
    http_client = httpx.Client(base_url=base_url, timeout=30.0)
    try:
        response = http_client.get("/api/app/about")
        response.raise_for_status()
    except BaseException as error:
        MealieClient._log_failure("Checking Mealie health", error)
        normalized = _normalize_health_error(error)
        if normalized is error:
            raise
        raise normalized from None
    finally:
        http_client.close()
    logger.info({"operation": "Connected to Mealie API"})


class MealieClient:

    def __init__(self, base_url: str, api_key: str):
        if not base_url:
            raise ValueError("Base URL cannot be empty")
        if not api_key:
            raise ValueError("API key cannot be empty")

        # Third-party debug/info logs include request URLs and connection details.
        logging.getLogger("httpx").setLevel(logging.WARNING)
        logging.getLogger("httpcore").setLevel(logging.WARNING)
        logger.debug({"operation": "Initializing Mealie client"})
        self._client = httpx.Client(
            base_url=base_url,
            headers={"Authorization": f"Bearer {api_key}"},
            timeout=30.0,
        )
        try:
            response = self._client.get("/api/app/about")
            response.raise_for_status()
            identity = self._client.get("/api/users/self")
            identity.raise_for_status()
            user = identity.json()
            if not isinstance(user, dict) or type(user.get("admin")) is not bool:
                raise ValueError("Mealie returned an invalid user identity")
        except BaseException as error:
            self._client.close()
            self._log_failure("Checking Mealie health", error)
            normalized = _normalize_health_error(error)
            if normalized is error:
                raise
            raise normalized from None
        logger.info({"operation": "Connected to Mealie API"})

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
            if "json" in kwargs and "files" not in kwargs:
                headers = httpx.Headers(kwargs.get("headers"))
                headers["Content-Type"] = "application/json"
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

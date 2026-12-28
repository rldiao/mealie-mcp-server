"""OIDC session authentication against Mealie's native client endpoints.

Flow (authorization code + PKCE, RFC 7636 / RFC 8252):

1. ``GET /api/auth/oauth/native/config`` tells the native client which
   ``authorization_endpoint``, ``client_id`` and ``scope`` to use (Mealie
   v3.29.0+). Env overrides exist for providers that need different values.
2. The user logs in at the identity provider in a browser; the provider
   redirects to this process's callback listener with ``code`` and ``state``.
3. ``POST /api/auth/oauth/native/token`` exchanges the code (plus PKCE
   verifier, redirect URI and nonce) for a Mealie-issued access token. The
   provider's own tokens are never used against the Mealie API.
4. Expiry is handled with ``POST /api/auth/refresh`` (``GET`` fallback for
   older Mealie versions).

Tokens, verifiers, state and nonce values are kept in memory only and are
never logged.
"""

import base64
import hashlib
import logging
import secrets
import threading
import time
import webbrowser
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable, Dict, Optional
from urllib.parse import parse_qs, urlencode, urlparse

import httpx

from .auth import AuthError, AuthRequiredError

logger = logging.getLogger("mealie-mcp")

CALLBACK_PATH = "/auth/callback"


def generate_code_verifier() -> str:
    """Return an RFC 7636 code verifier (43-128 unreserved characters)."""
    return secrets.token_urlsafe(64)


def code_challenge_s256(verifier: str) -> str:
    """Return the S256 code challenge for a verifier (RFC 7636 section 4.2)."""
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


@dataclass(frozen=True)
class OidcSettings:
    """Configuration for the native OIDC login flow."""

    redirect_uri: Optional[str] = None
    callback_host: str = "127.0.0.1"
    callback_port: int = 0  # 0 = ephemeral port
    login_timeout: int = 300
    # Optional overrides for the values Mealie's native/config endpoint returns.
    authorization_endpoint: Optional[str] = None
    client_id: Optional[str] = None
    scope: Optional[str] = None


class OidcSessionAuth:
    """Holds one Mealie session token obtained via an interactive OIDC login."""

    def __init__(
        self,
        base_url: str,
        settings: Optional[OidcSettings] = None,
        *,
        allow_interactive_relogin: bool = False,
        http_client: Optional[httpx.Client] = None,
    ):
        if not base_url:
            raise ValueError("Base URL cannot be empty")
        self._base_url = base_url.rstrip("/")
        self._settings = settings or OidcSettings()
        self._allow_interactive_relogin = allow_interactive_relogin
        self._http = http_client or httpx.Client(base_url=self._base_url, timeout=30.0)
        self._owns_http = http_client is None
        self._token: Optional[str] = None
        self._status = "not_started"
        self._detail = ""
        self._state: Optional[str] = None
        self._nonce: Optional[str] = None
        self._verifier: Optional[str] = None
        self._native_config: Optional[Dict[str, str]] = None
        self._completed = threading.Event()
        self._lock = threading.Lock()
        self._server: Optional[ThreadingHTTPServer] = None
        self._server_thread: Optional[threading.Thread] = None
        self._port = 0
        self._pending_since: Optional[float] = None
        self._post_login_handler: Optional[Callable[[bool], Optional[str]]] = None

    def __repr__(self) -> str:  # never leak tokens or verifier material
        return f"OidcSessionAuth(status={self._status!r})"

    def set_post_login_handler(
        self, handler: Optional[Callable[[bool], Optional[str]]]
    ) -> None:
        """Register a hook that runs after each login attempt.

        The hook receives ``True`` on success and ``False`` on failure and may
        return a URL; when it does, the callback answers with a 302 redirect to
        that URL instead of the default text page (used by MCP-OAuth to send
        the browser back to the OAuth client). Passing ``None`` restores the
        default behavior.
        """
        with self._lock:
            self._post_login_handler = handler

    # -- discovery ---------------------------------------------------------

    def _native_config_values(self) -> Dict[str, str]:
        if self._native_config is None:
            try:
                response = self._http.get("/api/auth/oauth/native/config")
                response.raise_for_status()
            except httpx.HTTPStatusError as error:
                if error.response.status_code == 404:
                    raise AuthError(
                        "Mealie instance does not support native OIDC login "
                        "(requires Mealie v3.29.0 or newer)"
                    ) from None
                raise
            data = response.json()
            if not isinstance(data, dict) or not all(
                isinstance(data.get(key), str) and data[key]
                for key in ("authorization_endpoint", "client_id")
            ):
                raise AuthError("Mealie returned an invalid native OIDC config")
            self._native_config = {
                "authorization_endpoint": data["authorization_endpoint"],
                "client_id": data["client_id"],
                "scope": data.get("scope") or "openid email profile",
            }
        config = self._native_config
        return {
            "authorization_endpoint": self._settings.authorization_endpoint
            or config["authorization_endpoint"],
            "client_id": self._settings.client_id or config["client_id"],
            "scope": self._settings.scope or config["scope"],
        }

    # -- callback listener ---------------------------------------------------

    def _ensure_listener(self) -> None:
        with self._lock:
            if self._server is not None:
                return
            port = self._settings.callback_port
            if port == 0 and self._settings.redirect_uri:
                parsed = urlparse(self._settings.redirect_uri)
                port = parsed.port or (443 if parsed.scheme == "https" else 80)
            self._server = ThreadingHTTPServer(
                (self._settings.callback_host, port), self._make_handler()
            )
            self._port = int(self._server.server_address[1])
            self._server_thread = threading.Thread(
                target=self._server.serve_forever, daemon=True
            )
            self._server_thread.start()

    def _redirect_uri(self) -> str:
        if self._settings.redirect_uri:
            return self._settings.redirect_uri
        self._ensure_listener()
        host = self._settings.callback_host
        if host in ("0.0.0.0", "::"):
            host = "127.0.0.1"
        return f"http://{host}:{self._port}{CALLBACK_PATH}"

    def _make_handler(self) -> type:
        owner = self

        class CallbackHandler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                parsed = urlparse(self.path)
                if parsed.path != CALLBACK_PATH:
                    self.send_error(404)
                    return
                owner._handle_callback(parse_qs(parsed.query), self)

            def log_message(self, *args: Any) -> None:
                # Never log request lines: they carry codes, state and nonce.
                pass

        return CallbackHandler

    @staticmethod
    def _respond(handler: BaseHTTPRequestHandler, status: int, message: str) -> None:
        body = message.encode("utf-8")
        handler.send_response(status)
        handler.send_header("Content-Type", "text/plain; charset=utf-8")
        handler.send_header("Content-Length", str(len(body)))
        handler.end_headers()
        handler.wfile.write(body)

    def _handle_callback(
        self, params: Dict[str, list], handler: BaseHTTPRequestHandler
    ) -> None:
        state = params.get("state", [None])[0]
        code = params.get("code", [None])[0]
        with self._lock:
            expected_state = self._state
            verifier = self._verifier
            nonce = self._nonce
        if not expected_state or state != expected_state or not code or not verifier:
            self._respond(handler, 400, "Invalid login callback.")
            return
        try:
            self._exchange_code(code, verifier, nonce)
        except Exception as error:
            with self._lock:
                self._status = "error"
                self._detail = "OIDC code exchange failed"
                self._completed.set()
            logger.error(
                {"operation": "OIDC code exchange", "error_type": type(error).__name__}
            )
            self._finish_login_response(handler, success=False)
            return
        self._finish_login_response(handler, success=True)

    def _finish_login_response(
        self, handler: BaseHTTPRequestHandler, *, success: bool
    ) -> None:
        redirect: Optional[str] = None
        with self._lock:
            hook = self._post_login_handler
        if hook is not None:
            try:
                redirect = hook(success)
            except Exception as error:
                logger.error(
                    {
                        "operation": "OIDC post-login redirect",
                        "error_type": type(error).__name__,
                    }
                )
        if redirect:
            self._respond_redirect(handler, redirect)
        elif success:
            self._respond(handler, 200, "Login successful. You can close this window.")
        else:
            self._respond(handler, 502, "Login failed. Return to your MCP client.")

    @staticmethod
    def _respond_redirect(handler: BaseHTTPRequestHandler, url: str) -> None:
        handler.send_response(302)
        handler.send_header("Location", url)
        handler.send_header("Cache-Control", "no-store")
        handler.send_header("Content-Length", "0")
        handler.end_headers()

    def _exchange_code(self, code: str, verifier: str, nonce: Optional[str]) -> None:
        payload: Dict[str, Any] = {
            "code": code,
            "code_verifier": verifier,
            "redirect_uri": self._redirect_uri(),
        }
        if nonce:
            payload["nonce"] = nonce
        try:
            response = self._http.post("/api/auth/oauth/native/token", json=payload)
            response.raise_for_status()
        except httpx.HTTPStatusError as error:
            if error.response.status_code == 404:
                raise AuthError(
                    "Mealie instance does not support native OIDC login "
                    "(requires Mealie v3.29.0 or newer)"
                ) from None
            raise
        data = response.json()
        token = data.get("access_token") if isinstance(data, dict) else None
        if not isinstance(token, str) or not token:
            raise AuthError("Mealie returned no access token")
        with self._lock:
            self._token = token
            self._status = "authenticated"
            self._detail = ""
            self._completed.set()

    # -- public flow ---------------------------------------------------------

    def _login_in_progress_locked(self) -> bool:
        """True while a login is pending and has not timed out. Lock held."""
        return (
            self._status == "pending"
            and self._pending_since is not None
            and time.time() - self._pending_since < self._settings.login_timeout
        )

    def login_in_progress(self) -> bool:
        """Whether a browser login is currently pending (and not timed out)."""
        with self._lock:
            return self._login_in_progress_locked()

    def authorization_url(self) -> str:
        """Start a login attempt and return the URL the user must open."""
        config = self._native_config_values()
        self._ensure_listener()
        with self._lock:
            if self._login_in_progress_locked():
                raise AuthError(
                    "OIDC login already in progress; wait for it to finish or time out"
                )
            self._state = secrets.token_urlsafe(24)
            self._nonce = secrets.token_urlsafe(24)
            self._verifier = generate_code_verifier()
            self._completed.clear()
            self._status = "pending"
            self._detail = ""
            self._pending_since = time.time()
            state, nonce, verifier = self._state, self._nonce, self._verifier
        params = {
            "response_type": "code",
            "client_id": config["client_id"],
            "redirect_uri": self._redirect_uri(),
            "scope": config["scope"],
            "state": state,
            "nonce": nonce,
            "code_challenge": code_challenge_s256(verifier),
            "code_challenge_method": "S256",
        }
        return f"{config['authorization_endpoint']}?{urlencode(params)}"

    def wait_until_complete(self) -> bool:
        """Block until the callback finishes; False on timeout."""
        return self._completed.wait(self._settings.login_timeout)

    def interactive_login(self) -> None:
        """Open the system browser and block until the login completes."""
        url = self.authorization_url()
        logger.info({"operation": "Waiting for OIDC login in browser"})
        webbrowser.open(url)
        if not self.wait_until_complete():
            with self._lock:
                # Allow a fresh attempt instead of blocking on a stale pending
                # login (e.g. the user closed the browser window).
                self._status = "error"
                self._detail = "OIDC login timed out"
            raise AuthError("OIDC login timed out")
        with self._lock:
            status = self._status
        if status != "authenticated":
            raise AuthError("OIDC login failed")

    def ensure_login(self) -> None:
        with self._lock:
            has_token = self._token is not None
        if not has_token:
            self.interactive_login()

    # -- AuthProvider interface ----------------------------------------------

    def apply_headers(self, headers: httpx.Headers) -> None:
        with self._lock:
            token = self._token
        if not token:
            raise AuthRequiredError(
                "No Mealie session token; complete the OIDC login first "
                "(mealie_login tool, or automatic browser login in stdio mode)"
            )
        headers["Authorization"] = f"Bearer {token}"

    def handle_unauthorized(self) -> bool:
        with self._lock:
            token = self._token
        if not token:
            return False
        if self._refresh(token):
            return True
        with self._lock:
            self._token = None
            self._status = "expired"
            self._detail = "Session token expired; log in again"
        if self._allow_interactive_relogin:
            try:
                self.interactive_login()
            except AuthError:
                return False
            with self._lock:
                return self._token is not None
        return False

    def _refresh(self, token: str) -> bool:
        headers = {"Authorization": f"Bearer {token}"}
        response = self._http.post("/api/auth/refresh", headers=headers)
        if response.status_code == 405:
            # Older Mealie versions expose refresh as GET.
            response = self._http.get("/api/auth/refresh", headers=headers)
        if response.status_code != 200:
            return False
        data = response.json()
        new_token = data.get("access_token") if isinstance(data, dict) else None
        if not isinstance(new_token, str) or not new_token:
            return False
        with self._lock:
            self._token = new_token
            self._status = "authenticated"
            self._detail = ""
        return True

    def status(self) -> Dict[str, Any]:
        """Return a secret-free summary of the current login state."""
        with self._lock:
            return {
                "status": self._status,
                "detail": self._detail,
                "has_token": self._token is not None,
            }

    def close(self) -> None:
        with self._lock:
            server, self._server = self._server, None
            thread, self._server_thread = self._server_thread, None
        if server is not None:
            server.shutdown()
            server.server_close()
        if thread is not None:
            thread.join(timeout=5)
        if self._owns_http:
            self._http.close()

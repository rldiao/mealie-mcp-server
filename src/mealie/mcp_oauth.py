"""MCP-OAuth authorization server provider (phase 2).

Implements the ``OAuthAuthorizationServerProvider`` protocol so FastMCP can
mount the standard OAuth routes (/authorize, /token, /register, /revoke and
both discovery documents) and protect the MCP endpoints with bearer auth.
VS Code then runs the browser flow itself, like with BTP-hosted MCP servers.

The provider delegates the actual user login to the phase-1
:class:`~mealie.oidc.OidcSessionAuth` (Authelia via Mealie's native token
exchange). Two separate PKCE domains are kept:

- VS Code <-> this provider: the SDK verifies the client's ``code_verifier``
  against the ``code_challenge`` stored on our authorization code.
- This server <-> Authelia: ``OidcSessionAuth`` owns its own verifier/state.

All MCP tokens refer to the single process-wide Mealie session (single-user,
like phase 1). Clients, codes and tokens are held in memory only; a restart
invalidates them and VS Code simply starts the flow again. Secrets are never
logged.
"""

import json
import logging
import os
import secrets
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from mcp.server.auth.provider import (
    AccessToken,
    AuthorizationCode,
    AuthorizationParams,
    AuthorizeError,
    RefreshToken,
    TokenError,
    construct_redirect_uri,
)
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken

from .auth import AuthError
from .oidc import OidcSessionAuth

logger = logging.getLogger("mealie-mcp")


class StoredAccessToken(AccessToken):
    """Access token with the grant reference used for revocation."""

    grant_id: str = ""


class StoredRefreshToken(RefreshToken):
    """Refresh token with the grant reference used for rotation/revocation."""

    grant_id: str = ""


@dataclass
class _PendingGrant:
    """Authorization request waiting for the upstream (Authelia) login."""

    code: str
    client_id: str
    state: Optional[str]
    redirect_uri: str
    code_challenge: str
    redirect_uri_provided_explicitly: bool
    resource: Optional[str]
    scopes: list


@dataclass
class _Grant:
    """An issued token pair belonging to one client authorization."""

    grant_id: str
    client_id: str
    scopes: list
    resource: Optional[str]
    access_token: str
    access_expires_at: int
    refresh_token: str
    refresh_expires_at: Optional[int]


class MealieOAuthProvider:
    """OAuth authorization server provider backed by the Mealie OIDC login."""

    def __init__(
        self,
        oidc_auth: OidcSessionAuth,
        *,
        access_token_ttl: int = 3600,
        authorization_code_ttl: int = 120,
        refresh_token_ttl: Optional[int] = 30 * 24 * 3600,
        client_store_path: Optional[str] = None,
    ):
        if access_token_ttl <= 0 or authorization_code_ttl <= 0:
            raise ValueError("Token TTLs must be positive")
        self._oidc = oidc_auth
        self._access_token_ttl = access_token_ttl
        self._authorization_code_ttl = authorization_code_ttl
        self._refresh_token_ttl = refresh_token_ttl
        self._client_store_path = client_store_path
        self._lock = threading.Lock()
        # Clients persist across restarts: MCP clients such as VS Code store
        # the client_id and reuse it, so an in-memory-only registry would
        # answer "Client ID not found" after every restart.
        self._clients: dict[str, OAuthClientInformationFull] = self._load_clients()
        self._codes: dict[str, AuthorizationCode] = {}
        self._pending: dict[str, _PendingGrant] = {}
        self._active_pending_code: Optional[str] = None
        self._grants: dict[str, _Grant] = {}
        self._access_index: dict[str, str] = {}
        self._refresh_index: dict[str, str] = {}
        # Let the OIDC callback redirect back to the OAuth client instead of
        # showing a static text page (phase 1 behavior remains the default).
        self._oidc.set_post_login_handler(self._post_login_redirect)

    # -- client registry -----------------------------------------------------

    async def get_client(self, client_id: str) -> Optional[OAuthClientInformationFull]:
        with self._lock:
            return self._clients.get(client_id)

    async def register_client(self, client_info: OAuthClientInformationFull) -> None:
        if not client_info.client_id:
            raise TokenError("invalid_request", "client_id is required")
        with self._lock:
            self._clients[client_info.client_id] = client_info
            self._save_clients_locked()

    def _load_clients(self) -> dict[str, OAuthClientInformationFull]:
        clients: dict[str, OAuthClientInformationFull] = {}
        if not self._client_store_path:
            return clients
        path = Path(self._client_store_path)
        if not path.exists():
            return clients
        try:
            entries = json.loads(path.read_text())
            for entry in entries:
                info = OAuthClientInformationFull.model_validate(entry)
                if info.client_id:
                    clients[info.client_id] = info
        except (OSError, ValueError) as error:
            logger.error(
                {
                    "operation": "Loading OAuth client store",
                    "error_type": type(error).__name__,
                }
            )
        return clients

    def _save_clients_locked(self) -> None:
        """Persist the client registry atomically. Lock held."""
        if not self._client_store_path:
            return
        path = Path(self._client_store_path)
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            data = [c.model_dump(mode="json") for c in self._clients.values()]
            tmp = path.with_name(path.name + ".tmp")
            tmp.write_text(json.dumps(data))
            tmp.replace(path)
            # The store can contain client secrets; keep it user-only.
            os.chmod(path, 0o600)
        except OSError as error:
            logger.error(
                {
                    "operation": "Saving OAuth client store",
                    "error_type": type(error).__name__,
                }
            )

    # -- authorization --------------------------------------------------------

    async def authorize(self, client, params: AuthorizationParams) -> str:
        """Start the upstream login and return the URL to redirect to."""
        if self._oidc.login_in_progress():
            raise AuthorizeError(
                "temporarily_unavailable",
                "Another login is already in progress; try again shortly",
            )
        with self._lock:
            # A previous grant whose login timed out or was aborted is stale:
            # the OIDC state has moved on, so its callback can never complete.
            stale = self._active_pending_code
            if stale is not None:
                self._pending.pop(stale, None)
                self._active_pending_code = None
        try:
            upstream_url = self._oidc.authorization_url()
        except AuthError as error:
            raise AuthorizeError("server_error", str(error)) from None
        code = secrets.token_urlsafe(32)
        with self._lock:
            self._pending[code] = _PendingGrant(
                code=code,
                client_id=client.client_id,
                state=params.state,
                redirect_uri=str(params.redirect_uri),
                code_challenge=params.code_challenge,
                redirect_uri_provided_explicitly=params.redirect_uri_provided_explicitly,
                resource=params.resource,
                scopes=list(params.scopes or []),
            )
            self._active_pending_code = code
        return upstream_url

    def _post_login_redirect(self, success: bool) -> Optional[str]:
        """Called by the OIDC callback; returns the OAuth client redirect URL."""
        with self._lock:
            code = self._active_pending_code
            pending = self._pending.pop(code, None) if code else None
            self._active_pending_code = None
        if pending is None:
            return None  # no OAuth flow pending: keep the phase-1 text response
        if not success:
            return construct_redirect_uri(
                pending.redirect_uri,
                error="access_denied",
                error_description="OIDC login failed",
                state=pending.state,
            )
        authorization_code = AuthorizationCode(
            code=pending.code,
            scopes=pending.scopes,
            expires_at=time.time() + self._authorization_code_ttl,
            client_id=pending.client_id,
            code_challenge=pending.code_challenge,
            redirect_uri=pending.redirect_uri,
            redirect_uri_provided_explicitly=pending.redirect_uri_provided_explicitly,
            resource=pending.resource,
        )
        with self._lock:
            self._codes[pending.code] = authorization_code
        return construct_redirect_uri(
            pending.redirect_uri, code=pending.code, state=pending.state
        )

    # -- authorization code exchange ------------------------------------------

    async def load_authorization_code(
        self, client, authorization_code: str
    ) -> Optional[AuthorizationCode]:
        with self._lock:
            return self._codes.get(authorization_code)

    async def exchange_authorization_code(self, client, authorization_code) -> OAuthToken:
        with self._lock:
            # Single-use: the SDK verified PKCE and expiry before this call.
            stored = self._codes.pop(authorization_code.code, None)
            if stored is None:
                raise TokenError("invalid_grant", "authorization code does not exist")
            return self._issue_tokens(
                client_id=stored.client_id,
                scopes=stored.scopes,
                resource=stored.resource,
            )

    # -- refresh tokens ---------------------------------------------------------

    async def load_refresh_token(self, client, refresh_token: str) -> Optional[RefreshToken]:
        with self._lock:
            grant_id = self._refresh_index.get(refresh_token)
            grant = self._grants.get(grant_id) if grant_id else None
            if grant is None:
                return None
            return StoredRefreshToken(
                token=grant.refresh_token,
                client_id=grant.client_id,
                scopes=list(grant.scopes),
                expires_at=grant.refresh_expires_at,
                resource=grant.resource,
                grant_id=grant.grant_id,
            )

    async def exchange_refresh_token(self, client, refresh_token, scopes: list) -> OAuthToken:
        with self._lock:
            grant_id = self._refresh_index.get(refresh_token.token)
            grant = self._grants.get(grant_id) if grant_id else None
            if grant is None:
                raise TokenError("invalid_grant", "refresh token does not exist")
            # Rotate: revoke the old pair before issuing a new one.
            self._revoke_grant(grant.grant_id)
            return self._issue_tokens(
                client_id=grant.client_id,
                scopes=list(scopes) if scopes else list(grant.scopes),
                resource=grant.resource,
            )

    # -- access tokens ------------------------------------------------------------

    async def load_access_token(self, token: str) -> Optional[AccessToken]:
        with self._lock:
            grant_id = self._access_index.get(token)
            grant = self._grants.get(grant_id) if grant_id else None
            if grant is None or grant.access_expires_at <= time.time():
                return None
            return StoredAccessToken(
                token=grant.access_token,
                client_id=grant.client_id,
                scopes=list(grant.scopes),
                expires_at=grant.access_expires_at,
                resource=grant.resource,
                grant_id=grant.grant_id,
            )

    async def revoke_token(self, token) -> None:
        token_string = getattr(token, "token", None)
        if not token_string:
            return
        with self._lock:
            grant_id = self._access_index.get(token_string) or self._refresh_index.get(
                token_string
            )
            if grant_id:
                self._revoke_grant(grant_id)

    # -- internals --------------------------------------------------------------

    def _issue_tokens(self, *, client_id: str, scopes: list, resource: Optional[str]) -> OAuthToken:
        """Create a grant with a fresh access/refresh token pair. Lock held."""
        now = int(time.time())
        grant_id = secrets.token_urlsafe(16)
        access_token = secrets.token_urlsafe(32)
        refresh_token = secrets.token_urlsafe(32)
        grant = _Grant(
            grant_id=grant_id,
            client_id=client_id,
            scopes=list(scopes),
            resource=resource,
            access_token=access_token,
            access_expires_at=now + self._access_token_ttl,
            refresh_token=refresh_token,
            refresh_expires_at=(
                now + self._refresh_token_ttl if self._refresh_token_ttl else None
            ),
        )
        self._grants[grant_id] = grant
        self._access_index[access_token] = grant_id
        self._refresh_index[refresh_token] = grant_id
        return OAuthToken(
            access_token=access_token,
            token_type="Bearer",
            expires_in=self._access_token_ttl,
            scope=" ".join(scopes) if scopes else None,
            refresh_token=refresh_token,
        )

    def _revoke_grant(self, grant_id: str) -> None:
        """Remove a grant and both of its tokens. Lock held."""
        grant = self._grants.pop(grant_id, None)
        if grant is None:
            return
        self._access_index.pop(grant.access_token, None)
        self._refresh_index.pop(grant.refresh_token, None)

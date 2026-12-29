"""OIDC login tools, registered only when MEALIE_AUTH_MODE=oidc.

In streamable-http mode the server cannot open a browser on the client
machine, so ``mealie_login`` returns the authorization URL for the user to
open, and ``mealie_auth_status`` reports when the callback has completed.
"""

from typing import Any, Dict

from mcp.server.fastmcp import FastMCP

from mealie.auth import AuthError
from mealie.oidc import OidcSessionAuth
from tools.errors import tool_error_boundary


def register_auth_tools(mcp: FastMCP, client_provider: Any) -> None:
    """Register the OIDC login tools with the MCP server."""

    def _provider() -> OidcSessionAuth:
        auth = client_provider.auth_provider()
        if not isinstance(auth, OidcSessionAuth):
            raise AuthError("OIDC tools require MEALIE_AUTH_MODE=oidc")
        return auth

    @mcp.tool()
    def mealie_login() -> Dict[str, Any]:
        """Start an interactive OIDC login against the Mealie instance.

        Returns the authorization URL. Open it in a browser, log in at the
        identity provider, then poll mealie_auth_status until the status is
        "authenticated". Other tools fail until the login completes.

        Returns:
            Dict[str, Any]: Status "pending" plus the "authorize_url" to open.
        """
        with tool_error_boundary("Error starting OIDC login"):
            url = _provider().authorization_url()
            return {
                "status": "pending",
                "authorize_url": url,
                "message": (
                    "Open this URL in a browser to log in, then poll "
                    "mealie_auth_status until the login completes."
                ),
            }

    @mcp.tool()
    def mealie_auth_status() -> Dict[str, Any]:
        """Report the current OIDC session status without exposing any token.

        Returns:
            Dict[str, Any]: "status" (not_started/pending/authenticated/error/
            expired), a secret-free "detail" message, and "has_token".
        """
        with tool_error_boundary("Error reading OIDC auth status"):
            return _provider().status()

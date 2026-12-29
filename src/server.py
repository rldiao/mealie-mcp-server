import logging
import os
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass, field
from typing import Any, Literal, Optional

from dotenv import load_dotenv
from mcp.server.auth.provider import ProviderTokenVerifier
from mcp.server.auth.settings import (
    AuthSettings,
    ClientRegistrationOptions,
    RevocationOptions,
)
from mcp.server.fastmcp import FastMCP

from mealie import MealieFetcher
from mealie.auth import AuthProvider, StaticKeyAuth
from mealie.mcp_oauth import MealieOAuthProvider
from mealie.oidc import OidcSessionAuth, OidcSettings
from prompts import register_prompts
from tools import register_ai_import_tools, register_all_tools, register_auth_tools

logger = logging.getLogger("mealie-mcp")
Transport = Literal["stdio", "sse", "streamable-http"]


@dataclass(frozen=True)
class ServerConfig:
    base_url: str = field(repr=False)
    api_key: Optional[str] = field(default=None, repr=False)
    auth_mode: Literal["api_key", "oidc"] = "api_key"
    transport: Transport = "stdio"
    host: str = "127.0.0.1"
    port: int = 8765
    log_level: str = "INFO"
    enable_ai_import: bool = False
    oidc_redirect_uri: Optional[str] = None
    oidc_callback_host: str = "127.0.0.1"
    oidc_callback_port: int = 0
    oidc_login_timeout: int = 300
    oidc_authorization_endpoint: Optional[str] = None
    oidc_client_id: Optional[str] = None
    oidc_scope: Optional[str] = None
    mcp_oauth_enabled: bool = False
    mcp_oauth_issuer: Optional[str] = None
    mcp_oauth_access_token_ttl: int = 3600
    mcp_oauth_scopes: str = "mcp"
    mcp_oauth_client_store: Optional[str] = None

    @classmethod
    def from_environment(cls) -> "ServerConfig":
        load_dotenv()
        ai_import = os.getenv("MEALIE_ENABLE_AI_IMPORT", "false").strip().lower()
        if ai_import not in ("true", "false"):
            raise ValueError("MEALIE_ENABLE_AI_IMPORT must be true or false")
        base_url = os.getenv("MEALIE_BASE_URL")
        auth_mode = os.getenv("MEALIE_AUTH_MODE", "api_key").strip().lower()
        if auth_mode not in ("api_key", "oidc"):
            raise ValueError("MEALIE_AUTH_MODE must be api_key or oidc")
        api_key = os.getenv("MEALIE_API_KEY")
        if not base_url or (auth_mode == "api_key" and not api_key):
            raise ValueError(
                "MEALIE_BASE_URL and MEALIE_API_KEY must be set in environment "
                "variables (MEALIE_API_KEY is not required when "
                "MEALIE_AUTH_MODE=oidc)."
            )
        transport = os.getenv("MCP_TRANSPORT", "stdio")
        if transport not in ("stdio", "sse", "streamable-http"):
            raise ValueError("MCP_TRANSPORT must be stdio, sse, or streamable-http")
        try:
            port = int(os.getenv("MCP_PORT", "8765"))
        except ValueError:
            raise ValueError("MCP_PORT must be an integer between 1 and 65535") from None
        if not 1 <= port <= 65535:
            raise ValueError("MCP_PORT must be an integer between 1 and 65535")
        try:
            oidc_callback_port = int(os.getenv("MEALIE_OIDC_CALLBACK_PORT", "0"))
        except ValueError:
            raise ValueError(
                "MEALIE_OIDC_CALLBACK_PORT must be an integer between 0 and 65535"
            ) from None
        if not 0 <= oidc_callback_port <= 65535:
            raise ValueError(
                "MEALIE_OIDC_CALLBACK_PORT must be an integer between 0 and 65535"
            )
        try:
            oidc_login_timeout = int(os.getenv("MEALIE_OIDC_LOGIN_TIMEOUT", "300"))
        except ValueError:
            raise ValueError("MEALIE_OIDC_LOGIN_TIMEOUT must be a positive integer") from None
        if oidc_login_timeout <= 0:
            raise ValueError("MEALIE_OIDC_LOGIN_TIMEOUT must be a positive integer")
        oauth_enabled_raw = os.getenv("MCP_OAUTH_ENABLED", "false").strip().lower()
        if oauth_enabled_raw not in ("true", "false"):
            raise ValueError("MCP_OAUTH_ENABLED must be true or false")
        mcp_oauth_enabled = oauth_enabled_raw == "true"
        mcp_oauth_issuer = os.getenv("MCP_OAUTH_ISSUER") or None
        if mcp_oauth_enabled:
            if auth_mode != "oidc":
                raise ValueError("MCP_OAUTH_ENABLED requires MEALIE_AUTH_MODE=oidc")
            if transport == "stdio":
                raise ValueError(
                    "MCP_OAUTH_ENABLED requires an HTTP transport "
                    "(streamable-http or sse)"
                )
            if not mcp_oauth_issuer:
                raise ValueError(
                    "MCP_OAUTH_ISSUER must be set when MCP_OAUTH_ENABLED=true"
                )
        try:
            mcp_oauth_access_token_ttl = int(os.getenv("MCP_OAUTH_ACCESS_TOKEN_TTL", "3600"))
        except ValueError:
            raise ValueError(
                "MCP_OAUTH_ACCESS_TOKEN_TTL must be a positive integer"
            ) from None
        if mcp_oauth_access_token_ttl <= 0:
            raise ValueError("MCP_OAUTH_ACCESS_TOKEN_TTL must be a positive integer")
        level = logging.getLevelNamesMapping().get(
            os.getenv("LOG_LEVEL", "INFO").upper(), logging.INFO
        )
        log_level = logging.getLevelName(level)
        if log_level not in ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"):
            log_level = "INFO"
        return cls(
            base_url=base_url,
            api_key=api_key,
            auth_mode=auth_mode,
            transport=transport,
            host=os.getenv("MCP_HOST", "127.0.0.1"),
            port=port,
            log_level=log_level,
            enable_ai_import=ai_import == "true",
            oidc_redirect_uri=os.getenv("MEALIE_OIDC_REDIRECT_URI") or None,
            oidc_callback_host=os.getenv("MEALIE_OIDC_CALLBACK_HOST", "127.0.0.1"),
            oidc_callback_port=oidc_callback_port,
            oidc_login_timeout=oidc_login_timeout,
            oidc_authorization_endpoint=os.getenv("MEALIE_OIDC_AUTHORIZATION_ENDPOINT")
            or None,
            oidc_client_id=os.getenv("MEALIE_OIDC_CLIENT_ID") or None,
            oidc_scope=os.getenv("MEALIE_OIDC_SCOPE") or None,
            mcp_oauth_enabled=mcp_oauth_enabled,
            mcp_oauth_issuer=mcp_oauth_issuer,
            mcp_oauth_access_token_ttl=mcp_oauth_access_token_ttl,
            mcp_oauth_scopes=os.getenv("MCP_OAUTH_SCOPES", "mcp"),
            mcp_oauth_client_store=os.getenv("MCP_OAUTH_CLIENT_STORE") or None,
        )


def _configure_logging(level: str) -> None:
    logging.basicConfig(
        level=level,
        format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
        handlers=[logging.StreamHandler()],
    )
    logger.setLevel(level)


def _build_auth_provider(config: ServerConfig) -> AuthProvider:
    if config.auth_mode == "oidc":
        return OidcSessionAuth(
            config.base_url,
            OidcSettings(
                redirect_uri=config.oidc_redirect_uri,
                callback_host=config.oidc_callback_host,
                callback_port=config.oidc_callback_port,
                login_timeout=config.oidc_login_timeout,
                authorization_endpoint=config.oidc_authorization_endpoint,
                client_id=config.oidc_client_id,
                scope=config.oidc_scope,
            ),
            allow_interactive_relogin=config.transport == "stdio",
        )
    if not config.api_key:
        raise ValueError("MEALIE_API_KEY must be set when MEALIE_AUTH_MODE=api_key")
    return StaticKeyAuth(config.api_key)


class _ClientProvider:
    def __init__(self, config: ServerConfig | None):
        self.config = config
        self._client: MealieFetcher | None = None
        self._auth: AuthProvider | None = None
        self._users = 0

    def configuration(self) -> ServerConfig:
        if self.config is None:
            self.config = ServerConfig.from_environment()
        return self.config

    def auth_provider(self) -> AuthProvider:
        if self._auth is None:
            self._auth = _build_auth_provider(self.configuration())
        return self._auth

    def __getattr__(self, name: str) -> Any:
        if self._client is None:
            raise RuntimeError("Mealie tools require an active server lifespan")
        return getattr(self._client, name)

    @contextmanager
    def acquire(self) -> Iterator[MealieFetcher]:
        if self._client is None:
            config = self.configuration()
            _configure_logging(config.log_level)
            auth = self.auth_provider()
            if isinstance(auth, OidcSessionAuth) and config.transport == "stdio":
                # Local stdio: log in via the system browser before the client
                # health check runs.
                auth.ensure_login()
            self._client = MealieFetcher(config.base_url, auth)
        self._users += 1
        try:
            yield self._client
        finally:
            self._users -= 1
            if self._users == 0 and self._client is not None:
                client, self._client = self._client, None
                client.close()

    def close(self) -> None:
        client, self._client = self._client, None
        if client is not None:
            client.close()
        auth, self._auth = self._auth, None
        if auth is not None:
            close = getattr(auth, "close", None)
            if callable(close):
                close()

    @asynccontextmanager
    async def lifespan(self) -> AsyncIterator[MealieFetcher]:
        with self.acquire() as client:
            yield client


class _MealieServer(FastMCP):
    def __init__(self, config: ServerConfig | None):
        self.client_provider = _ClientProvider(config)
        self._ai_import_registered = False
        self._auth_registered = False
        self._oauth_configured = False
        self._oauth_provider: MealieOAuthProvider | None = None

        @asynccontextmanager
        async def lifespan(_: FastMCP) -> AsyncIterator[dict[str, MealieFetcher]]:
            self._configure_optional_tools()
            async with self.client_provider.lifespan() as client:
                yield {"mealie": client}

        super().__init__(
            "mealie",
            host=config.host if config else "127.0.0.1",
            port=config.port if config else 8765,
            log_level=config.log_level if config else "INFO",
            lifespan=lifespan,
            # Avoid retaining server-side session state between HTTP requests.
            stateless_http=True,
        )

    def _configure_optional_tools(self) -> None:
        config = self.client_provider.configuration()
        if config.enable_ai_import and not self._ai_import_registered:
            register_ai_import_tools(self, self.client_provider)
            self._ai_import_registered = True
        if (
            config.auth_mode == "oidc"
            and not config.mcp_oauth_enabled
            and not self._auth_registered
        ):
            register_auth_tools(self, self.client_provider)
            self._auth_registered = True

    def _configure_oauth(self) -> None:
        """Wire MCP-OAuth at call time, never at import time (AGENTS.md).

        FastMCP validates auth arguments only in ``__init__``; setting them
        here before the ASGI app is built is safe because ``streamable_http_app``
        and ``sse_app`` read them when constructing routes and middleware.
        """
        if self._oauth_configured:
            return
        config = self.client_provider.configuration()
        if not config.mcp_oauth_enabled:
            return
        auth = self.client_provider.auth_provider()
        if not isinstance(auth, OidcSessionAuth):
            raise ValueError("MCP_OAUTH_ENABLED requires MEALIE_AUTH_MODE=oidc")
        if not config.mcp_oauth_issuer:
            raise ValueError("MCP_OAUTH_ISSUER must be set when MCP_OAUTH_ENABLED=true")
        issuer = config.mcp_oauth_issuer.rstrip("/")
        scopes = [scope for scope in config.mcp_oauth_scopes.split() if scope]
        resource_path = (
            self.settings.streamable_http_path
            if config.transport == "streamable-http"
            else self.settings.sse_path
        )
        provider = MealieOAuthProvider(
            auth,
            access_token_ttl=config.mcp_oauth_access_token_ttl,
            # Persist the client registry so restarts do not invalidate the
            # client_id that MCP clients such as VS Code have stored.
            client_store_path=config.mcp_oauth_client_store
            or os.path.join(os.path.expanduser("~"), ".mealie-mcp", "oauth-clients.json"),
        )
        self.settings.auth = AuthSettings(
            issuer_url=issuer,
            resource_server_url=f"{issuer}{resource_path}",
            client_registration_options=ClientRegistrationOptions(
                enabled=True,
                valid_scopes=scopes or None,
                default_scopes=scopes or None,
            ),
            revocation_options=RevocationOptions(enabled=True),
            required_scopes=[],
            # Tokens are opaque and only ever issued by this provider; the
            # resource indicator is stored on tokens but not enforced so
            # clients that do not send one are not locked out.
            validate_token_resource=False,
        )
        self._auth_server_provider = provider
        self._token_verifier = ProviderTokenVerifier(provider)
        self._oauth_provider = provider
        self._oauth_configured = True
        logger.info({"operation": "MCP-OAuth enabled"})

    def _apply_auth_transport_settings(self) -> None:
        config = self.client_provider.configuration()
        if config.auth_mode == "oidc":
            # The OIDC token lives in this process; stateless HTTP would rebuild
            # the client (and lose the login) on every request. This runs at
            # call time, never at import time, so `mcp` discovery stays
            # configuration-free.
            self.settings.stateless_http = False

    def run(self, transport: Transport = "stdio", mount_path: str | None = None) -> None:
        config = self.client_provider.configuration()
        self._configure_optional_tools()
        self._configure_oauth()
        self._apply_auth_transport_settings()
        self.settings.host = config.host
        self.settings.port = config.port
        self.settings.log_level = config.log_level
        _configure_logging(config.log_level)
        # Uvicorn consumes ASGI startup exceptions; fail before entering it so
        # unsuccessful health checks also produce a failing console exit status.
        try:
            with self.client_provider.acquire():
                super().run(transport=transport, mount_path=mount_path)
        finally:
            self.client_provider.close()

    def _application_lifespan(self, app):
        original_lifespan = app.router.lifespan_context

        @asynccontextmanager
        async def lifespan(application):
            self._configure_optional_tools()
            # SDK lifespans are per MCP session. HTTP also needs an outer owner
            # to check health at startup and keep the client alive between sessions.
            try:
                async with self.client_provider.lifespan():
                    async with original_lifespan(application) as state:
                        yield state
            finally:
                # Runs after the acquire above has released the client.
                self.client_provider.close()

        app.router.lifespan_context = lifespan
        return app

    def streamable_http_app(self):
        self._configure_oauth()
        self._apply_auth_transport_settings()
        return self._application_lifespan(super().streamable_http_app())

    def sse_app(self, mount_path: str | None = None):
        self._configure_oauth()
        self._apply_auth_transport_settings()
        return self._application_lifespan(super().sse_app(mount_path))


def create_server(config: ServerConfig | None = None) -> FastMCP:
    """Build a discoverable server without reading configuration or opening HTTP."""
    server = _MealieServer(config)
    register_prompts(server)
    register_all_tools(server, server.client_provider)
    if config is not None:
        server._configure_optional_tools()
    return server


# The SDK's `mcp dev` command discovers this instance without needing credentials.
mcp = create_server()


def main() -> None:
    try:
        config = ServerConfig.from_environment()
        _configure_logging(config.log_level)
        server = create_server(config)
        logger.info({"operation": "Starting Mealie MCP server"})
        server.run(transport=config.transport)
    except Exception as error:
        logger.critical(
            {"operation": "Running Mealie MCP server", "error_type": type(error).__name__}
        )
        raise


if __name__ == "__main__":
    main()

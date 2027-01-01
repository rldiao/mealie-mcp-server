import hashlib
import logging
import os
import re
import time
from collections import OrderedDict
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass, field
from typing import Any, Literal

from dotenv import load_dotenv
from mcp.server.fastmcp import FastMCP
from mcp.server.lowlevel.server import request_ctx

from mealie import MealieFetcher
from mealie.client import check_mealie_health
from prompts import register_prompts
from tools import register_ai_import_tools, register_all_tools

logger = logging.getLogger("mealie-mcp")
Transport = Literal["stdio", "sse", "streamable-http"]
HEADER_NAME_RE = re.compile(r"^[!#$%&'*+\-.^_`|~0-9A-Za-z]+$")
HEADER_CLIENT_CACHE_LIMIT = 64
HEADER_CLIENT_CACHE_TTL_SECONDS = 30 * 60


@dataclass(frozen=True)
class ServerConfig:
    base_url: str = field(repr=False)
    api_key: str | None = field(default=None, repr=False)
    transport: Transport = "stdio"
    host: str = "127.0.0.1"
    port: int = 8765
    log_level: str = "INFO"
    enable_ai_import: bool = False
    api_key_header: str | None = None

    @classmethod
    def from_environment(cls) -> "ServerConfig":
        load_dotenv()
        ai_import = os.getenv("MEALIE_ENABLE_AI_IMPORT", "false").strip().lower()
        if ai_import not in ("true", "false"):
            raise ValueError("MEALIE_ENABLE_AI_IMPORT must be true or false")
        base_url = os.getenv("MEALIE_BASE_URL")
        if not base_url:
            raise ValueError("MEALIE_BASE_URL must be set in environment variables.")
        api_key = os.getenv("MEALIE_API_KEY") or None
        api_key_header = os.getenv("MEALIE_API_KEY_HEADER", "").strip() or None
        if api_key_header is not None and not HEADER_NAME_RE.fullmatch(api_key_header):
            raise ValueError("MEALIE_API_KEY_HEADER must be a valid HTTP header name")
        transport = os.getenv("MCP_TRANSPORT", "stdio")
        if transport not in ("stdio", "sse", "streamable-http"):
            raise ValueError("MCP_TRANSPORT must be stdio, sse, or streamable-http")
        if not api_key and (transport == "stdio" or api_key_header is None):
            if transport == "stdio":
                raise ValueError("MEALIE_API_KEY must be set for stdio transport.")
            raise ValueError(
                "MEALIE_API_KEY or MEALIE_API_KEY_HEADER must be set in environment variables."
            )
        try:
            port = int(os.getenv("MCP_PORT", "8765"))
        except ValueError:
            raise ValueError("MCP_PORT must be an integer between 1 and 65535") from None
        if not 1 <= port <= 65535:
            raise ValueError("MCP_PORT must be an integer between 1 and 65535")
        level = logging.getLevelNamesMapping().get(
            os.getenv("LOG_LEVEL", "INFO").upper(), logging.INFO
        )
        log_level = logging.getLevelName(level)
        if log_level not in ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"):
            log_level = "INFO"
        return cls(
            base_url=base_url,
            api_key=api_key,
            api_key_header=api_key_header,
            transport=transport,
            host=os.getenv("MCP_HOST", "127.0.0.1"),
            port=port,
            log_level=log_level,
            enable_ai_import=ai_import == "true",
        )


def _configure_logging(level: str) -> None:
    logging.basicConfig(
        level=level,
        format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
        handlers=[logging.StreamHandler()],
    )
    logger.setLevel(level)


def _request_api_key(header_name: str) -> str:
    try:
        request = request_ctx.get().request
    except LookupError:
        request = None
    if request is None:
        raise ValueError(
            f"Mealie API key header {header_name!r} is only available for HTTP requests"
        )
    header_value = request.headers.get(header_name, "").strip()
    if header_value.lower() == "bearer":
        header_value = ""
    elif header_value.lower().startswith("bearer "):
        header_value = header_value[7:].strip()
    if not header_value:
        raise ValueError(f"Missing Mealie API key in {header_name} header")
    return header_value


class _ClientProvider:
    def __init__(self, config: ServerConfig | None):
        self.config = config
        self._client: MealieFetcher | None = None
        self._header_clients: OrderedDict[str, tuple[float, MealieFetcher]] = OrderedDict()
        self._users = 0

    def configuration(self) -> ServerConfig:
        if self.config is None:
            self.config = ServerConfig.from_environment()
        return self.config

    @staticmethod
    def _header_auth_enabled(config: ServerConfig) -> bool:
        return config.api_key_header is not None and config.transport != "stdio"

    @staticmethod
    def _header_cache_key(api_key: str) -> str:
        return hashlib.sha256(api_key.encode("utf-8")).hexdigest()

    def _evict_expired_header_clients(self, now: float) -> None:
        while self._header_clients:
            cache_key, (last_used, client) = next(iter(self._header_clients.items()))
            if now - last_used < HEADER_CLIENT_CACHE_TTL_SECONDS:
                return
            del self._header_clients[cache_key]
            client.close()

    def _current_client(self) -> MealieFetcher:
        config = self.configuration()
        if self._header_auth_enabled(config):
            if self._users == 0:
                raise RuntimeError("Mealie tools require an active server lifespan")
            api_key = _request_api_key(config.api_key_header)
            now = time.monotonic()
            self._evict_expired_header_clients(now)
            cache_key = self._header_cache_key(api_key)
            cached = self._header_clients.get(cache_key)
            if cached is not None:
                _, client = cached
                self._header_clients.move_to_end(cache_key)
                self._header_clients[cache_key] = (now, client)
                return client
            client = MealieFetcher(config.base_url, api_key)
            while len(self._header_clients) >= HEADER_CLIENT_CACHE_LIMIT:
                _, (_, evicted) = self._header_clients.popitem(last=False)
                evicted.close()
            self._header_clients[cache_key] = (now, client)
            return client
        if self._client is None:
            raise RuntimeError("Mealie tools require an active server lifespan")
        return self._client

    def __getattr__(self, name: str) -> Any:
        return getattr(self._current_client(), name)

    def _close_header_clients(self) -> None:
        clients = list(self._header_clients.values())
        self._header_clients.clear()
        for _, client in clients:
            client.close()

    @contextmanager
    def acquire(self) -> Iterator[Any]:
        config = self.configuration()
        header_auth = self._header_auth_enabled(config)
        if not header_auth and self._client is None:
            _configure_logging(config.log_level)
            self._client = MealieFetcher(config.base_url, config.api_key)
        elif header_auth and self._users == 0:
            _configure_logging(config.log_level)
            check_mealie_health(config.base_url)
        self._users += 1
        try:
            yield self if header_auth else self._client
        finally:
            self._users -= 1
            if self._users == 0:
                if header_auth:
                    self._close_header_clients()
                else:
                    client, self._client = self._client, None
                    client.close()

    @asynccontextmanager
    async def lifespan(self) -> AsyncIterator[Any]:
        with self.acquire() as client:
            yield client


class _MealieServer(FastMCP):
    def __init__(self, config: ServerConfig | None):
        self.client_provider = _ClientProvider(config)
        self._ai_import_registered = False

        @asynccontextmanager
        async def lifespan(_: FastMCP) -> AsyncIterator[dict[str, Any]]:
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

    def run(self, transport: Transport = "stdio", mount_path: str | None = None) -> None:
        config = self.client_provider.configuration()
        self._configure_optional_tools()
        self.settings.host = config.host
        self.settings.port = config.port
        self.settings.log_level = config.log_level
        _configure_logging(config.log_level)
        # Uvicorn consumes ASGI startup exceptions; fail before entering it so
        # unsuccessful health checks also produce a failing console exit status.
        with self.client_provider.acquire():
            super().run(transport=transport, mount_path=mount_path)

    def _application_lifespan(self, app):
        original_lifespan = app.router.lifespan_context

        @asynccontextmanager
        async def lifespan(application):
            self._configure_optional_tools()
            # SDK lifespans are per MCP session. HTTP also needs an outer owner
            # to check health at startup and keep the client alive between sessions.
            async with self.client_provider.lifespan():
                async with original_lifespan(application) as state:
                    yield state

        app.router.lifespan_context = lifespan
        return app

    def streamable_http_app(self):
        return self._application_lifespan(super().streamable_http_app())

    def sse_app(self, mount_path: str | None = None):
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

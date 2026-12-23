"""Startup and transport checks without a live Mealie instance."""

import json
import logging
import runpy
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import anyio
import httpx
import pytest


@pytest.fixture
def load_server(monkeypatch, request):
    monkeypatch.setenv("MEALIE_BASE_URL", "http://mealie.invalid")
    monkeypatch.setenv("MEALIE_API_KEY", "test-placeholder")
    for name in (
        "MCP_TRANSPORT",
        "MCP_HOST",
        "MCP_PORT",
        "MEALIE_ENABLE_AI_IMPORT",
        "MEALIE_API_KEY_HEADER",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr("dotenv.load_dotenv", lambda: None)

    def load(health_status=200):
        requests = []

        def respond(api_request):
            requests.append(api_request)
            if api_request.url.path == "/api/users/self":
                return httpx.Response(200, json={"admin": False}, request=api_request)
            if api_request.url.path == "/api/app/about":
                return httpx.Response(health_status, json={})
            assert api_request.url.path == "/api/recipes"
            return httpx.Response(200, json={"items": [], "total": 0})

        client = httpx.Client(
            base_url="http://mealie.invalid",
            transport=httpx.MockTransport(respond),
        )
        request.addfinalizer(client.close)
        factory = Mock(return_value=client)
        monkeypatch.setattr("mealie.client.httpx.Client", factory)
        namespace = runpy.run_module("server", run_name="transport_test_server")
        return namespace, client, requests, factory

    return load


@pytest.fixture
def load_header_server(monkeypatch, request):
    monkeypatch.setenv("MEALIE_BASE_URL", "http://mealie.invalid")
    monkeypatch.delenv("MEALIE_API_KEY", raising=False)
    monkeypatch.setenv("MEALIE_API_KEY_HEADER", "Authorization")
    monkeypatch.setenv("MCP_TRANSPORT", "streamable-http")
    for name in ("MCP_HOST", "MCP_PORT", "MEALIE_ENABLE_AI_IMPORT"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr("dotenv.load_dotenv", lambda: None)
    real_client = httpx.Client

    def load(health_status=200):
        requests = []
        clients = []

        def respond(api_request):
            requests.append(api_request)
            if api_request.url.path == "/api/users/self":
                auth = api_request.headers.get("authorization")
                if auth not in ("Bearer key-one", "Bearer key-two"):
                    return httpx.Response(401, json={}, request=api_request)
                return httpx.Response(200, json={"admin": False}, request=api_request)
            if api_request.url.path == "/api/app/about":
                return httpx.Response(health_status, json={}, request=api_request)
            assert api_request.url.path == "/api/recipes"
            return httpx.Response(200, json={"items": [], "total": 0}, request=api_request)

        def factory(*args, **kwargs):
            client = real_client(
                *args, transport=httpx.MockTransport(respond), **kwargs
            )
            clients.append(client)
            request.addfinalizer(client.close)
            return client

        monkeypatch.setattr("mealie.client.httpx.Client", factory)
        namespace = runpy.run_module("server", run_name="header_auth_test_server")
        return namespace, clients, requests

    return load


async def test_import_and_discovery_need_no_configuration_or_network(load_server, monkeypatch):
    monkeypatch.delenv("MEALIE_BASE_URL")
    monkeypatch.delenv("MEALIE_API_KEY")
    dotenv = Mock()
    monkeypatch.setattr("dotenv.load_dotenv", dotenv)
    server, _, requests, factory = load_server()
    assert isinstance(server["mcp"], server["FastMCP"])
    assert await server["mcp"].list_tools()
    assert await server["mcp"].list_prompts()
    assert requests == []
    factory.assert_not_called()
    dotenv.assert_not_called()


def test_sdk_import_server_discovery_is_lazy(load_server, monkeypatch):
    from mcp.cli.cli import _import_server

    monkeypatch.delenv("MEALIE_BASE_URL")
    monkeypatch.delenv("MEALIE_API_KEY")
    _, _, requests, factory = load_server()
    discovered = _import_server(Path("src/server.py").resolve())
    assert discovered.name == "mealie"
    factory.assert_not_called()
    assert requests == []


def test_script_entry_point_uses_main_without_import_time_http(load_server):
    server, client, requests, factory = load_server()
    assert requests == []
    with patch.object(server["FastMCP"], "run", autospec=True) as run:
        runpy.run_path("src/server.py", run_name="__main__")
    run.assert_called_once()
    assert run.call_args.kwargs["transport"] == "stdio"
    assert requests[0].url.path == "/api/app/about"
    assert client.is_closed
    factory.assert_called_once()


@pytest.mark.parametrize("transport", [None, "sse", "streamable-http"])
def test_transport_selection(load_server, monkeypatch, transport):
    if transport:
        monkeypatch.setenv("MCP_TRANSPORT", transport)
        monkeypatch.setenv("MCP_HOST", "0.0.0.0")
        monkeypatch.setenv("MCP_PORT", "8766")

    server, client, requests, factory = load_server()
    with patch.object(server["FastMCP"], "run", autospec=True) as run:
        server["main"]()
    mcp = run.call_args.args[0]
    assert mcp.settings.host == ("0.0.0.0" if transport else "127.0.0.1")
    assert mcp.settings.port == (8766 if transport else 8765)
    run.assert_called_once_with(mcp, transport=transport or "stdio", mount_path=None)
    assert requests[0].url.path == "/api/app/about"
    factory.assert_called_once()
    assert client.is_closed


def server_lifespan(mcp, transport):
    if transport == "stdio":
        return mcp.settings.lifespan(mcp)
    app = mcp.sse_app() if transport == "sse" else mcp.streamable_http_app()
    return app.router.lifespan_context(app)


@pytest.mark.parametrize("transport", ["stdio", "sse", "streamable-http"])
async def test_startup_rejects_failed_health_check_and_closes(load_server, transport):
    server, client, requests, factory = load_server(health_status=503)
    with pytest.raises(httpx.HTTPStatusError):
        async with server_lifespan(server["mcp"], transport):
            pytest.fail("Unhealthy startup must not enter the running lifespan")
    assert requests[0].url.path == "/api/app/about"
    assert client.is_closed
    factory.assert_called_once()


@pytest.mark.parametrize("transport", ["stdio", "sse", "streamable-http"])
async def test_lifespan_closes_on_normal_shutdown(load_server, transport):
    server, client, requests, factory = load_server()
    async with server_lifespan(server["mcp"], transport):
        assert not client.is_closed
        assert requests[0].url.path == "/api/app/about"
    assert client.is_closed
    factory.assert_called_once()


async def test_lifespan_closes_when_running_server_fails(load_server):
    server, client, _, _ = load_server()
    with pytest.raises(RuntimeError, match="synthetic failure"):
        async with server_lifespan(server["mcp"], "stdio"):
            raise RuntimeError("synthetic failure")
    assert client.is_closed


async def test_stdio_eof_runs_health_check_and_closes_client(load_server, monkeypatch):
    server, client, requests, factory = load_server()

    @asynccontextmanager
    async def empty_stdio():
        input_send, input_receive = anyio.create_memory_object_stream()
        output_send, output_receive = anyio.create_memory_object_stream()
        async with input_send, input_receive, output_send, output_receive:
            await input_send.aclose()
            yield input_receive, output_send

    monkeypatch.setattr("mcp.server.fastmcp.server.stdio_server", empty_stdio)
    await server["mcp"].run_stdio_async()
    assert requests[0].url.path == "/api/app/about"
    factory.assert_called_once()
    assert client.is_closed


async def test_http_client_survives_individual_mcp_sessions(load_server):
    server, client, _, factory = load_server()
    mcp = server["mcp"]
    async with server_lifespan(mcp, "streamable-http"):
        for _ in range(2):
            async with mcp.settings.lifespan(mcp):
                assert not client.is_closed
            assert not client.is_closed
        factory.assert_called_once()
    assert client.is_closed


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("MEALIE_BASE_URL", ""),
        ("MEALIE_API_KEY", ""),
        ("MEALIE_API_KEY_HEADER", "bad header"),
        ("MEALIE_API_KEY_HEADER", "Bad\r\nHeader"),
        ("MCP_TRANSPORT", "unsupported"),
        ("MCP_PORT", "not-a-port"),
        ("MCP_PORT", "0"),
        ("MCP_PORT", "65536"),
        ("MEALIE_ENABLE_AI_IMPORT", "yes"),
        ("MEALIE_ENABLE_AI_IMPORT", ""),
    ],
)
def test_invalid_configuration_fails_before_http_allocation(load_server, monkeypatch, name, value):
    monkeypatch.setenv(name, value)
    server, _, requests, factory = load_server()
    with pytest.raises(ValueError):
        server["main"]()
    assert requests == []
    factory.assert_not_called()


def test_header_auth_configuration_for_http_does_not_require_shared_key(
    load_server, monkeypatch
):
    monkeypatch.delenv("MEALIE_API_KEY")
    monkeypatch.setenv("MEALIE_API_KEY_HEADER", "Authorization")
    monkeypatch.setenv("MCP_TRANSPORT", "streamable-http")
    server, _, requests, factory = load_server()

    config = server["ServerConfig"].from_environment()

    assert config.api_key is None
    assert config.api_key_header == "Authorization"
    assert requests == []
    factory.assert_not_called()


def test_header_only_configuration_is_rejected_for_stdio(load_server, monkeypatch):
    monkeypatch.delenv("MEALIE_API_KEY")
    monkeypatch.setenv("MEALIE_API_KEY_HEADER", "Authorization")
    server, _, requests, factory = load_server()

    with pytest.raises(ValueError, match="MEALIE_API_KEY"):
        server["ServerConfig"].from_environment()
    assert requests == []
    factory.assert_not_called()


@pytest.mark.parametrize(
    ("header_name", "header_value", "expected"),
    [
        ("Authorization", "Bearer key-one", "key-one"),
        ("Authorization", "bearer   key-one ", "key-one"),
        ("X-Mealie-API-Key", "key-one", "key-one"),
        ("Authorization", "key-one", "key-one"),
    ],
)
def test_request_api_key_accepts_bearer_and_raw_headers(
    load_server, header_name, header_value, expected
):
    server, _, _, _ = load_server()
    request_context = server["request_ctx"]
    token = request_context.set(
        SimpleNamespace(request=SimpleNamespace(headers=httpx.Headers({header_name: header_value})))
    )
    try:
        assert server["_request_api_key"](header_name) == expected
    finally:
        request_context.reset(token)


@pytest.mark.parametrize(
    ("header_name", "headers"),
    [
        ("Authorization", {}),
        ("Authorization", {"Authorization": "Bearer"}),
        ("X-Mealie-API-Key", {"Authorization": "Bearer key-one"}),
    ],
)
def test_request_api_key_rejects_missing_or_empty_headers(load_server, header_name, headers):
    server, _, _, _ = load_server()
    request_context = server["request_ctx"]
    token = request_context.set(
        SimpleNamespace(request=SimpleNamespace(headers=httpx.Headers(headers)))
    )
    try:
        with pytest.raises(ValueError, match="Missing Mealie API key"):
            server["_request_api_key"](header_name)
    finally:
        request_context.reset(token)


def test_header_client_cache_is_bounded_and_evicts_lru_clients(
    load_header_server, monkeypatch
):
    server, _, _ = load_header_server()
    created = []

    class FakeFetcher:
        def __init__(self, base_url, api_key):
            self.base_url = base_url
            self.api_key = api_key
            self.closed = False
            created.append(self)

        def close(self):
            self.closed = True

    monkeypatch.setitem(server, "MealieFetcher", FakeFetcher)
    monkeypatch.setitem(server, "check_mealie_health", lambda _: None)
    monkeypatch.setitem(server, "HEADER_CLIENT_CACHE_LIMIT", 2)
    config = server["ServerConfig"](
        base_url="http://mealie.invalid",
        api_key_header="Authorization",
        transport="streamable-http",
        log_level="WARNING",
    )
    provider = server["_ClientProvider"](config)
    request_context = server["request_ctx"]

    def current_client(api_key):
        token = request_context.set(
            SimpleNamespace(
                request=SimpleNamespace(
                    headers=httpx.Headers({"Authorization": f"Bearer {api_key}"})
                )
            )
        )
        try:
            return provider._current_client()
        finally:
            request_context.reset(token)

    with provider.acquire():
        first = current_client("key-one")
        second = current_client("key-two")
        assert current_client("key-one") is first
        assert not first.closed
        assert not second.closed

        third = current_client("key-three")
        assert second.closed
        assert not first.closed
        assert not third.closed
        assert len(provider._header_clients) == 2
        assert all(
            secret not in cache_key
            for cache_key in provider._header_clients
            for secret in ("key-one", "key-two", "key-three")
        )

    assert first.closed
    assert third.closed
    assert len(created) == 3


def test_header_client_cache_expires_idle_clients(load_header_server, monkeypatch):
    server, _, _ = load_header_server()
    now = [100.0]
    created = []

    class FakeFetcher:
        def __init__(self, base_url, api_key):
            self.closed = False
            created.append(self)

        def close(self):
            self.closed = True

    monkeypatch.setitem(server, "MealieFetcher", FakeFetcher)
    monkeypatch.setitem(server, "check_mealie_health", lambda _: None)
    monkeypatch.setitem(
        server, "time", SimpleNamespace(monotonic=lambda: now[0])
    )
    config = server["ServerConfig"](
        base_url="http://mealie.invalid",
        api_key_header="Authorization",
        transport="streamable-http",
        log_level="WARNING",
    )
    provider = server["_ClientProvider"](config)
    request_context = server["request_ctx"]

    def current_client(api_key):
        token = request_context.set(
            SimpleNamespace(
                request=SimpleNamespace(
                    headers=httpx.Headers({"Authorization": f"Bearer {api_key}"})
                )
            )
        )
        try:
            return provider._current_client()
        finally:
            request_context.reset(token)

    with provider.acquire():
        first = current_client("key-one")
        now[0] += server["HEADER_CLIENT_CACHE_TTL_SECONDS"] + 1
        second = current_client("key-one")
        assert first.closed
        assert second is not first
        assert len(provider._header_clients) == 1

    assert second.closed
    assert len(created) == 2


@pytest.mark.parametrize("value,enabled", [("true", True), ("TRUE", True), ("false", False), ("False", False)])
@pytest.mark.parametrize("transport", ["stdio", "sse", "streamable-http"])
async def test_ai_import_lazy_runtime_registration(load_server, monkeypatch, value, enabled, transport):
    monkeypatch.setenv("MEALIE_ENABLE_AI_IMPORT", value)
    namespace, _, requests, factory = load_server()
    mcp = namespace["mcp"]
    assert len(await mcp.list_tools()) == 62
    factory.assert_not_called()
    assert requests == []
    async with server_lifespan(mcp, transport):
        tools = await mcp.list_tools()
        assert len(tools) == (63 if enabled else 62)
        assert ("import_recipe_with_ai" in {t.name for t in tools}) is enabled
        async with mcp.settings.lifespan(mcp):
            assert len(await mcp.list_tools()) == len(tools)
    factory.assert_called_once()


@pytest.mark.parametrize("enabled", [False, True])
async def test_ai_import_explicit_configuration_discovery(load_server, enabled):
    namespace, _, requests, factory = load_server()
    config = namespace["ServerConfig"]("http://mealie.invalid", "placeholder", enable_ai_import=enabled)
    mcp = namespace["create_server"](config)
    assert len(await mcp.list_tools()) == (63 if enabled else 62)
    factory.assert_not_called()
    assert requests == []


@pytest.mark.parametrize("transport", ["stdio", "sse", "streamable-http"])
async def test_invalid_ai_opt_in_fails_lazy_startup(load_server, monkeypatch, transport):
    monkeypatch.setenv("MEALIE_ENABLE_AI_IMPORT", "invalid")
    namespace, _, requests, factory = load_server()
    with pytest.raises(ValueError, match="MEALIE_ENABLE_AI_IMPORT"):
        async with server_lifespan(namespace["mcp"], transport):
            pytest.fail("Invalid opt-in must fail startup")
    factory.assert_not_called()
    assert requests == []


@pytest.mark.parametrize("transport", ["stdio", "sse", "streamable-http"])
async def test_ai_import_main_registration(load_server, monkeypatch, transport):
    monkeypatch.setenv("MEALIE_ENABLE_AI_IMPORT", "true")
    monkeypatch.setenv("MCP_TRANSPORT", transport)
    namespace, _, _, _ = load_server()
    with patch.object(namespace["FastMCP"], "run", autospec=True) as run:
        namespace["main"]()
    mcp = run.call_args.args[0]
    assert len(await mcp.list_tools()) == 63


@pytest.mark.parametrize(
    ("value", "expected"), [("debug", "DEBUG"), ("WARN", "WARNING"), ("root", "INFO"), ("NOTSET", "INFO")]
)
def test_log_level_is_applied_with_existing_handlers(load_server, monkeypatch, value, expected):
    monkeypatch.setenv("LOG_LEVEL", value)
    server, _, _, _ = load_server()
    with patch.object(server["FastMCP"], "run"):
        server["main"]()
    assert server["logger"].getEffectiveLevel() == getattr(server["logging"], expected)


async def test_debug_configuration_does_not_log_http_urls_or_queries(load_server, monkeypatch, caplog):
    monkeypatch.setenv("LOG_LEVEL", "DEBUG")
    server, _, requests, _ = load_server()
    mcp = server["mcp"]
    with caplog.at_level(logging.DEBUG):
        async with server_lifespan(mcp, "stdio"):
            mcp.client_provider._handle_request(
                "GET", "/api/recipes", params={"search": "private-query-marker"}
            )
            assert server["logger"].getEffectiveLevel() == logging.DEBUG
            assert logging.getLogger("httpx").getEffectiveLevel() >= logging.WARNING
            assert logging.getLogger("httpcore").getEffectiveLevel() >= logging.WARNING
    assert "private-query-marker" in str(requests[-1].url)
    assert "private-query-marker" not in caplog.text
    assert "mealie.invalid" not in caplog.text
    assert "HTTP Request:" not in caplog.text


def test_transport_failure_propagates_without_logging_exception_content(load_server, caplog):
    server, client, _, _ = load_server()
    with patch.object(server["FastMCP"], "run", side_effect=ValueError("Invalid transport")):
        with pytest.raises(ValueError, match="Invalid transport"):
            server["main"]()
    assert "Invalid transport" not in caplog.text
    assert "ValueError" in caplog.text
    assert client.is_closed


def test_main_health_failure_raises_before_http_runner(load_server, monkeypatch):
    monkeypatch.setenv("MCP_TRANSPORT", "streamable-http")
    server, client, _, _ = load_server(health_status=503)
    with patch.object(server["FastMCP"], "run") as run:
        with pytest.raises(httpx.HTTPStatusError):
            server["main"]()
    run.assert_not_called()
    assert client.is_closed


@pytest.mark.parametrize("enable_ai_import", [False, True])
async def test_http_sessions_initialize_list_and_call_tools(load_server, monkeypatch, enable_ai_import):
    # sse-starlette < 3 kept shutdown state in a process-global event. Newer
    # releases removed that attribute, so there is nothing to reset there.
    monkeypatch.setattr(
        "sse_starlette.sse.AppStatus.should_exit_event", None, raising=False
    )
    monkeypatch.setenv("MEALIE_ENABLE_AI_IMPORT", str(enable_ai_import).lower())
    server, mealie_client, requests, factory = load_server()
    app = server["mcp"].streamable_http_app()
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://127.0.0.1:8765",
        ) as client:
            for _ in range(2):
                headers = {"Accept": "application/json, text/event-stream"}
                response = await client.post(
                    "/mcp",
                    headers=headers,
                    json={
                        "jsonrpc": "2.0",
                        "id": 1,
                        "method": "initialize",
                        "params": {
                            "protocolVersion": "2025-03-26",
                            "capabilities": {},
                            "clientInfo": {"name": "test", "version": "1"},
                        },
                    },
                )
                assert response.status_code == 200
                assert '"name":"mealie"' in response.text
                assert "mcp-session-id" not in response.headers

                response = await client.post(
                    "/mcp",
                    headers=headers,
                    json={"jsonrpc": "2.0", "method": "notifications/initialized"},
                )
                assert response.status_code == 202
                response = await client.post(
                    "/mcp",
                    headers=headers,
                    json={"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
                )
                assert response.status_code == 200
                assert "parse_ingredients" in response.text
                assert ('"name":"import_recipe_with_ai"' in response.text) is enable_ai_import

                response = await client.post(
                    "/mcp",
                    headers=headers,
                    json={
                        "jsonrpc": "2.0",
                        "id": 3,
                        "method": "tools/call",
                        "params": {"name": "get_recipes", "arguments": {}},
                    },
                )
                assert response.status_code == 200
                event = next(
                    line[6:]
                    for line in response.text.splitlines()
                    if line.startswith("data: ")
                )
                result = json.loads(event)
                assert "error" not in result
                assert result["result"].get("isError") is not True

    assert sum(req.url.path == "/api/recipes" for req in requests) == 2
    assert sum(req.url.path == "/api/app/about" for req in requests) == 1
    factory.assert_called_once()
    assert mealie_client.is_closed


async def test_header_auth_uses_per_request_clients_and_closes_on_shutdown(
    load_header_server, monkeypatch, caplog
):
    monkeypatch.setenv("LOG_LEVEL", "DEBUG")
    monkeypatch.setattr(
        "sse_starlette.sse.AppStatus.should_exit_event", None, raising=False
    )
    server, clients, requests = load_header_server()
    app = server["mcp"].streamable_http_app()

    async def call_get_recipes(client, headers):
        request_headers = {
            "Accept": "application/json, text/event-stream",
            **headers,
        }
        response = await client.post(
            "/mcp",
            headers=request_headers,
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-03-26",
                    "capabilities": {},
                    "clientInfo": {"name": "test", "version": "1"},
                },
            },
        )
        assert response.status_code == 200
        response = await client.post(
            "/mcp",
            headers=request_headers,
            json={"jsonrpc": "2.0", "method": "notifications/initialized"},
        )
        assert response.status_code == 202
        response = await client.post(
            "/mcp",
            headers=request_headers,
            json={"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        )
        assert response.status_code == 200
        response = await client.post(
            "/mcp",
            headers=request_headers,
            json={
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {"name": "get_recipes", "arguments": {}},
            },
        )
        assert response.status_code == 200
        event = next(
            line[6:]
            for line in response.text.splitlines()
            if line.startswith("data: ")
        )
        return json.loads(event)

    with caplog.at_level(logging.DEBUG):
        async with app.router.lifespan_context(app):
            assert len(clients) == 1
            assert requests[0].url.path == "/api/app/about"
            assert "authorization" not in requests[0].headers
            assert clients[0].is_closed

            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://127.0.0.1:8765",
            ) as client:
                for token in ("key-one", "key-two", "key-one"):
                    result = await call_get_recipes(
                        client, {"Authorization": f"Bearer {token}"}
                    )
                    assert "error" not in result
                    assert result["result"].get("isError") is not True

                missing = await call_get_recipes(client, {})
                assert missing["result"].get("isError") is True
                assert "Missing Mealie API key in Authorization header" in json.dumps(
                    missing
                )

                invalid = await call_get_recipes(
                    client, {"Authorization": "Bearer invalid-token"}
                )
                assert invalid["result"].get("isError") is True
                assert "401" in json.dumps(invalid)

        assert all(client.is_closed for client in clients)

    recipe_headers = [
        request.headers.get("authorization")
        for request in requests
        if request.url.path == "/api/recipes"
    ]
    assert recipe_headers == [
        "Bearer key-one",
        "Bearer key-two",
        "Bearer key-one",
    ]
    assert len(clients) == 4
    assert "key-one" not in caplog.text
    assert "key-two" not in caplog.text
    assert "invalid-token" not in caplog.text


async def test_header_auth_startup_failure_closes_healthcheck_client(
    load_header_server,
):
    server, clients, requests = load_header_server(health_status=503)
    with pytest.raises(httpx.HTTPStatusError):
        async with server_lifespan(server["mcp"], "streamable-http"):
            pytest.fail("Unhealthy startup must not enter the running lifespan")
    assert requests[0].url.path == "/api/app/about"
    assert "authorization" not in requests[0].headers
    assert clients[0].is_closed

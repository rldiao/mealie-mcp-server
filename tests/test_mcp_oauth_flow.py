"""Phase 2 integration: full MCP-OAuth flow against the real FastMCP ASGI app.

Mealie and the upstream IdP are mocked at the HTTP layer; the OAuth endpoints,
middleware, discovery documents and the loopback callback are the real ones.
"""

from urllib.parse import parse_qs, urlparse

import httpx
import pytest

from mealie.oidc import OidcSessionAuth, code_challenge_s256
from server import ServerConfig, create_server

ISSUER = "http://127.0.0.1:8765"  # SDK allows plain HTTP only for loopback issuers
CLIENT_REDIRECT = "http://127.0.0.1:9999/callback"
VERIFIER = "integration-verifier-that-is-long-enough-for-pkce-123"
CHALLENGE = code_challenge_s256(VERIFIER)
NATIVE_CONFIG = {
    "authorization_endpoint": "https://idp.invalid/authorize",
    "client_id": "mealie",
    "scope": "openid email profile",
}


def _oidc_respond(request: httpx.Request) -> httpx.Response:
    if request.url.path == "/api/auth/oauth/native/config":
        return httpx.Response(200, json=NATIVE_CONFIG, request=request)
    if request.url.path == "/api/auth/oauth/native/token":
        payload = json_loads(request)
        assert payload["code"] == "upstream-code-1"
        assert payload["code_verifier"]
        return httpx.Response(200, json={"access_token": "mealie-token-1"}, request=request)
    return httpx.Response(404, request=request)


def json_loads(request):
    import json

    return json.loads(request.content)


def _client_respond(request: httpx.Request) -> httpx.Response:
    if request.url.path == "/api/app/about":
        return httpx.Response(200, json={}, request=request)
    if request.url.path == "/api/users/self":
        return httpx.Response(200, json={"admin": False}, request=request)
    return httpx.Response(200, json={"items": []}, request=request)


@pytest.fixture
def oauth_app(monkeypatch, tmp_path):
    """Real FastMCP app with mocked Mealie/IdP HTTP layers."""
    oidc_http = httpx.Client(
        base_url="http://mealie.invalid", transport=httpx.MockTransport(_oidc_respond)
    )
    client_http = httpx.Client(
        base_url="http://mealie.invalid", transport=httpx.MockTransport(_client_respond)
    )

    def fake_build_auth(config):
        return OidcSessionAuth(config.base_url, http_client=oidc_http)

    monkeypatch.setattr("server._build_auth_provider", fake_build_auth)
    monkeypatch.setattr("mealie.client.httpx.Client", lambda **kwargs: client_http)

    config = ServerConfig(
        base_url="http://mealie.invalid",
        auth_mode="oidc",
        transport="streamable-http",
        mcp_oauth_enabled=True,
        mcp_oauth_issuer=ISSUER,
        mcp_oauth_client_store=str(tmp_path / "oauth-clients.json"),
    )
    server = create_server(config)
    app = server.streamable_http_app()
    yield server, app, oidc_http, client_http
    server.client_provider.close()
    oidc_http.close()
    client_http.close()


async def test_full_oauth_flow(oauth_app):
    server, app, _, _ = oauth_app
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url=ISSUER, follow_redirects=False
        ) as client:
            # 1. Unauthenticated MCP call: 401 + WWW-Authenticate with metadata URL.
            init_payload = {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-06-18",
                    "capabilities": {},
                    "clientInfo": {"name": "test", "version": "1.0"},
                },
            }
            response = await client.post(
                "/mcp",
                json=init_payload,
                headers={"Accept": "application/json, text/event-stream"},
            )
            assert response.status_code == 401
            www = response.headers["www-authenticate"]
            assert www.startswith("Bearer ")
            assert (
                f'resource_metadata="{ISSUER}/.well-known/oauth-protected-resource/mcp"'
                in www
            )

            # 2. Protected resource metadata names this server as authorization server.
            metadata = await client.get("/.well-known/oauth-protected-resource/mcp")
            assert metadata.status_code == 200
            servers = metadata.json()["authorization_servers"]
            assert [url.rstrip("/") for url in servers] == [ISSUER]

            # 3. Authorization server metadata advertises the endpoints.
            as_metadata = await client.get("/.well-known/oauth-authorization-server")
            assert as_metadata.status_code == 200
            doc = as_metadata.json()
            assert doc["authorization_endpoint"] == f"{ISSUER}/authorize"
            assert doc["token_endpoint"] == f"{ISSUER}/token"
            assert doc["registration_endpoint"] == f"{ISSUER}/register"

            # 4. Dynamic client registration (public client, PKCE only).
            registration = await client.post(
                "/register",
                json={
                    "redirect_uris": [CLIENT_REDIRECT],
                    "token_endpoint_auth_method": "none",
                    "grant_types": ["authorization_code", "refresh_token"],
                    "response_types": ["code"],
                    "scope": "mcp",
                },
            )
            assert registration.status_code in (200, 201)
            client_id = registration.json()["client_id"]
            assert client_id

            # 5. /authorize redirects to the upstream IdP (Authelia mock).
            authorize = await client.get(
                "/authorize",
                params={
                    "response_type": "code",
                    "client_id": client_id,
                    "redirect_uri": CLIENT_REDIRECT,
                    "code_challenge": CHALLENGE,
                    "code_challenge_method": "S256",
                    "state": "state-123",
                    "scope": "mcp",
                },
            )
            assert authorize.status_code == 302
            upstream_url = authorize.headers["Location"]
            assert upstream_url.startswith("https://idp.invalid/authorize?")
            upstream_params = parse_qs(urlparse(upstream_url).query)

            # 6. Upstream login returns to our loopback callback, which exchanges
            #    the code at Mealie and redirects back to the OAuth client.
            async with httpx.AsyncClient(follow_redirects=False) as real_client:
                callback = await real_client.get(
                    upstream_params["redirect_uri"][0],
                    params={"code": "upstream-code-1", "state": upstream_params["state"][0]},
                )
            assert callback.status_code == 302
            client_redirect = callback.headers["Location"]
            assert client_redirect.startswith(CLIENT_REDIRECT)
            callback_query = parse_qs(urlparse(client_redirect).query)
            assert callback_query["state"] == ["state-123"]
            code = callback_query["code"][0]

            # 7. Token exchange: wrong verifier fails, correct verifier succeeds.
            token_request = {
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": CLIENT_REDIRECT,
                "client_id": client_id,
            }
            wrong = await client.post(
                "/token", data={**token_request, "code_verifier": "wrong-verifier"}
            )
            assert wrong.status_code == 400
            assert "code_verifier" in wrong.json()["error_description"]

            token_response = await client.post(
                "/token", data={**token_request, "code_verifier": VERIFIER}
            )
            assert token_response.status_code == 200
            tokens = token_response.json()
            assert tokens["access_token"]
            assert tokens["refresh_token"]
            assert tokens["token_type"] == "Bearer"

            # 8. The bearer token unlocks the MCP endpoint.
            authorized = await client.post(
                "/mcp",
                json=init_payload,
                headers={
                    "Accept": "application/json, text/event-stream",
                    "Authorization": f"Bearer {tokens['access_token']}",
                },
            )
            assert authorized.status_code == 200

            # 9. Refresh grant rotates the token pair; the old one is invalid.
            refreshed = await client.post(
                "/token",
                data={
                    "grant_type": "refresh_token",
                    "refresh_token": tokens["refresh_token"],
                    "client_id": client_id,
                },
            )
            assert refreshed.status_code == 200
            new_tokens = refreshed.json()
            assert new_tokens["access_token"] != tokens["access_token"]
            stale = await client.post(
                "/token",
                data={
                    "grant_type": "refresh_token",
                    "refresh_token": tokens["refresh_token"],
                    "client_id": client_id,
                },
            )
            assert stale.status_code == 400

            # 10. Revocation kills the new pair; the MCP endpoint is locked again.
            # Note: the SDK's RevocationRequest declares client_secret as
            # required-nullable, so public clients must send an empty value.
            revoked = await client.post(
                "/revoke",
                data={
                    "token": new_tokens["access_token"],
                    "client_id": client_id,
                    "client_secret": "",
                },
            )
            assert revoked.status_code == 200
            locked = await client.post(
                "/mcp",
                json=init_payload,
                headers={
                    "Accept": "application/json, text/event-stream",
                    "Authorization": f"Bearer {new_tokens['access_token']}",
                },
            )
            assert locked.status_code == 401


async def test_oauth_mode_registers_no_manual_auth_tools(oauth_app):
    server, _, _, _ = oauth_app
    names = {tool.name for tool in await server.list_tools()}
    assert "mealie_login" not in names
    assert "mealie_auth_status" not in names
    assert len(names) == 62


async def test_second_authorize_while_login_pending_is_rejected(oauth_app):
    server, app, _, _ = oauth_app
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url=ISSUER, follow_redirects=False
        ) as client:
            registration = await client.post(
                "/register",
                json={
                    "redirect_uris": [CLIENT_REDIRECT],
                    "token_endpoint_auth_method": "none",
                },
            )
            client_id = registration.json()["client_id"]
            params = {
                "response_type": "code",
                "client_id": client_id,
                "redirect_uri": CLIENT_REDIRECT,
                "code_challenge": CHALLENGE,
                "code_challenge_method": "S256",
                "state": "state-1",
            }
            first = await client.get("/authorize", params=params)
            assert first.status_code == 302
            second = await client.get(
                "/authorize", params={**params, "state": "state-2"}
            )
            # Error is redirected back to the client with state preserved.
            assert second.status_code == 302
            query = parse_qs(urlparse(second.headers["Location"]).query)
            assert query["error"] == ["temporarily_unavailable"]
            assert query["state"] == ["state-2"]

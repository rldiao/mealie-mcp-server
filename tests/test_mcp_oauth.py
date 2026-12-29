"""Phase 2: MealieOAuthProvider unit tests and OIDC post-login redirect.

Upstream Mealie/IdP traffic is mocked with httpx.MockTransport; only the
loopback callback listener uses a real local socket.
"""

import time
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from mcp.server.auth.provider import (
    AuthorizationParams,
    AuthorizeError,
    TokenError,
)
from mcp.shared.auth import OAuthClientInformationFull
from pydantic import AnyUrl

from mealie.auth import AuthError
from mealie.mcp_oauth import MealieOAuthProvider
from mealie.oidc import OidcSessionAuth, OidcSettings, code_challenge_s256

NATIVE_CONFIG = {
    "authorization_endpoint": "https://idp.invalid/authorize",
    "client_id": "mealie",
    "scope": "openid email profile",
}
CLIENT_REDIRECT = "http://127.0.0.1:9999/callback"
VERIFIER = "test-verifier-that-is-long-enough-for-pkce-123456789"
CHALLENGE = code_challenge_s256(VERIFIER)


def _client():
    return OAuthClientInformationFull(
        client_id="client-1",
        redirect_uris=[AnyUrl(CLIENT_REDIRECT)],
        token_endpoint_auth_method="none",
    )


def _params(state="state-123"):
    return AuthorizationParams(
        state=state,
        scopes=["mcp"],
        code_challenge=CHALLENGE,
        redirect_uri=AnyUrl(CLIENT_REDIRECT),
        redirect_uri_provided_explicitly=True,
        resource=None,
    )


@pytest.fixture
def provider_factory():
    providers = []

    def make(respond, *, oidc_settings=None, **kwargs):
        http = httpx.Client(
            base_url="http://mealie.invalid", transport=httpx.MockTransport(respond)
        )
        oidc = OidcSessionAuth(
            "http://mealie.invalid",
            oidc_settings or OidcSettings(),
            http_client=http,
        )
        provider = MealieOAuthProvider(oidc, **kwargs)
        providers.append((provider, oidc, http))
        return provider

    yield make
    for provider, oidc, http in providers:
        oidc.close()
        http.close()


def _config_then_token(respond_token):
    def respond(request):
        if request.url.path == "/api/auth/oauth/native/config":
            return httpx.Response(200, json=NATIVE_CONFIG, request=request)
        return respond_token(request)

    return respond


def _ok_token(request):
    return httpx.Response(200, json={"access_token": "mealie-token-1"}, request=request)


async def _start_authorize(provider, state="state-123"):
    await provider.register_client(_client())
    url = await provider.authorize(_client(), _params(state=state))
    return url, parse_qs(urlparse(url).query)


def _finish_upstream_login(oidc, upstream_params, *, code="upstream-code-1"):
    """Drive the loopback callback like Authelia's redirect would."""
    return httpx.get(
        upstream_params["redirect_uri"][0],
        params={"code": code, "state": upstream_params["state"][0]},
        follow_redirects=False,
    )


# -- client registry ----------------------------------------------------------


async def test_register_and_get_client(provider_factory):
    provider = provider_factory(_config_then_token(_ok_token))
    await provider.register_client(_client())
    loaded = await provider.get_client("client-1")
    assert loaded is not None
    assert loaded.client_id == "client-1"
    assert await provider.get_client("unknown") is None


async def test_client_registry_survives_restart(provider_factory, tmp_path):
    """A new provider instance on the same store file must know the client.

    This is the fix for 'Client ID not found' after a server restart while
    VS Code keeps using its stored client_id.
    """
    store = str(tmp_path / "oauth-clients.json")
    respond = _config_then_token(_ok_token)
    first = provider_factory(respond, client_store_path=store)
    await first.register_client(_client())

    restarted = provider_factory(respond, client_store_path=store)
    loaded = await restarted.get_client("client-1")
    assert loaded is not None
    assert loaded.client_id == "client-1"
    assert str(loaded.redirect_uris[0]) == CLIENT_REDIRECT


# -- authorize / pending grants ------------------------------------------------


async def test_authorize_redirects_to_upstream_idp(provider_factory):
    provider = provider_factory(_config_then_token(_ok_token))
    url, params = await _start_authorize(provider)
    assert url.startswith("https://idp.invalid/authorize?")
    assert params["client_id"] == ["mealie"]
    assert params["code_challenge_method"] == ["S256"]
    assert params["redirect_uri"][0].endswith("/auth/callback")


async def test_authorize_rejects_second_pending_login(provider_factory):
    provider = provider_factory(_config_then_token(_ok_token))
    await _start_authorize(provider)
    with pytest.raises(AuthorizeError) as error:
        await provider.authorize(_client(), _params(state="other"))
    assert error.value.error == "temporarily_unavailable"


async def test_authorize_recovers_after_upstream_timeout(provider_factory):
    provider = provider_factory(_config_then_token(_ok_token))
    oidc = provider._oidc
    await _start_authorize(provider)
    # Simulate an abandoned login whose timeout has elapsed.
    with oidc._lock:
        oidc._pending_since = time.time() - 10000
    assert oidc.login_in_progress() is False
    url, _ = await _start_authorize(provider, state="second")
    assert url.startswith("https://idp.invalid/authorize?")


async def test_authorize_maps_upstream_config_error(provider_factory):
    def respond(request):
        return httpx.Response(404, request=request)

    provider = provider_factory(respond)
    await provider.register_client(_client())
    with pytest.raises(AuthorizeError) as error:
        await provider.authorize(_client(), _params())
    assert error.value.error == "server_error"
    assert "v3.29.0" in error.value.error_description


# -- callback redirect and code exchange ---------------------------------------


async def test_successful_login_redirects_back_with_code(provider_factory):
    provider = provider_factory(_config_then_token(_ok_token))
    oidc = provider._oidc
    _, upstream_params = await _start_authorize(provider)
    response = _finish_upstream_login(oidc, upstream_params)
    assert response.status_code == 302
    location = response.headers["Location"]
    assert location.startswith(CLIENT_REDIRECT)
    query = parse_qs(urlparse(location).query)
    assert query["state"] == ["state-123"]
    code = query["code"][0]

    stored = await provider.load_authorization_code(_client(), code)
    assert stored is not None
    assert stored.client_id == "client-1"
    assert stored.code_challenge == CHALLENGE
    assert stored.redirect_uri == AnyUrl(CLIENT_REDIRECT)
    assert oidc.status()["status"] == "authenticated"


async def test_failed_login_redirects_with_oauth_error(provider_factory):
    def failing_token(request):
        return httpx.Response(500, request=request)

    provider = provider_factory(_config_then_token(failing_token))
    oidc = provider._oidc
    _, upstream_params = await _start_authorize(provider)
    response = _finish_upstream_login(oidc, upstream_params)
    assert response.status_code == 302
    query = parse_qs(urlparse(response.headers["Location"]).query)
    assert query["error"] == ["access_denied"]
    assert query["state"] == ["state-123"]
    assert oidc.status()["has_token"] is False


async def test_exchange_issues_tokens_and_code_is_single_use(provider_factory):
    provider = provider_factory(_config_then_token(_ok_token))
    oidc = provider._oidc
    _, upstream_params = await _start_authorize(provider)
    location = _finish_upstream_login(oidc, upstream_params).headers["Location"]
    code = parse_qs(urlparse(location).query)["code"][0]

    stored = await provider.load_authorization_code(_client(), code)
    token = await provider.exchange_authorization_code(_client(), stored)
    assert token.access_token
    assert token.refresh_token
    assert token.token_type == "Bearer"
    assert token.expires_in == 3600
    assert token.scope == "mcp"

    # Single-use: the code is gone after a successful exchange.
    assert await provider.load_authorization_code(_client(), code) is None
    with pytest.raises(TokenError):
        await provider.exchange_authorization_code(_client(), stored)

    access = await provider.load_access_token(token.access_token)
    assert access is not None
    assert access.client_id == "client-1"
    assert access.scopes == ["mcp"]


async def test_access_token_expiry(provider_factory):
    provider = provider_factory(_config_then_token(_ok_token))
    oidc = provider._oidc
    _, upstream_params = await _start_authorize(provider)
    location = _finish_upstream_login(oidc, upstream_params).headers["Location"]
    code = parse_qs(urlparse(location).query)["code"][0]
    stored = await provider.load_authorization_code(_client(), code)
    token = await provider.exchange_authorization_code(_client(), stored)

    grant_id = provider._access_index[token.access_token]
    provider._grants[grant_id].access_expires_at = 0
    assert await provider.load_access_token(token.access_token) is None
    assert await provider.load_access_token("not-a-token") is None


async def test_refresh_token_rotation(provider_factory):
    provider = provider_factory(_config_then_token(_ok_token))
    oidc = provider._oidc
    _, upstream_params = await _start_authorize(provider)
    location = _finish_upstream_login(oidc, upstream_params).headers["Location"]
    code = parse_qs(urlparse(location).query)["code"][0]
    stored = await provider.load_authorization_code(_client(), code)
    first = await provider.exchange_authorization_code(_client(), stored)

    refresh = await provider.load_refresh_token(_client(), first.refresh_token)
    assert refresh is not None
    second = await provider.exchange_refresh_token(_client(), refresh, ["mcp"])
    assert second.access_token != first.access_token
    assert second.refresh_token != first.refresh_token

    # Rotation invalidated the old pair.
    assert await provider.load_refresh_token(_client(), first.refresh_token) is None
    assert await provider.load_access_token(first.access_token) is None
    assert await provider.load_access_token(second.access_token) is not None


async def test_revoke_token_removes_whole_grant(provider_factory):
    provider = provider_factory(_config_then_token(_ok_token))
    oidc = provider._oidc
    _, upstream_params = await _start_authorize(provider)
    location = _finish_upstream_login(oidc, upstream_params).headers["Location"]
    code = parse_qs(urlparse(location).query)["code"][0]
    stored = await provider.load_authorization_code(_client(), code)
    token = await provider.exchange_authorization_code(_client(), stored)

    access = await provider.load_access_token(token.access_token)
    await provider.revoke_token(access)
    assert await provider.load_access_token(token.access_token) is None
    assert await provider.load_refresh_token(_client(), token.refresh_token) is None
    # Revoking an unknown token is a no-op.
    await provider.revoke_token(access)


# -- OIDC pending-login guard and default callback behavior ---------------------


def test_authorization_url_rejects_concurrent_login(provider_factory):
    provider = provider_factory(_config_then_token(_ok_token))
    oidc = provider._oidc
    oidc.authorization_url()
    assert oidc.login_in_progress() is True
    with pytest.raises(AuthError, match="already in progress"):
        oidc.authorization_url()


def test_callback_without_hook_keeps_text_response(provider_factory):
    # Phase 1 behavior: no post-login handler registered.
    http = httpx.Client(
        base_url="http://mealie.invalid",
        transport=httpx.MockTransport(_config_then_token(_ok_token)),
    )
    oidc = OidcSessionAuth("http://mealie.invalid", http_client=http)
    try:
        url = oidc.authorization_url()
        params = parse_qs(urlparse(url).query)
        response = httpx.get(
            params["redirect_uri"][0],
            params={"code": "c", "state": params["state"][0]},
            follow_redirects=False,
        )
        assert response.status_code == 200
        assert "Login successful" in response.text
    finally:
        oidc.close()
        http.close()


def test_secrets_not_in_provider_repr_or_logs(provider_factory, caplog):
    import logging

    provider = provider_factory(_config_then_token(_ok_token))
    with caplog.at_level(logging.DEBUG):
        assert "mealie-token-1" not in repr(provider)
        assert "mealie-token-1" not in caplog.text

"""OIDC session auth: PKCE, native config discovery, callback, exchange, refresh.

All Mealie/IdP traffic goes through httpx.MockTransport; only the loopback
callback listener uses a real local socket. No external network access.
"""

import logging
from urllib.parse import parse_qs, urlparse

import httpx
import pytest

from mealie.auth import AuthError, AuthRequiredError, StaticKeyAuth
from mealie.client import MealieApiError, MealieClient
from mealie.oidc import (
    OidcSessionAuth,
    OidcSettings,
    code_challenge_s256,
    generate_code_verifier,
)

NATIVE_CONFIG = {
    "authorization_endpoint": "https://idp.invalid/authorize",
    "client_id": "mealie",
    "scope": "openid email profile",
}


def _config_response(request: httpx.Request) -> httpx.Response:
    return httpx.Response(200, json=NATIVE_CONFIG, request=request)


@pytest.fixture
def provider_factory():
    """Build OidcSessionAuth with a mocked Mealie HTTP layer; clean up listeners."""
    providers = []

    def make(respond, settings=None, **kwargs):
        http = httpx.Client(
            base_url="http://mealie.invalid", transport=httpx.MockTransport(respond)
        )
        provider = OidcSessionAuth(
            "http://mealie.invalid",
            settings or OidcSettings(),
            http_client=http,
            **kwargs,
        )
        providers.append((provider, http))
        return provider

    yield make
    for provider, http in providers:
        provider.close()
        http.close()


def _start_login(provider: OidcSessionAuth):
    """Return (authorize query params, redirect_uri) for a started login."""
    url = provider.authorization_url()
    parsed = urlparse(url)
    params = parse_qs(parsed.query)
    return params, params["redirect_uri"][0]


def _finish_login(provider: OidcSessionAuth, params, code="auth-code-1", state=None):
    redirect_uri = params["redirect_uri"][0]
    return httpx.get(
        redirect_uri,
        params={"code": code, "state": state or params["state"][0]},
    )


# -- PKCE -------------------------------------------------------------------


def test_pkce_matches_rfc7636_test_vector():
    verifier = "dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk"
    assert code_challenge_s256(verifier) == "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM"


def test_code_verifier_format():
    verifier = generate_code_verifier()
    assert 43 <= len(verifier) <= 128
    assert all(c.isalnum() or c in "-._~" for c in verifier)
    assert generate_code_verifier() != verifier


# -- discovery and authorize URL ---------------------------------------------


def test_authorization_url_uses_native_config(provider_factory):
    provider = provider_factory(_config_response)
    params, redirect_uri = _start_login(provider)
    assert params["response_type"] == ["code"]
    assert params["client_id"] == ["mealie"]
    assert params["scope"] == ["openid email profile"]
    assert params["code_challenge_method"] == ["S256"]
    assert params["code_challenge"][0]
    assert params["state"][0] and params["nonce"][0]
    assert redirect_uri.startswith("http://127.0.0.1:")
    assert redirect_uri.endswith("/auth/callback")
    # The challenge must match the verifier Mealie will receive later.
    assert params["code_challenge"][0] == code_challenge_s256(provider._verifier)


def test_authorization_url_env_overrides(provider_factory):
    provider = provider_factory(
        _config_response,
        settings=OidcSettings(
            authorization_endpoint="https://other.invalid/auth",
            client_id="other-client",
            scope="openid",
        ),
    )
    url = provider.authorization_url()
    assert url.startswith("https://other.invalid/auth?")
    params = parse_qs(urlparse(url).query)
    assert params["client_id"] == ["other-client"]
    assert params["scope"] == ["openid"]


def test_native_config_404_raises_versioned_error(provider_factory):
    def respond(request):
        return httpx.Response(404, request=request)

    provider = provider_factory(respond)
    with pytest.raises(AuthError, match="v3.29.0"):
        provider.authorization_url()


def test_native_config_invalid_payload_raises(provider_factory):
    def respond(request):
        return httpx.Response(200, json={"unexpected": True}, request=request)

    provider = provider_factory(respond)
    with pytest.raises(AuthError, match="invalid native OIDC config"):
        provider.authorization_url()


# -- callback and exchange ----------------------------------------------------


def test_callback_exchanges_code_and_stores_token(provider_factory):
    requests = []

    def respond(request):
        requests.append(request)
        if request.url.path == "/api/auth/oauth/native/config":
            return _config_response(request)
        assert request.url.path == "/api/auth/oauth/native/token"
        assert request.method == "POST"
        return httpx.Response(200, json={"access_token": "token-123"}, request=request)

    provider = provider_factory(respond)
    params, _ = _start_login(provider)
    response = _finish_login(provider, params)
    assert response.status_code == 200

    exchange = requests[-1]
    import json as jsonlib

    payload = jsonlib.loads(exchange.content)
    assert payload["code"] == "auth-code-1"
    assert payload["code_verifier"] == provider._verifier
    assert payload["redirect_uri"] == params["redirect_uri"][0]
    assert payload["nonce"] == params["nonce"][0]

    assert provider.status() == {
        "status": "authenticated",
        "detail": "",
        "has_token": True,
    }
    headers = httpx.Headers()
    provider.apply_headers(headers)
    assert headers["Authorization"] == "Bearer token-123"


def test_callback_rejects_state_mismatch(provider_factory):
    def respond(request):
        if request.url.path == "/api/auth/oauth/native/config":
            return _config_response(request)
        raise AssertionError("exchange must not happen on state mismatch")

    provider = provider_factory(respond)
    params, _ = _start_login(provider)
    response = _finish_login(provider, params, state="forged-state")
    assert response.status_code == 400
    assert provider.status()["has_token"] is False
    assert provider.status()["status"] == "pending"


def test_callback_unknown_path_is_404(provider_factory):
    provider = provider_factory(_config_response)
    params, redirect_uri = _start_login(provider)
    response = httpx.get(redirect_uri.replace("/auth/callback", "/other"))
    assert response.status_code == 404


def test_exchange_404_marks_error_without_token(provider_factory):
    def respond(request):
        if request.url.path == "/api/auth/oauth/native/config":
            return _config_response(request)
        return httpx.Response(404, request=request)

    provider = provider_factory(respond)
    params, _ = _start_login(provider)
    response = _finish_login(provider, params)
    assert response.status_code == 502
    status = provider.status()
    assert status["status"] == "error"
    assert status["has_token"] is False


def test_exchange_without_access_token_marks_error(provider_factory):
    def respond(request):
        if request.url.path == "/api/auth/oauth/native/config":
            return _config_response(request)
        return httpx.Response(200, json={"token_type": "Bearer"}, request=request)

    provider = provider_factory(respond)
    params, _ = _start_login(provider)
    response = _finish_login(provider, params)
    assert response.status_code == 502
    assert provider.status()["status"] == "error"


# -- headers without token ----------------------------------------------------


def test_apply_headers_without_token_raises(provider_factory):
    provider = provider_factory(_config_response)
    with pytest.raises(AuthRequiredError, match="mealie_login"):
        provider.apply_headers(httpx.Headers())


# -- refresh ------------------------------------------------------------------


def _logged_in_provider(provider_factory, refresh_respond):
    def respond(request):
        if request.url.path == "/api/auth/oauth/native/config":
            return _config_response(request)
        if request.url.path == "/api/auth/oauth/native/token":
            return httpx.Response(200, json={"access_token": "old-token"}, request=request)
        return refresh_respond(request)

    provider = provider_factory(respond)
    params, _ = _start_login(provider)
    assert _finish_login(provider, params).status_code == 200
    return provider


def test_refresh_post_rotates_token(provider_factory):
    def refresh(request):
        assert request.method == "POST"
        assert request.url.path == "/api/auth/refresh"
        assert request.headers["Authorization"] == "Bearer old-token"
        return httpx.Response(200, json={"access_token": "new-token"}, request=request)

    provider = _logged_in_provider(provider_factory, refresh)
    assert provider.handle_unauthorized() is True
    headers = httpx.Headers()
    provider.apply_headers(headers)
    assert headers["Authorization"] == "Bearer new-token"


def test_refresh_get_fallback_for_older_mealie(provider_factory):
    methods = []

    def refresh(request):
        methods.append(request.method)
        if request.method == "POST":
            return httpx.Response(405, request=request)
        return httpx.Response(200, json={"access_token": "new-token"}, request=request)

    provider = _logged_in_provider(provider_factory, refresh)
    assert provider.handle_unauthorized() is True
    assert methods == ["POST", "GET"]


def test_refresh_failure_expires_session(provider_factory):
    def refresh(request):
        return httpx.Response(401, request=request)

    provider = _logged_in_provider(provider_factory, refresh)
    assert provider.handle_unauthorized() is False
    status = provider.status()
    assert status["status"] == "expired"
    assert status["has_token"] is False
    with pytest.raises(AuthRequiredError):
        provider.apply_headers(httpx.Headers())


def test_interactive_login_timeout(provider_factory, monkeypatch):
    monkeypatch.setattr("webbrowser.open", lambda url: True)
    provider = provider_factory(
        _config_response, settings=OidcSettings(login_timeout=1)
    )
    with pytest.raises(AuthError, match="timed out"):
        provider.interactive_login()


def test_ensure_login_skips_browser_when_token_present(provider_factory, monkeypatch):
    opened = []
    monkeypatch.setattr("webbrowser.open", lambda url: opened.append(url))
    provider = _logged_in_provider(provider_factory, lambda request: httpx.Response(500))
    provider.ensure_login()
    assert opened == []


# -- client 401 retry ----------------------------------------------------------


class _RotatingAuth:
    def __init__(self):
        self.token = "old-token"
        self.recoveries = 0

    def apply_headers(self, headers):
        headers["Authorization"] = f"Bearer {self.token}"

    def handle_unauthorized(self):
        self.recoveries += 1
        self.token = "new-token"
        return True


@pytest.fixture
def client_factory(monkeypatch):
    def make(respond):
        requests = []

        def recording(request):
            requests.append(request)
            return respond(request)

        http_client = httpx.Client(
            base_url="https://private-host.invalid",
            transport=httpx.MockTransport(recording),
        )
        monkeypatch.setattr("mealie.client.httpx.Client", lambda **kwargs: http_client)
        return http_client, requests

    return make


def _health(respond):
    def wrapped(request):
        if request.url.path == "/api/app/about":
            return httpx.Response(200, json={}, request=request)
        if request.url.path == "/api/users/self":
            return httpx.Response(200, json={"admin": False}, request=request)
        return respond(request)

    return wrapped


def test_client_retries_once_after_successful_recovery(client_factory):
    auth = _RotatingAuth()
    recipe_calls = []

    def respond(request):
        recipe_calls.append(request)
        if len(recipe_calls) == 1:
            return httpx.Response(401, request=request)
        return httpx.Response(200, json={"items": []}, request=request)

    http_client, requests = client_factory(_health(respond))
    client = MealieClient("https://private-host.invalid", auth)
    try:
        result = client._handle_request("GET", "/api/recipes")
        assert result == {"items": []}
        assert auth.recoveries == 1
        assert len(recipe_calls) == 2
        assert recipe_calls[0].headers["Authorization"] == "Bearer old-token"
        assert recipe_calls[1].headers["Authorization"] == "Bearer new-token"
    finally:
        client.close()
        http_client.close()


def test_client_does_not_retry_with_static_key(client_factory):
    calls = []

    def respond(request):
        calls.append(request)
        return httpx.Response(401, request=request)

    http_client, _ = client_factory(_health(respond))
    client = MealieClient(
        "https://private-host.invalid", StaticKeyAuth("synthetic-key")
    )
    try:
        with pytest.raises(MealieApiError) as error:
            client._handle_request("GET", "/api/recipes")
        assert error.value.status_code == 401
        assert len(calls) == 1
    finally:
        client.close()
        http_client.close()


def test_client_defers_health_check_when_login_pending(client_factory):
    def respond(request):
        raise AssertionError("no request may run before the OIDC login")

    http_client, requests = client_factory(respond)

    class _PendingAuth:
        def apply_headers(self, headers):
            raise AuthRequiredError("login pending")

        def handle_unauthorized(self):
            return False

    client = MealieClient("https://private-host.invalid", _PendingAuth())
    try:
        assert requests == []
    finally:
        client.close()
        http_client.close()


# -- secret hygiene -------------------------------------------------------------


def test_secrets_never_appear_in_logs_or_repr(provider_factory, caplog):
    def respond(request):
        if request.url.path == "/api/auth/oauth/native/config":
            return _config_response(request)
        return httpx.Response(200, json={"access_token": "super-secret-token"}, request=request)

    provider = provider_factory(respond)
    with caplog.at_level(logging.DEBUG):
        params, _ = _start_login(provider)
        _finish_login(provider, params)
        provider.handle_unauthorized()
    assert "super-secret-token" not in caplog.text
    assert params["state"][0] not in caplog.text
    assert provider._verifier not in caplog.text
    assert "super-secret-token" not in repr(provider)
    assert "super-secret-token" not in str(provider.status())

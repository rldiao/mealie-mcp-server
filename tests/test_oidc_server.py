"""Server configuration and wiring for MEALIE_AUTH_MODE=oidc."""

import pytest

from mealie.auth import StaticKeyAuth
from mealie.oidc import OidcSessionAuth
from server import ServerConfig, _build_auth_provider, create_server

ENV_NAMES = (
    "MEALIE_BASE_URL",
    "MEALIE_API_KEY",
    "MEALIE_AUTH_MODE",
    "MEALIE_OIDC_REDIRECT_URI",
    "MEALIE_OIDC_CALLBACK_HOST",
    "MEALIE_OIDC_CALLBACK_PORT",
    "MEALIE_OIDC_LOGIN_TIMEOUT",
    "MEALIE_OIDC_AUTHORIZATION_ENDPOINT",
    "MEALIE_OIDC_CLIENT_ID",
    "MEALIE_OIDC_SCOPE",
    "MCP_TRANSPORT",
    "MCP_OAUTH_ENABLED",
    "MCP_OAUTH_ISSUER",
    "MCP_OAUTH_ACCESS_TOKEN_TTL",
    "MCP_OAUTH_SCOPES",
    "MCP_OAUTH_CLIENT_STORE",
)


@pytest.fixture
def clean_env(monkeypatch):
    monkeypatch.setattr("server.load_dotenv", lambda: None)
    for name in ENV_NAMES:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("MEALIE_BASE_URL", "http://mealie.invalid")
    return monkeypatch


def test_oidc_mode_needs_no_api_key(clean_env):
    clean_env.setenv("MEALIE_AUTH_MODE", "oidc")
    config = ServerConfig.from_environment()
    assert config.auth_mode == "oidc"
    assert config.api_key is None
    assert config.oidc_callback_port == 0
    assert config.oidc_login_timeout == 300


def test_api_key_mode_still_requires_key(clean_env):
    with pytest.raises(ValueError, match="MEALIE_API_KEY"):
        ServerConfig.from_environment()


def test_invalid_auth_mode_rejected(clean_env):
    clean_env.setenv("MEALIE_AUTH_MODE", "browser")
    with pytest.raises(ValueError, match="MEALIE_AUTH_MODE"):
        ServerConfig.from_environment()


def test_invalid_oidc_callback_port_rejected(clean_env):
    clean_env.setenv("MEALIE_AUTH_MODE", "oidc")
    clean_env.setenv("MEALIE_OIDC_CALLBACK_PORT", "not-a-port")
    with pytest.raises(ValueError, match="MEALIE_OIDC_CALLBACK_PORT"):
        ServerConfig.from_environment()


def test_invalid_oidc_login_timeout_rejected(clean_env):
    clean_env.setenv("MEALIE_AUTH_MODE", "oidc")
    clean_env.setenv("MEALIE_OIDC_LOGIN_TIMEOUT", "0")
    with pytest.raises(ValueError, match="MEALIE_OIDC_LOGIN_TIMEOUT"):
        ServerConfig.from_environment()


def test_oidc_env_values_are_parsed(clean_env):
    clean_env.setenv("MEALIE_AUTH_MODE", "oidc")
    clean_env.setenv("MEALIE_OIDC_REDIRECT_URI", "https://mcp.invalid/auth/callback")
    clean_env.setenv("MEALIE_OIDC_CALLBACK_HOST", "0.0.0.0")
    clean_env.setenv("MEALIE_OIDC_CALLBACK_PORT", "8766")
    clean_env.setenv("MEALIE_OIDC_LOGIN_TIMEOUT", "60")
    clean_env.setenv("MEALIE_OIDC_CLIENT_ID", "custom-client")
    config = ServerConfig.from_environment()
    assert config.oidc_redirect_uri == "https://mcp.invalid/auth/callback"
    assert config.oidc_callback_host == "0.0.0.0"
    assert config.oidc_callback_port == 8766
    assert config.oidc_login_timeout == 60
    assert config.oidc_client_id == "custom-client"


def test_build_auth_provider_selects_mode(clean_env):
    oidc = _build_auth_provider(
        ServerConfig(base_url="http://mealie.invalid", auth_mode="oidc")
    )
    try:
        assert isinstance(oidc, OidcSessionAuth)
    finally:
        oidc.close()
    static = _build_auth_provider(
        ServerConfig(base_url="http://mealie.invalid", api_key="k")
    )
    assert isinstance(static, StaticKeyAuth)


def test_build_auth_provider_api_key_mode_without_key_fails():
    with pytest.raises(ValueError, match="MEALIE_API_KEY"):
        _build_auth_provider(ServerConfig(base_url="http://mealie.invalid"))


def test_stateless_http_disabled_only_for_oidc():
    oidc_server = create_server(
        ServerConfig(
            base_url="http://mealie.invalid",
            auth_mode="oidc",
            transport="streamable-http",
        )
    )
    assert oidc_server.settings.stateless_http is True  # constructor default
    oidc_server._apply_auth_transport_settings()
    assert oidc_server.settings.stateless_http is False

    key_server = create_server(
        ServerConfig(base_url="http://mealie.invalid", api_key="k")
    )
    key_server._apply_auth_transport_settings()
    assert key_server.settings.stateless_http is True


async def test_auth_tools_registered_only_in_oidc_mode():
    oidc_server = create_server(
        ServerConfig(base_url="http://mealie.invalid", auth_mode="oidc")
    )
    oidc_names = {tool.name for tool in await oidc_server.list_tools()}
    assert {"mealie_login", "mealie_auth_status"} <= oidc_names

    key_server = create_server(
        ServerConfig(base_url="http://mealie.invalid", api_key="k")
    )
    key_names = {tool.name for tool in await key_server.list_tools()}
    assert "mealie_login" not in key_names
    assert "mealie_auth_status" not in key_names
    assert len(key_names) == 62  # unchanged default inventory


def test_importing_server_module_reads_no_configuration(clean_env):
    clean_env.delenv("MEALIE_BASE_URL")
    # create_server() without config must not touch the environment.
    discovered = create_server()
    assert discovered is not None


# -- MCP-OAuth configuration ---------------------------------------------------


def _enable_oauth(clean_env):
    clean_env.setenv("MEALIE_AUTH_MODE", "oidc")
    clean_env.setenv("MCP_TRANSPORT", "streamable-http")
    clean_env.setenv("MCP_OAUTH_ENABLED", "true")
    clean_env.setenv("MCP_OAUTH_ISSUER", "https://mcp.invalid")


def test_oauth_config_parsed(clean_env):
    _enable_oauth(clean_env)
    clean_env.setenv("MCP_OAUTH_ACCESS_TOKEN_TTL", "600")
    clean_env.setenv("MCP_OAUTH_SCOPES", "mcp read")
    config = ServerConfig.from_environment()
    assert config.mcp_oauth_enabled is True
    assert config.mcp_oauth_issuer == "https://mcp.invalid"
    assert config.mcp_oauth_access_token_ttl == 600
    assert config.mcp_oauth_scopes == "mcp read"


def test_oauth_defaults_disabled(clean_env):
    clean_env.setenv("MEALIE_API_KEY", "k")
    config = ServerConfig.from_environment()
    assert config.mcp_oauth_enabled is False
    assert config.mcp_oauth_access_token_ttl == 3600


def test_oauth_requires_oidc_mode(clean_env):
    clean_env.setenv("MCP_OAUTH_ENABLED", "true")
    clean_env.setenv("MCP_OAUTH_ISSUER", "https://mcp.invalid")
    clean_env.setenv("MEALIE_API_KEY", "k")
    with pytest.raises(ValueError, match="MEALIE_AUTH_MODE=oidc"):
        ServerConfig.from_environment()


def test_oauth_requires_http_transport(clean_env):
    _enable_oauth(clean_env)
    clean_env.setenv("MCP_TRANSPORT", "stdio")
    with pytest.raises(ValueError, match="HTTP transport"):
        ServerConfig.from_environment()


def test_oauth_requires_issuer(clean_env):
    _enable_oauth(clean_env)
    clean_env.delenv("MCP_OAUTH_ISSUER")
    with pytest.raises(ValueError, match="MCP_OAUTH_ISSUER"):
        ServerConfig.from_environment()


def test_oauth_rejects_invalid_ttl(clean_env):
    _enable_oauth(clean_env)
    clean_env.setenv("MCP_OAUTH_ACCESS_TOKEN_TTL", "0")
    with pytest.raises(ValueError, match="MCP_OAUTH_ACCESS_TOKEN_TTL"):
        ServerConfig.from_environment()


def test_oauth_rejects_invalid_enabled_flag(clean_env):
    clean_env.setenv("MEALIE_API_KEY", "k")
    clean_env.setenv("MCP_OAUTH_ENABLED", "yes")
    with pytest.raises(ValueError, match="MCP_OAUTH_ENABLED"):
        ServerConfig.from_environment()


def test_oauth_client_store_env(clean_env):
    _enable_oauth(clean_env)
    clean_env.setenv("MCP_OAUTH_CLIENT_STORE", "/tmp/mealie-test-clients.json")
    config = ServerConfig.from_environment()
    assert config.mcp_oauth_client_store == "/tmp/mealie-test-clients.json"

# OIDC Session Auth (Design / Implementation Plan)

Status: **implementiert auf Branch `feat/oidc-session-auth`** (v2-Plan validiert,
Umsetzung mit den unten genannten, gegen die Live-Instanz verifizierten
Abweichungen). 761 Bestands- + 32 neue Tests grün, `ruff check` sauber.

## Implementation notes (Abweichungen vom v2-Plan, gegen https://mealie.example.com verifiziert)

- **Discovery:** statt IdP-Issuer-Discovery nutzt der Server Mealie's
  `GET /api/auth/oauth/native/config` (liefert `authorization_endpoint`,
  `client_id`, `scope`). Env-Overrides bleiben als
  `MEALIE_OIDC_AUTHORIZATION_ENDPOINT` / `MEALIE_OIDC_CLIENT_ID` / `MEALIE_OIDC_SCOPE`.
  `MEALIE_OIDC_ISSUER` entfällt.
- **Exchange-Body:** `{code, code_verifier, redirect_uri, nonce?}` als JSON —
  **ohne** `client_id`/`client_secret` (Schema `NativeOIDCTokenRequest` der
  Instanz). Ein Client-Secret ist daher nicht nötig.
- **Refresh:** nightly erwartet `POST /api/auth/refresh`; Implementation nutzt
  POST mit GET-Fallback (405) für ältere Versionen.
- **Health-Check:** bei pending OIDC-Login (HTTP-Modus) wird der Health-Check
  bis zum Login deferred (`AuthRequiredError` in `MealieClient.__init__`);
  im api_key-Modus bleibt das Fail-Fast-Verhalten unverändert.
- **Dateien:** `src/mealie/auth.py`, `src/mealie/oidc.py`,
  `src/tools/auth_tools.py` neu; `client.py`, `server.py`,
  `tools/__init__.py`, `.env.template`, `README.md`, `CHANGELOG.md` angepasst;
  `tests/test_client.py` + 5 Upstream-Testdateien auf `StaticKeyAuth`
  migriert; `tests/test_oidc_auth.py` (21 Tests) und
  `tests/test_oidc_server.py` (11 Tests) neu.

Änderungen gegenüber v1 siehe „Validierungsprotokoll" am Ende.

## Ziel

Neben dem statischen API-Key (`MEALIE_AUTH_MODE=api_key`, Default, rückwärtskompatibel)
soll der Server eine session-basierte Authentifizierung gegen Mealie ermöglichen:

`MEALIE_AUTH_MODE=oidc` — interaktiver Browser-Login am OIDC-Provider des Users mit
PKCE, anschließender Exchange des Authorization Codes gegen ein **Mealie-eigenes
Access-Token** über `POST /api/auth/oauth/native/token`. Refresh über
`GET /api/auth/refresh`.

Motivation: Zentraler Docker-Betrieb (streamable-http) mit ad-hoc Browser-Session des
jeweiligen MCP-Clients (VS Code etc.), analog dem BTP-MCP-Modell.

## Verifizierte Voraussetzungen (Mealie-Seite)

- `POST /api/auth/oauth/native/token` existiert (mealie.io „OpenID Connect"):
  Body `code`, `code_verifier`, `redirect_uri`, `nonce` → Mealie `access_token`.
- Native/public OIDC clients (PKCE ohne Secret) kamen mit **PR #8653, gemerged in
  Mealie v3.29.0**. Setting `OIDC_NATIVE_CONFIDENTIAL` ist per Default `true` —
  für secretless PKCE muss der Mealie-Admin **`OIDC_NATIVE_CONFIDENTIAL=false`**
  setzen. **Mindestvoraussetzung: Mealie ≥ v3.29.0** (sonst 404 → Feature-Detect).
- Der `openapi.json`-Snapshot in diesem Repo ist älter und listet den Endpunkt
  nicht — Payload-Feldnamen/Content-Type (JSON vs. form) vor Implementation gegen
  die Ziel-Meaie-Version verifizieren (bleibt offener Prüfpunkt).
- Provider-Access-Tokens werden an der Mealie-REST-API abgelehnt; nur Mealie-eigene
  Tokens (Session/API-Key) werden akzeptiert. Daher der Exchange.

## Nicht-Ziele (v1)

- Kein RFC-8693-Token-Exchange (bei Mealie weder vorhanden noch geplant).
- Kein persistenter Token-Store (Token nur im Speicher).
- **Kein Pro-User-Token-Mapping in v1** (siehe Validierungsprotokoll, Befund 1):
  v1 = ein Login pro Server-Prozess. Pro-User (session-keyed) ist als Folge-PR
  vorgesehen, weil `_ClientProvider` aktuell genau einen globalen Client hält.

## Architektur

### Auth-Abstraktion (neu: `src/mealie/auth.py`)

```python
class AuthProvider(Protocol):
    def apply_headers(self, headers: httpx.Headers) -> None: ...
    def handle_unauthorized(self) -> bool: ...  # True wenn Retry sinnvoll
```

- `StaticKeyAuth(api_key)` — bisheriges Verhalten, `handle_unauthorized() -> False`.
- `OidcSessionAuth(...)` — hält `access_token` in-memory (dataclass, `repr=False`),
  `handle_unauthorized()`: `GET /api/auth/refresh` mit Bearer → bei 401 Re-Login
  (stdio automatisch; http → strukturierter Fehler mit Login-Hinweis).

### Client (`src/mealie/client.py`)

- `MealieClient(base_url, auth: AuthProvider)` statt `api_key: str`.
  **Test-Migration nötig:** `tests/test_client.py::test_initialization_sets_authentication_and_timeout`
  assertet aktuell den statischen Client-Header (`factory.call_args.kwargs["headers"]`)
  und ruft `MealieClient(url, "synthetic-key")` — muss auf `StaticKeyAuth` +
  dynamischen Header umgestellt werden. `tests/conftest.py::FakeFetcher` überspringt
  `MealieClient.__init__` und ist nicht betroffen.
- `Authorization`-Header wird **pro Request** in `_handle_request` gesetzt.
- `_handle_request` fängt `MealieApiError` mit `status_code == 401` ab →
  `auth.handle_unauthorized()` → genau **ein** Retry.
- Health-Check (`/api/app/about`, `/api/users/self`) bleibt in `__init__`, läuft nach
  dem Login. `MealieFetcher` in `src/mealie/__init__.py` unverändert (MRO).

### OIDC-Flow (`neu: src/mealie/oidc.py`) — nur stdlib + httpx, keine neuen Dependencies

- Discovery: `GET {MEALIE_OIDC_ISSUER}/.well-known/openid-configuration` (gecacht,
  **erst zur Laufzeit**, nie beim Import — AGENTS.md).
- PKCE S256 (RFC 7636) via `secrets`/`hashlib`/`base64`; `state` + `nonce` via
  `secrets.token_urlsafe`.
- Authorize-URL mit `response_type=code`, `client_id`, `redirect_uri`,
  `scope=openid profile email`, `state`, `nonce`, `code_challenge`,
  `code_challenge_method=S256`.
- Callback-Server: `http.server.ThreadingHTTPServer` in Hintergrund-Thread, Pfad
  `/auth/callback`, validiert `state` (Mismatch → 400), liest `code`.
- Exchange: `POST {MEALIE_BASE_URL}/api/auth/oauth/native/token`
  (`{code, code_verifier, redirect_uri, nonce, client_id}`, + `client_secret` falls
  gesetzt). Runtime-Feature-Detect: 404 → klarer Fehler mit Mindestversion v3.29.0.

### Config (`src/server.py`)

| Variable | Pflicht im oidc-Modus | Default |
|---|---|---|
| `MEALIE_AUTH_MODE` | — | `api_key` |
| `MEALIE_OIDC_ISSUER` | ja | — |
| `MEALIE_OIDC_CLIENT_ID` | ja | — |
| `MEALIE_OIDC_CLIENT_SECRET` | nein (public client + PKCE) | — |
| `MEALIE_OIDC_REDIRECT_URI` | nein | `http://127.0.0.1:{callback_port}/auth/callback` |
| `MEALIE_OIDC_CALLBACK_HOST` / `MEALIE_OIDC_CALLBACK_PORT` | nein | `127.0.0.1` / ephemeral |
| `MEALIE_OIDC_LOGIN_TIMEOUT` | nein | `300` s |

Secrets bleiben `field(repr=False)`. Validierung: `api_key` erfordert `MEALIE_API_KEY`;
`oidc` erfordert Issuer + Client-ID.

### Betriebsmodi

- **stdio (lokal):** Login vollautomatisch beim Session-Start — Loopback-Listener +
  `webbrowser.open(authorize_url)`, blockierend bis Callback/Timeout (300 s), dann
  Health-Check. Ein Prozess = ein User, daher ist „ein Login pro Prozess" hier
  automatisch pro User.
- **streamable-http (zentral/Docker):** MCP-Tool `mealie_login` (nur oidc-Modus)
  startet den Flow und retourniert die Authorize-URL; User öffnet sie im Browser;
  IdP redirected auf den Callback des Servers. Abschluss signalisiert sich **asynchron**:
  Client pollt `mealie_auth_status` (zweiter Tool) bis Token vorhanden oder Timeout.
  Tool-Calls ohne gültigen Token → strukturierter Fehler mit Hinweis auf `mealie_login`.
  - Callback im Container: `MEALIE_OIDC_CALLBACK_HOST=0.0.0.0`, Port publishen,
    `MEALIE_OIDC_REDIRECT_URI` auf die von außen erreichbare URL setzen.
    **IdP-Einschränkung:** viele Provider akzeptieren `http://`-Redirect-URIs nur für
    Loopback — für Docker typischerweise HTTPS (Reverse Proxy) nötig; im README
    dokumentieren.
  - **`stateless_http`-Umschaltung zur Laufzeit:** Das Feld hängt am SDK-Settings-
    objekt und wird beim App-Bau gelesen. Da `mcp = create_server()` beim Import ohne
    Config erzeugt wird (AGENTS.md: kein Config-Lesen beim Import), darf die
    Umschaltung **nicht** in `_MealieServer.__init__` happening, sondern in `run()` /
    `streamable_http_app()` / `sse_app()` **vor** dem App-Bau, nachdem
    `ServerConfig.from_environment()` gelaufen ist. Im oidc-Modus:
    `settings.stateless_http = False` (Session-behaftet), sonst bleibt `True`.

### Sicherheit (AGENTS.md verbindlich)

- Token/PKCE-Verifier/state/nonce **nie loggen**; `_log_failure` loggt nur Metadaten;
  neue Fehlermeldungen tokenfrei (Log-Capture-Test).
- `state` gegen CSRF, `nonce` gegen Replay; redirect_uri exakt konfiguriert.
- Callback-Listener-Cleanup beim Shutdown (`close()`).
- TLS: https für Issuer/Redirect, außer explizitem Loopback (`127.0.0.1`).

## Dateien

- `src/mealie/auth.py` (neu): `AuthProvider`, `StaticKeyAuth`, `OidcSessionAuth`
- `src/mealie/oidc.py` (neu): PKCE, Discovery, Callback-Server, Exchange
- `src/mealie/client.py`: AuthProvider statt api_key, dynamischer Header, 401-Retry
- `src/server.py`: Config, Wiring, **Laufzeit**-stateless-Umschaltung, Login-Hook
- `src/tools/auth_tools.py` (neu) + `src/tools/__init__.py`: `mealie_login`,
  `mealie_auth_status` (nur oidc-Modus)
- `tests/test_client.py` (Migration auf StaticKeyAuth/dynamischen Header),
  `tests/test_oidc_auth.py` (neu)
- `.env.template`, `README.md`, `CHANGELOG.md`

## Tests (pytest, ohne externe Netzwerkzugriffe; Stil wie `tests/conftest.py`)

- PKCE gegen RFC-7636-Testvektor; Authorize-URL-Parameter; Discovery-Parsing.
- Callback-Server (localhost): happy path, state mismatch → 400, Timeout.
- Exchange-Request: Methode/URL/Payload; 404 → Feature-Detect-Fehler mit Versionshinweis.
- Client: dynamischer Header, 401 → refresh → ein Retry, refresh-401 → Re-Login/
  strukturierter Fehler; Health-Check nach Login.
- Config-Validierung: Modi, Pflichtfelder, Konflikte.
- Secret-Leak-Test via `caplog`.
- Server: stateless-Umschaltung erst zur Laufzeit (Import bleibt config-frei);
  Tool-Registrierung nur im oidc-Modus.

## Folge-PR (nicht v1): Pro-User-Tokens im HTTP-Modus

`_ClientProvider` hält aktuell **einen globalen Client** für alle MCP-Sessions
(outer Lifespan in `_application_lifespan`). Für Pro-User-Logins im zentralen
Docker-Betrieb nötig: session-keyed Client-Registry (Mapping MCP-Session-ID →
`MealieFetcher` mit eigenem `OidcSessionAuth`), Cleanup bei Session-Ende. Das ist
ein eigenständiger Umbau des Providers und sollte nicht mit dem Auth-Feature
vermischt werden.

## Validierungsprotokoll (v1 → v2)

| # | Befund | Quelle | Korrektur in v2 |
|---|---|---|---|
| 1 | **Gravierend:** Plan behauptete „Token pro MCP-Session im Lifespan" — falsch: `_ClientProvider` hält einen globalen Client über den outer HTTP-Lifespan; SDK-Lifespans nutzen denselben. Pro-Session-Token wäre ohne Provider-Umbau nicht gegeben. | `src/server.py` (`_ClientProvider.acquire`, `_application_lifespan`) | v1 explizit „ein Login pro Prozess"; Pro-User als Folge-PR mit session-keyed Registry |
| 2 | `stateless_http`-Umschaltung in `__init__` würde Config beim Import lesen (Verstoß gegen AGENTS.md) bzw. wirkungslos sein, weil `create_server()` config-los importiert wird. | `src/server.py` (`mcp = create_server()`), AGENTS.md src | Umschaltung in `run()`/`streamable_http_app()` vor App-Bau, nach `from_environment()` |
| 3 | Native-Exchange-Endpunkt existiert erst ab **Mealie v3.29.0** (PR #8653); `OIDC_NATIVE_CONFIDENTIAL` default `true` → Admin muss `false` setzen. Plan nannte keine Mindestversion. | mealie-recipes/mealie PR #8653, Release v3.29.0, mealie.io Doku | Voraussetzung + Feature-Detect mit Versionshinweis |
| 4 | `tests/test_client.py` assertet den statischen Bearer-Header am `httpx.Client` — bricht bei dynamischem Header; im Plan fehlte die Migration. | `tests/test_client.py:43-49` | Expliziter Migrationsschritt |
| 5 | Docker-Callback über plain http wird von vielen IdPs abgelehnt (https nur loopback ausgenommen); asynchroner Login-Abschluss (Poll) war nicht beschrieben. | OIDC-/IdP-Konventionen | README-Hinweis HTTPS/Reverse Proxy; `mealie_auth_status`-Poll-Flow dokumentiert |

Bestätigt (unverändert gültig): Endpunkt `GET /api/auth/refresh` mit Bearer
(`openapi.json`), Health-Check-Pflicht, keine neuen Dependencies nötig
(stdlib + httpx), `FakeFetcher` in `conftest.py` von Signaturänderung unberührt,
PKCE/Discovery mit stdlib umsetzbar.

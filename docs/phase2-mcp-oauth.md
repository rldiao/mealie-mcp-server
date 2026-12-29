# Phase 2: MCP-OAuth (automatischer Browser-Auth-Flow in VS Code)

Status: **implementiert auf `feat/oidc-session-auth`** (Commits ab
`feat: add MCP-OAuth authorization server flow`). 785 Tests grün
(761 Bestand + 24 neu), `ruff check` sauber. Der komplette Flow ist im
Integrationstest gegen die echte FastMCP-ASGI-App nachgewiesen
(`tests/test_mcp_oauth_flow.py`): 401 + `WWW-Authenticate` → Discovery →
DCR → Authorize-Redirect → Callback → Code → Token (PKCE) → Bearer-Zugriff
auf `/mcp` → Refresh-Rotation → Revocation.

## Implementation notes (Abweichungen/Ergänzungen zum Plan)

- **D6 geändert:** `validate_token_resource=False` statt `True`. Begründung:
  Clients ohne RFC-8707-`resource`-Indicator würden sonst ausgeschlossen;
  die Tokens sind opak und werden ausschließlich von diesem Provider
  ausgestellt. `resource` wird weiterhin am Token gespeichert.
- **SDK-Eigenheit Revocation:** `RevocationRequest.client_secret` ist im SDK
  required-nullable; Public Clients müssen ein leeres `client_secret`
  mitschicken, sonst 400 (Handler validiert vor dem Provider-Aufruf).
  Im Integrationstest entsprechend gesendet; als Interop-Punkt für den
  echten VS-Code-Test notiert.
- **Issuer-Validierung:** Das SDK akzeptiert Plain-HTTP nur für
  Loopback-Issuer (`validate_issuer_url`); Produktion braucht HTTPS
  (`MCP_OAUTH_ISSUER`).
- **Pending-Login-Schutz:** statt starrer Blockade gibt es
  `OidcSessionAuth.login_in_progress()` mit Timeout-Berücksichtigung;
  verwaiste Pending Grants (abgebrochener Login) werden beim nächsten
  `authorize` aufgeräumt, damit ein Abbruch nicht dauerhaft blockiert.
- **Verdrahtung:** `AuthSettings`/`auth_server_provider`/`token_verifier`
  werden zur Laufzeit in `_configure_oauth()` gesetzt (nie beim Import);
  FastMCP mountet Routen/Middleware daraus beim App-Bau.
- **Dateien:** neu `src/mealie/mcp_oauth.py`,
  `tests/test_mcp_oauth.py` (14 Tests), `tests/test_mcp_oauth_flow.py`
  (3 Integrationstests); erweitert `src/mealie/oidc.py` (Post-Login-Hook,
  Pending-Schutz), `src/server.py` (Config + Verdrahtung),
  `tests/test_oidc_server.py` (+7 Config-Tests), README, `.env.template`,
  CHANGELOG.
- **Nachtrag nach Praxistest:** Die Client-Registry ist jetzt **persistent**
  (`MCP_OAUTH_CLIENT_STORE`, Default `~/.mealie-mcp/oauth-clients.json`,
  Modus 0600, atomares Schreiben). Grund: VS Code speichert die client_id
  und verwendet sie nach einem Server-Neustart weiter; die bisherige
  In-memory-Registry antwortete dann „Client ID not found“. Tokens/Codes
  bleiben in-memory (401 → VS Code autorisiert neu, mit gültiger client_id).
  Beim Deployment in Docker den Store-Pfad auf ein Volume legen.

## Ziel

Wie bei den BTP-MCP-Services: VS Code verbindet sich zum MCP-Server, bekommt
**401 + `WWW-Authenticate`**, fährt selbstständig Discovery, Dynamic Client
Registration und Authorization Code + PKCE im Browser — **ohne** dass ein Agent
`mealie_login` aufrufen muss. Der MCP-Server delegiert die Benutzer-Anmeldung
an Authelia und tauscht den Code bei Mealie (bestehender Phase-1-Flow).

## Verifizierte SDK-Fakten (1.30.0, Quelle: .venv .../mcp/server)

Das SDK übernimmt bei `FastMCP(auth=AuthSettings(...), auth_server_provider=...)`:

| SDK übernimmt | Beleg |
|---|---|
| Auth-Routen `/.well-known/oauth-authorization-server`, `/authorize`, `/token`, `/register`, `/revoke` | `create_auth_routes` wird in `streamable_http_app`/`sse_app` gemountet (fastmcp/server.py) |
| Protected-Resource-Metadaten `/.well-known/oauth-protected-resource…` | `create_protected_resource_routes` wird ebenfalls gemountet (fastmcp/server.py:956/1061) |
| 401 + `WWW-Authenticate: Bearer … resource_metadata="…"` vor jedem MCP-Call | `RequireAuthMiddleware` + `BearerAuthBackend`; Header-URL aus `auth.resource_server_url` |
| PKCE: `/authorize` erzwingt `code_challenge_method=S256`; `/token` hasht `code_verifier` und vergleicht mit `code_challenge` („incorrect code_verifier") | `handlers/authorize.py:32`, `handlers/token.py:175-183` |
| Token-Verifikation über Provider | `ProviderTokenVerifier` ruft `provider.load_access_token(token)`; wird automatisch gesetzt, wenn nur `auth_server_provider` übergeben wird |
| Auth-Kontext pro Request | `AuthContextMiddleware` (ContextVar), Client-ID im Request-Kontext |

**Wir implementieren genau eine Klasse** mit 9 Methoden
(`OAuthAuthorizationServerProvider`-Protocol): `get_client`, `register_client`,
`authorize`, `load_authorization_code`, `exchange_authorization_code`,
`load_refresh_token`, `exchange_refresh_token`, `load_access_token`,
`revoke_token` — plus den **Return-Flow-Handler** für den zweiten Redirect
(das verlangt die SDK-Doku in `authorize()` ausdrücklich: „Implementations
will need to define another handler on the MCP server return flow to perform
the second redirect, and generate and store an authorization code").
Das SDK-Doku in `authorize()` beschreibt exakt unser Proxy-Szenario
(Client ↔ MCP-Server ↔ 3rd-party OAuth server).

## Architektur

```
VS Code ──MCP-OAuth──> MCP-Server (Authorization Server + Resource Server)
                           │  authorize() → 302 auf Authelia (Phase-1-Flow)
                           │  /auth/callback → Mealie native/token
                           │  → 302 zurück zu VS Code mit eigenem Code
                           ▼
                     Authelia ──code──> Mealie (native/token) ──> Mealie-Token
VS Code ──Bearer (MCP-Token)──> RequireAuthMiddleware ──> Tools (bestehende Session)
```

**D1 — Doppeltes PKCE, klare Domänen.** VS Code hat eine PKCE-Beziehung mit
uns (SDK prüft den Verifier gegen unseren gespeicherten `code_challenge`);
wir haben eine eigene PKCE-Beziehung mit Authelia (Phase 1, `OidcSessionAuth`).
Grund: Fehler des Authelia-/Mealie-Logins sind schon im Browser sichtbar,
bevor wir einen Code an VS Code ausliefern; die Phase-1-Komponente bleibt
unverändert wiederverwendbar.

**D2 — Single-User wie Phase 1.** Alle ausgestellten MCP-Tokens verweisen auf
dieselbe Mealie-Session des Prozesses. Kein Umbau der 62 Tools nötig.
Multi-User (Token → eigene Mealie-Session) ist eine Folge-Phase, weil dafür
der globale `_ClientProvider` auf request-bezogene Credentials umgebaut
werden müsste.

**D3 — In-memory Stores.** Clients, Authorization Codes, Access/Refresh
Tokens liegen im Speicher (`secrets.token_urlsafe(32)`, opak, kein JWT).
Neustart invalidiert alles: VS Code registriert sich neu und startet den Flow
erneut — akzeptabel, dokumentiert. Persistenz (verschlüsselt) optional später.

**D4 — Lebensdauern.** Authorization Codes: 120 s, **single-use** (beim
`exchange_authorization_code` löschen). Access Tokens: TTL konfigurierbar,
Default 3600 s. Refresh Tokens: Rotation bei jedem `exchange_refresh_token`
(alter Refresh Token wird invalidiert). Revocation über `/revoke`.

**D5 — Aktivierung.** Neue Env `MCP_OAUTH_ENABLED=true`, gültig nur mit
`MEALIE_AUTH_MODE=oidc` und HTTP-Transport (`streamable-http`/`sse`).
Im OAuth-Modus werden `mealie_login`/`mealie_auth_status` **nicht**
registriert (VS Code fährt den Flow selbst); im manuellen OIDC-HTTP-Modus
ohne `MCP_OAUTH_ENABLED` bleiben sie wie in Phase 1. stdio bleibt unverändert
(automatischer Browser beim Start).

**D6 — Resource Indicator (RFC 8707).** `AuthorizationParams.resource` wird am
`AccessToken.resource` gebunden; `AuthSettings.validate_token_resource=True`
explizit setzen (SDK-3.0-Default-Vorbereitung, Deprecation vermeiden).

## Ablauf im Detail

1. VS Code → `POST /mcp` (initialize) ohne Token → **401** +
   `WWW-Authenticate: Bearer … resource_metadata="<issuer>/.well-known/oauth-protected-resource/mcp"` (SDK).
2. VS Code → Protected-Resource-Metadaten → `authorization_servers: [<issuer>]` (SDK).
3. VS Code → `/.well-known/oauth-authorization-server` → Endpunkte (SDK).
4. VS Code → `POST /register` (DCR, `redirect_uris: [http://localhost:<port>/callback]`)
   → unser `register_client` speichert den Client, vergibt `client_id` (SDK-Route).
5. VS Code öffnet Browser → `GET /authorize?...` → SDK-`AuthorizationHandler`
   validiert Request, ruft unser `authorize(client, params)`:
   - wir legen einen **Pending Grant** an (VS-Codes `state`, `redirect_uri`,
     `code_challenge`, `resource`, Scopes) und generieren unseren eigenen
     Authorization Code (≥128 bit Entropie, SDK-Vorgabe);
   - wir starten den Phase-1-Flow (`OidcSessionAuth.authorization_url()`);
   - Rückgabe: **302 auf die Authelia-Authorize-URL**.
6. Authelia → Browser → unser `/auth/callback?code&state` (Phase 1):
   Exchange bei Mealie `native/token` → Mealie-Token gespeichert.
   **Neu in Phase 2:** statt der Textantwort „Login successful" antwortet der
   Callback mit **302 zu VS Codes `redirect_uri`?code=<unser Code>&state=<VS-Codes state>`**
   (Pending Grant auflösen). Im Fehlerfall 302 mit `error=access_denied`/
   `error_description` statt HTTP 502-Text.
7. VS Code → `POST /token` (`grant_type=authorization_code`, Code, Verifier) →
   SDK prüft PKCE, ruft `load_authorization_code` + `exchange_authorization_code`;
   wir löschen den Code (single-use) und stellen Access + Refresh Token aus.
8. VS Code → `POST /mcp` mit `Authorization: Bearer <access token>` →
   `ProviderTokenVerifier` → unser `load_access_token` (TTL prüfen) →
   Request läuft mit der bestehenden Mealie-Session.
9. Bei Ablauf: VS Code → `POST /token` (`grant_type=refresh_token`) →
   `load_refresh_token` + `exchange_refresh_token` (Rotation) → neue Tokens.
10. Logout/ widerruf: `POST /revoke` → `revoke_token` invalidiert Token.

**Nebenbedingung:** Pro Prozess ist nur **ein** Authelia-Login gleichzeitig
pending (Phase-1-Komponente hält genau ein state/verifier-Paar). Ein zweiter
`/authorize` während eines pendenden Logins wird mit OAuth-Fehler
(`error=temporarily_unavailable`) beantwortet — dokumentierte Single-User-
Einschränkung aus D2.

## Implementierungsschritte

1. **Neu `src/mealie/mcp_oauth.py`** — `MealieOAuthProvider` mit den 9
   Provider-Methoden, In-memory Stores (Clients/Codes/Tokens mit TTL),
   Pending-Grant-Verwaltung, Code-Generierung, Token-Issuance/Rotation.
   Referenz auf den `OidcSessionAuth` des `_ClientProvider`.
2. **`src/mealie/oidc.py` erweitern** — Callback-Antwort konfigurierbar:
   statt fester Textantwort ein optionaler **Post-Login-Redirect** (Ziel aus
   Pending Grant) und OAuth-Fehlerredirect; Statusverwaltung bleibt
   secret-frei. Bestehendes Verhalten (Textantwort) bleibt Default für
   Phase-1-Modus.
3. **`src/server.py`** — bei `MCP_OAUTH_ENABLED`: `AuthSettings` bauen
   (`issuer_url`, `resource_server_url = <issuer>/mcp`,
   `client_registration_options.enabled=True` mit `valid_scopes`/
   `default_scopes`, `revocation_options.enabled=True`,
   `validate_token_resource=True`), `MealieOAuthProvider` instanziieren und
   als `auth_server_provider` an `_MealieServer`/`create_server` übergeben;
   Auth-Tools in diesem Modus nicht registrieren. Verdrahtung zur Laufzeit
   (nie beim Import, AGENTS.md).
4. **Config neu:** `MCP_OAUTH_ENABLED` (Default `false`), `MCP_OAUTH_ISSUER`
   (öffentlich erreichbare Basis-URL, in Prod HTTPS — nötig für korrekte
   Metadaten hinter Reverse Proxy), `MCP_OAUTH_ACCESS_TOKEN_TTL` (Default
   3600), `MCP_OAUTH_SCOPES` (Default z. B. `mcp`; `required_scopes` zunächst
   leer, um Bestands-Clients nicht zu brechen). Validierung: OAuth nur mit
   `auth_mode=oidc` + HTTP-Transport, sonst klarer `ValueError`.
5. **Doku:** README (Abschnitt „MCP-OAuth“, Ablauf, Authelia-/Docker-
   Voraussetzungen aus Phase 1 bleiben), `.env.template`, `CHANGELOG.md`,
   dieses Dokument mit Implementation-Notes.

## Sicherheit

- PKCE S256 und Verifier-Prüfung durch SDK erzwungen; Codes single-use +
  120 s TTL; Refresh-Rotation; Revocation.
- `redirect_uri` wird gegen die registrierten Client-URIs geprüft
  (SDK-`AuthorizationHandler`; durch Integrationstest absichern).
- Tokens/Codes/Verifier **nie loggen** (bestehende Regel, `caplog`-Tests);
  opake Tokens mit 256 bit Entropie.
- Issuer/Metadata hinter Reverse Proxy mit HTTPS; CORS nur an den
  SDK-vorgesehenen Routen (Metadata/Token/Register).

## Tests

- **Unit:** Provider-Stores (TTL, Single-Use, Rotation, Revoke),
  `load_access_token` gültig/abgelaufen/unbekannt, Code-Entropie,
  Pending-Grant-Auflösung, Fehlerredirect.
- **Integration (ASGI, `httpx.ASGITransport` gegen `streamable_http_app`,
  Mealie/Authelia gemockt):** 401 + `WWW-Authenticate` ohne Token;
  Metadaten-JSON korrekt; DCR; kompletter Flow Register → Authorize (302 auf
  Authelia-Mock) → Callback (Mealie-Exchange-Mock) → 302 mit Code+State →
  Token (PKCE) → `/mcp` mit Bearer erfolgreich; falscher Verifier → 400
  „incorrect code_verifier"; Refresh-Grant mit Rotation; Revoke → 401;
  zweiter Authorize während pending → Fehler.
- **Regression:** alle 761 Bestands-Tests grün; Tool-Inventory (62) im
  Default-Modus unverändert; Secret-Leak-Tests.

## Offene Prüfpunkte / Risiken

- **VS-Code-Client-Verhalten** (DCR, Loopback-Redirect, Resource Indicator,
  Refresh) mit echtem Client gegen die Instanz des Nutzers abnehmen —
  das ist der entscheidende End-to-End-Test, kein Unit-Test ersetzt ihn.
- Issuer-URL hinter Reverse Proxy: Metadaten müssen die öffentliche
  HTTPS-URL widerspiegeln (`MCP_OAUTH_ISSUER`).
- Gleichzeitige Logins: Single-Pending-Einschränkung (D2) kommunizieren.
- `validate_token_resource` explizit setzen (SDK wirft sonst Deprecation-
  Warning und ändert Default in 3.0).

## Abnahme-Kriterien

1. VS Code zeigt beim ersten Verbinden ohne Token den Browser-Login
   (Authelia), ohne dass ein Tool Aufruf nötig ist.
2. Nach Login funktionieren Tools (z. B. `get_shopping_list_items`).
3. Nach Access-Token-Ablauf erneuert VS Code selbstständig per Refresh.
4. Neustart des Servers → VS Code startet den Flow erneut, kein defakter
   Zustand.
5. `ruff check src tests` + volle pytest-Suite grün.

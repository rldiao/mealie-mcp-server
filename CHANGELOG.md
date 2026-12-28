# Changelog

All notable changes to this project are documented here.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## Unreleased

### Changed

- **Breaking:** Consolidated `create_recipe_full` into `create_recipe` and removed
  the old tool name. Switch callers of `create_recipe_full` to `create_recipe`
  without changing their arguments. Only `name` is required; ingredients,
  instructions, metadata, nutrition, and display settings are optional. Existing
  `create_recipe` calls remain supported.
- **Breaking:** Consolidated detailed/concise recipe reads into `get_recipe`
  (`concise=True` for a summary), and `patch_recipe` into `update_recipe`.
  Recipe updates accept optional ingredients, instructions, and metadata in one
  call while preserving omitted fields.
- **Breaking:** Removed `set_recipe_categories` and `set_recipe_tags`; use
  `update_recipe_categories_and_tags` with either or both ID lists.
- **Breaking:** Removed `get_category_by_slug`, `get_tag_by_slug`, and
  `get_tool_by_slug`. Their corresponding `get_*` tools accept exactly one ID
  or slug argument.
- **Breaking:** Removed `parse_ingredient`; use `parse_ingredients` with a
  one-element list and read its first result. All lines are validated before
  sending the request. The MCP inventory is reduced from 70 to 61 tools.

### Fixed

- OAuth client registration now persists across server restarts
  (`MCP_OAUTH_CLIENT_STORE`, default `~/.mealie-mcp/oauth-clients.json`,
  file mode 0600). Previously the in-memory registry answered
  "Client ID not found" after a restart while VS Code kept reusing its
  stored client_id.

### Added

- `MCP_OAUTH_ENABLED=true` adds the standard MCP authorization flow
  (phase 2): the server acts as OAuth authorization server and resource
  server, so VS Code runs the browser login itself — 401 +
  `WWW-Authenticate`, protected-resource and authorization-server metadata,
  dynamic client registration, authorization code + PKCE, refresh-token
  rotation, and revocation. User login is delegated to Authelia through the
  phase-1 OIDC flow; `mealie_login`/`mealie_auth_status` are not registered
  in this mode. Requires `MEALIE_AUTH_MODE=oidc`, an HTTP transport, and
  `MCP_OAUTH_ISSUER`. Tokens are opaque and in-memory; single-user like
  phase 1. See `docs/phase2-mcp-oauth.md`.
- `MEALIE_AUTH_MODE=oidc` enables interactive OIDC login (authorization code +
  PKCE) instead of a static `MEALIE_API_KEY`. The server reads the authorization
  endpoint, client ID, and scope from Mealie's `/api/auth/oauth/native/config`
  and exchanges the code at `/api/auth/oauth/native/token` (requires Mealie
  v3.29.0+). stdio opens the system browser automatically; streamable-http adds
  the `mealie_login` and `mealie_auth_status` tools and disables
  `stateless_http` so the in-memory session token survives between requests.
  Tokens are refreshed via `/api/auth/refresh` on 401 (POST, with GET fallback
  for older Mealie versions) and are never logged. One login per process;
  per-user tokens for multi-user HTTP deployments are not supported yet.
- Instruction steps accept `durationSeconds`, Mealie's per-step timer (added in
  Mealie 3.30). `create_recipe` and `update_recipe` forward it, and recipe reads
  include it. Previously a step timer was dropped whenever `update_recipe`
  replaced the instruction list; copy `durationSeconds` from `get_recipe` to keep
  existing timers when rewriting steps. Values must be whole seconds of at least 1.
- `create_recipe` and `update_recipe` accept a `notes` argument, a list of
  `{title, text}` recipe notes (`title` defaults to `""`, which Mealie accepts).
  `update_recipe` replaces the whole list when `notes` is supplied.
- `add_recipe_note` appends one note to a recipe without resending the others.
  The MCP inventory grows from 61 to 62 tools.
- `create_recipe` and `update_recipe` accept a `nutrition` argument covering
  Mealie's full key set (calories, macros, cholesterol, sodium, sugars, and the
  fat breakdown). Numbers are converted to the strings Mealie stores. Mealie
  replaces the whole nutrition object on write, so when `nutrition` is supplied,
  `update_recipe` clears nutrition keys not included in that object.
- `parse_ingredients` wraps Mealie's server-side ingredient parser, resolving
  free text such as `"1/4 cup chopped onion"`
  against the instance's food and unit vocabulary in one request instead of
  searching `get_foods` and `get_units` per ingredient. Results are flattened to
  `{input, confidence, quantity, unit, food, note}` and can be passed straight
  to `create_recipe`; `verbose=True` returns Mealie's untouched response.
  It accepts Mealie's `nlp`, `brute`, and `openai` parser backends.
- `create_recipe` and `update_recipe` accept a `settings` argument for
  Mealie's per-recipe display toggles (`public`, `showNutrition`, `showAssets`,
  `landscapeView`, `disableComments`, `disableAmount`, `locked`). Any subset may
  be passed; the tools read the recipe's current settings and send the merged
  object, so toggles left out keep their value.

### Fixed

- Preserve Mealie 3.29 structured recipe durations in concise reads and clear
  only the matching duration when changing its time text. Mealie 3.28 text
  durations remain supported.

- Recipes now expose `showAssets` and `showNutrition` through their settings.
  Previously, uploaded assets and nutrition could be stored but hidden in the
  Mealie UI when household defaults disabled those cards.

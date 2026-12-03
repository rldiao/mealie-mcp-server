# Mealie MCP Server

[![MseeP.ai Security Assessment Badge](https://mseep.net/pr/rldiao-mealie-mcp-server-badge.png)](https://mseep.ai/app/rldiao-mealie-mcp-server)

A Model Context Protocol (MCP) server that connects AI assistants to your
[Mealie](https://github.com/mealie-recipes/mealie) recipe database through clients
such as Claude Desktop.

## Contents

- [Features](#features)
- [Quick Start](#quick-start)
- [Configuration](#configuration)
- [Remote Access](#remote-access)
- [Docker](#docker)
- [Usage Examples](#usage-examples)
- [Available Tools](#available-tools)
- [Development](#development)
- [Important Notes](#important-notes)
- [Support and Contributing](#support-and-contributing)
- [License and Credits](#license-and-credits)

## Features

- **Recipes:** Create, read, update, import, duplicate, and delete recipes.
- **Search:** Filter by text, categories, tags, and tools with AND/OR logic.
- **Images and assets:** Upload recipe images and files, or set images from URLs.
- **Nutrition and display:** Set per-serving nutrition (only the values you
  pass change) and recipe visibility settings such as `showAssets` and
  `showNutrition`.
- **Notes and substitutions:** Write the recipe Notes panel and per-ingredient
  substitutes; rewriting ingredients keeps existing substitutions.
- **Ingredients:** Resolve free-text ingredients against Mealie's food and unit
  vocabulary.
- **Shopping lists:** Manage lists and items, perform bulk operations, and add
  recipe ingredients with quantity scaling.
- **Organization:** Manage categories, tags, foods, units, and recipe tools; find
  unused categories and tags; add tags to a recipe by name.
- **Foods and labels:** Manage food aliases and on-hand status, and apply
  shopping-list labels to foods individually or in bulk by name.
- **Meal planning:** View, create, update, and delete meal plan entries, create
  multiple entries, and mark recipes as made today.

## Quick Start

### Prerequisites

- Python 3.12+
- A running Mealie instance and an API key from your account settings
- Package manager [uv](https://docs.astral.sh/uv/getting-started/installation/)

### Installation

#### Option 1: Using the MCP SDK CLI (Recommended)

Clone the repository, then install the server into Claude Desktop with the
`mcp` command supplied by the Python MCP SDK (no standalone `fastmcp` package
is needed):

```bash
git clone https://github.com/rldiao/mealie-mcp-server.git
cd mealie-mcp-server
uv sync --locked
uv run mcp install src/server.py --with-editable . \
  --env-var MEALIE_BASE_URL=https://your-mealie-instance.com \
  --env-var MEALIE_API_KEY=your-mealie-api-key
```

#### Option 2: Using uvx

Add this to your MCP client's configuration to run directly from GitHub without
cloning (in Claude Desktop, use `claude_desktop_config.json`):

```json
{
  "mcpServers": {
    "mealie-mcp-server": {
      "command": "uvx",
      "args": [
        "--from",
        "git+https://github.com/rldiao/mealie-mcp-server",
        "mealie-mcp-server"
      ],
      "env": {
        "MEALIE_BASE_URL": "https://your-mealie-instance.com",
        "MEALIE_API_KEY": "your-mealie-api-key"
      }
    }
  }
}
```

Restart Claude Desktop to load the server.

## Configuration

Set environment variables in your MCP client configuration or shell. For a local
checkout, you can also copy [`.env.template`](.env.template) to `.env` and fill in
your instance details. Never commit your API key.

| Variable | Default | Description |
| --- | --- | --- |
| `MEALIE_BASE_URL` | Required | Mealie base URL, including protocol and port if needed |
| `MEALIE_API_KEY` | Required | API key from your Mealie account settings |
| `MEALIE_ENABLE_AI_IMPORT` | `false` | Opt in to AI recipe import; accepts `true`/`false` (case-insensitive) |
| `MCP_TRANSPORT` | `stdio` | `stdio`, `streamable-http`, or legacy `sse` |
| `MCP_HOST` | `127.0.0.1` | HTTP bind address; use `0.0.0.0` in containers |
| `MCP_PORT` | `8765` | HTTP port, from 1 to 65535 |
| `LOG_LEVEL` | `INFO` | `DEBUG`, `INFO`, `WARNING`, `ERROR`, or `CRITICAL` |

## Remote Access

The default stdio transport is for local clients. To serve HTTP clients, configure
your Mealie credentials as described above and run from the checkout:

```bash
export MCP_TRANSPORT=streamable-http
export MCP_HOST=127.0.0.1
export MCP_PORT=8765
uv run mealie-mcp-server
```

The server will expose its MCP endpoint at `http://<host>:<port>/mcp`.

**Security:** HTTP transports have no built-in authentication. Anyone who can
reach the endpoint can use the configured Mealie credentials through its tools.
Keep it on a trusted interface; for remote access, use a reverse proxy that
enforces authentication and HTTPS.

## Docker

The [Dockerfile](Dockerfile) runs the server as a persistent container.

### Build

```bash
docker build -t mealie-mcp-server .
```

### Standalone

```bash
docker run -d \
  --name mealie-mcp \
  -e MEALIE_BASE_URL=http://your-mealie-host:9000 \
  -e MEALIE_API_KEY=your-mealie-api-key \
  -e MCP_TRANSPORT=streamable-http \
  -e MCP_HOST=0.0.0.0 \
  -e MCP_PORT=8765 \
  -p 127.0.0.1:8765:8765 \
  mealie-mcp-server
```

The port is published only on the host's loopback interface. See
[Remote Access](#remote-access) before making it reachable remotely.

### Docker Compose

Add this service to the Compose file that runs Mealie. The example assumes that
the Mealie service is named `mealie` and both services use a network named
`mealie_net`, defined in that Compose file. Set `MEALIE_API_KEY` in the shell or
Compose `.env` file.

```yaml
services:
  mealie-mcp:
    build: .
    container_name: mealie-mcp
    restart: unless-stopped
    environment:
      MEALIE_BASE_URL: http://mealie:9000
      MEALIE_API_KEY: ${MEALIE_API_KEY}
      MCP_TRANSPORT: streamable-http
      MCP_HOST: "0.0.0.0"
      MCP_PORT: "8765"
    expose:
      - "8765"
    networks:
      - mealie_net
```

`expose` does not publish a host port. Connect a reverse proxy on the same network
for remote access, following the [HTTP security guidance](#remote-access).

## Usage Examples

```text
"Search for chicken recipes"
"Create a new recipe for pasta carbonara"
"Mark the meatloaf recipe as made today"
"Create a shopping list for this week"
"Add all ingredients from the lasagna recipe to my shopping list"
"Plan chicken soup for lunch on Friday"
"Add a note to the chilli recipe saying it freezes well"
"Mark eggs, butter, and flour as on hand"
"Label tomatoes, onions, and garlic as 'Produce'"
```

See [Usage Examples](USAGE_EXAMPLES.md) for detailed workflows and troubleshooting.

## Available Tools

### Recipe Tools (16 operations)

- `get_recipes` - List/search recipes with advanced filtering, including query
  filters on time and rating (e.g. `totalTimeSeconds <= 1800`) and cookbooks
- `get_recipe` - Get complete recipe details, or a summary with `concise=true`
- `create_recipe` - Create a recipe; only the name is required, with optional
  ingredients (including substitutions), instructions, metadata, structured
  times, notes, nutrition, and display settings
- `import_recipe_from_url` - Import a recipe from a web page
- `update_recipe` - Update content or metadata, including notes, nutrition, and
  display settings; omitted fields are preserved, and empty lists clear content
- `add_recipe_note` - Append one note to a recipe, keeping its existing notes
- `duplicate_recipe` - Clone a recipe
- `mark_recipe_last_made` - Update last made timestamp
- `rate_recipe` - Set your star rating and/or favorite flag on a recipe
- `get_my_recipe_ratings` - List your ratings and favorites
- `set_recipe_image_from_url` - Set image from URL
- `upload_recipe_image_file` - Upload image file
- `upload_recipe_asset_file` - Upload document/asset
- `update_recipe_categories_and_tags` - Replace or clear categories, tags, or both using IDs
- `add_recipe_tags` - Add tags by name, keeping existing ones (auto-creates unknown names)
- `delete_recipe` - Delete recipe

`update_recipe`, `mark_recipe_last_made`, `update_recipe_categories_and_tags`,
and `add_recipe_tags` return a compact `{success, slug, name, updated_fields}`
summary to save context; the organizer tools also list the resulting tag and
category names. Pass `return_recipe=true` to get the full updated recipe instead.
Use the returned `slug` for later calls, because a rename can change it.

### Shopping List Tools (15 operations)

- `get_shopping_lists` - List all shopping lists
- `create_shopping_list` - Create new list
- `get_shopping_list` - Get list by ID
- `update_shopping_list` - Rename a list while preserving other fields
- `delete_shopping_list` - Delete list
- `add_recipe_to_shopping_list` - Add recipe ingredients
- `remove_recipe_from_shopping_list` - Remove recipe ingredients
- `get_shopping_list_items` - List all items
- `get_shopping_list_item` - Get item by ID
- `create_shopping_list_item` - Create single item
- `create_shopping_list_items_bulk` - Create multiple items
- `update_shopping_list_item` - Update item (preserves fields)
- `update_shopping_list_items_bulk` - Update multiple items
- `delete_shopping_list_item` - Delete single item
- `delete_shopping_list_items_bulk` - Delete multiple items

### Category Tools (6 operations)

- `get_categories` - List/search categories
- `get_empty_categories` - Find unused categories
- `create_category` - Create new category
- `get_category` - Get by exactly one of `category_id` or `category_slug`
- `update_category` - Update category
- `delete_category` - Delete category

### Tag Tools (6 operations)

- `get_tags` - List/search tags
- `get_empty_tags` - Find unused tags
- `create_tag` - Create new tag
- `get_tag` - Get by exactly one of `tag_id` or `tag_slug`
- `update_tag` - Update tag
- `delete_tag` - Delete tag

### Food Tools (16 operations)

- `get_foods` - List/search foods (resolve IDs for structured ingredients)
- `get_empty_foods` - Find foods no recipe uses
- `create_food` - Create a new food
- `get_food` - Get by ID
- `update_food` - Update food
- `delete_food` - Delete food
- `set_food_on_hand` - Mark/unmark a food as on-hand (by ID) for the current household
- `mark_foods_on_hand` - Mark/unmark ingredients as on-hand by name, plural, or alias, creating missing foods
- `get_on_hand_foods` - List the foods the current household has on hand
- `set_food_aliases` - Replace a food's alias list
- `add_food_alias` - Add an alias to a food, keeping existing ones
- `remove_food_alias` - Remove a single alias from a food
- `set_food_substitutions` - Replace a food's common "may be replaced by" substitutions
- `set_food_label` - Set or clear a food's label by ID
- `set_food_label_by_name` - Set a food's label, resolving food and label by name
- `set_foods_label_by_name` - Apply one label to multiple foods by name

### Label Tools (6 operations)

- `get_labels` - List/search shopping-list labels
- `get_empty_labels` - Find unused labels
- `create_label` - Create a new label (optional color)
- `get_label` - Get by ID
- `update_label` - Update label
- `delete_label` - Delete label

### Unit Tools (5 operations)

- `get_units` - List/search units
- `create_unit` - Create a new unit
- `get_unit` - Get by ID
- `update_unit` - Update unit
- `delete_unit` - Delete unit

### Kitchen Tools (8 operations)

- `get_tools` - List/search recipe tools (includes `householdsWithTool`)
- `get_empty_tools` - Find tools no recipe uses
- `create_tool` - Create a new tool
- `get_tool` - Get by exactly one of `tool_id` or `tool_slug`
- `update_tool` - Update tool
- `set_tool_on_hand` - Mark/unmark a tool as owned (by ID) by the current household
- `mark_tools_on_hand` - Mark/unmark owned tools by name, creating missing tools
- `delete_tool` - Delete tool

### Organizer Tools (1 operation)

- `merge_organizers` - Merge a duplicate tag, category, tool, label, food, or
  unit into another, then delete the duplicate

### Parser Tools (1 operation)

- `parse_ingredients` - Resolve one or more ingredient lines in one request; always returns a list

### Meal Plan Tools (13 operations)

- `get_all_mealplans` - List meal plans
- `create_mealplan` - Create meal plan entry (optional `recipe_scale`)
- `create_mealplan_bulk` - Create multiple entries
- `update_mealplan` - Update an entry while preserving omitted fields
- `delete_mealplan` - Delete an entry
- `get_todays_mealplan` - Get today's meals
- `create_random_mealplan` - Add an entry with a recipe Mealie picks, following the rules
- `get_mealplan_rules` - List rules that limit random picks by weekday and meal type
- `create_mealplan_rule` - Create a rule with a recipe query filter
- `update_mealplan_rule` - Change a rule, keeping omitted fields
- `delete_mealplan_rule` - Delete a rule
- `get_mealplan_ical_feed` - Get the public calendar subscription URL, if enabled
- `set_mealplan_ical_feed` - Enable (issuing a new URL) or disable the calendar feed

### Cookbook Tools (4 operations)

- `get_cookbooks` - List cookbooks (named, saved recipe filters)
- `create_cookbook` - Create a cookbook from a recipe query filter
- `update_cookbook` - Change a cookbook, keeping omitted fields
- `delete_cookbook` - Delete a cookbook (recipes are not affected)

**Total: 97 tools**

With `MEALIE_ENABLE_AI_IMPORT=true`, `import_recipe_with_ai` adds one optional
recipe operation: **98 total tools, including 17 recipe tools**. It is absent
from discovery and cannot be called when disabled.

### Migrating consolidated tools (breaking change)

Redundant MCP names have been removed, not retained as aliases. Refresh your
client's tool list and update saved calls:

| Removed tool | Replacement |
| --- | --- |
| `create_recipe_full` | `create_recipe` with the same arguments |
| `get_recipe_detailed` | `get_recipe` (full details by default) |
| `get_recipe_concise` | `get_recipe` with `concise=true` |
| `patch_recipe` | `update_recipe` with the same arguments |
| `set_recipe_categories` | `update_recipe_categories_and_tags` with `category_ids` |
| `set_recipe_tags` | `update_recipe_categories_and_tags` with `tag_ids` |
| `get_category_by_slug` | `get_category` with `category_slug` |
| `get_tag_by_slug` | `get_tag` with `tag_slug` |
| `get_tool_by_slug` | `get_tool` with `tool_slug` |
| `parse_ingredient` | `parse_ingredients(ingredients=[...])`; read the first result |

Existing `create_recipe` and `update_recipe` calls remain supported. Recipe
updates can now combine content and metadata, with omitted or null fields left
unchanged. Ingredient and instruction lists replace only the provided fields.
Nutrition remains a whole-object replacement, while settings are merged.

Distinct operations remain separate: single and bulk writes have different
response/failure contracts; paginated lists differ from individual lookups,
unused-organizer queries, and today's meal plans. Recipe URL import, image URL
scraping, and file uploads also perform different operations.

### Optional AI recipe import

Set `MEALIE_ENABLE_AI_IMPORT=true` in your MCP client's environment, shell, or
local `.env`. Restart the server and refresh the client's tool list. This applies
to stdio, SSE, and Streamable HTTP. Offline SDK discovery remains configuration-
and network-free, listing only default tools; optional registration occurs at
runtime startup (or when passing an explicit enabled `ServerConfig`).

`import_recipe_with_ai` requires **Mealie 3.23.0+** and a default AI provider
configured for the API user's group. It accepts any combination of:

- `content`: plain text, raw HTML, or JSON; also used for corrections or notes.
- `url`: an HTTP(S) recipe or video URL, fetched by Mealie and saved as the source.
- `image_paths`: ordered image paths accessible to the **MCP server's filesystem**,
  not a remote caller's computer. Multiple photos become one recipe; the first
  becomes its cover image.

At least one nonblank source is required. Sources are combined, with pasted
content taking precedence when they disagree. Optional `translate_language`
requests translation. `create_new_organizers` defaults to `false`: matching
existing tags, categories, and kitchen tools may be assigned, but new ones are
created only when explicitly requested.

Before each import the server reads `/api/groups/self` to check `aiEnabled` and,
for photos, `imageProviderEnabled`. Missing/malformed capabilities or a failed
lookup produce an explicit error, not a silent disabled result. Video detection
and the audio-provider requirement are handled by Mealie. These checks establish
configuration, not provider connectivity, credentials, or available quota.

**This tool immediately creates and saves a recipe.** Source material is processed
by Mealie's configured AI providers and may incur charges. Review the returned
recipe for accuracy. The import has a 300-second read timeout; other API calls
retain their existing timeouts. No imports are automatically retried. After a
timeout or connection failure, check Mealie before retrying or switching tools:
creation may already have succeeded. If the follow-up fetch fails, the error
includes `created_slug` and `stage`; retrieve that recipe rather than importing again.

Choose the tool according to the task:

| Task | Tool |
| --- | --- |
| Ordinary recipe webpage | `import_recipe_from_url` |
| Unstructured text, photos, video, combined sources, translation, or explicit AI import | `import_recipe_with_ai` (opt-in) |
| Save already-composed ingredients and instructions | `create_recipe` |
| Attach a photo to an existing recipe without extracting content | `upload_recipe_image_file` |

The opt-in controls only this new tool. It does not disable Mealie's own AI
fallback for URL scraping or other existing AI features. See
[Mealie's AI import documentation](https://mealie.io/documentation/getting-started/installation/ai-providers/#import-with-ai)
and [usage examples](USAGE_EXAMPLES.md#optional-ai-import).

## Development

### Setup

After [cloning the repository](#installation), install development dependencies:

```bash
uv sync --locked --extra dev
```

For manual testing, configure your Mealie instance:

```bash
cp .env.template .env
# Edit .env with your Mealie instance details
```

If you don't have a Mealie to test against, start a local one at
<http://localhost:9925> (default login `changeme@example.com` / `MyPassword`;
data persists in a Docker volume):

```bash
docker compose -f docker/mealie.docker-compose.yml up -d
```

Launch the MCP Inspector:

```bash
uv run mcp dev src/server.py
```

Run the offline checks; these do not require a Mealie instance or credentials:

```bash
uv run ruff check src tests
uv run pytest -q
```

Integration tests in `tests/integration/` run the MCP tools against a real
Mealie. They are skipped unless `MEALIE_INTEGRATION=1`. Docker is required: the
tests start a disposable Mealie (the `latest` image, data in tmpfs, port 9926)
and remove it afterwards. The Integration workflow runs them nightly against
`latest`, so a Mealie release that breaks a tool shows up as a failed run.

```bash
MEALIE_INTEGRATION=1 uv run pytest -q tests/integration
```

Set `MEALIE_VERSION` to pin a Mealie image tag, `MEALIE_INTEGRATION_PORT`
to change the port, and `MEALIE_INTEGRATION_KEEP=1` to leave the container
running. To use an existing instance instead of Docker, set
`MEALIE_INTEGRATION_URL` and `MEALIE_INTEGRATION_API_KEY`. The tests create
uniquely named data and delete it afterwards, but prefer a throwaway instance.

### Project Structure

| Path | Purpose |
| --- | --- |
| [`src/mealie/`](src/mealie/) | HTTP client and API mixins |
| [`src/tools/`](src/tools/) | FastMCP tool definitions and registration |
| [`src/models/`](src/models/) | Pydantic request and response models |
| [`src/server.py`](src/server.py) | Configuration, lifecycle, and entry point |
| [`src/prompts.py`](src/prompts.py) | MCP prompts |
| [`tests/`](tests/) | Offline tests and fixtures |

Repository conventions are in [AGENTS.md](AGENTS.md), with focused guidance for
[source code](src/AGENTS.md) and [tests](tests/AGENTS.md).

The automated suite uses fake HTTP responses and includes local HTTP-transport
checks. It does not replace compatibility testing against your deployed Mealie
version.

## Important Notes

The calls below use Python-style notation to illustrate MCP tool arguments; they
are not standalone Python scripts.

### Filtering by Tags and Categories

When filtering recipes, you **must use slugs or UUIDs**, not display names:

Use `get_tags()` or `get_categories()` first to find the correct slugs:

```python
get_recipes(tags=["quick-meals", "healthy"])
```

For example, pass `quick-meals`, not the display name `Quick Meals`.

### Nutrition Is Replaced, Not Merged

Mealie replaces the whole `nutrition` object on write. `update_recipe` follows
suit, so pass every value you want to keep:

```python
# Clears every nutrition value except fat.
update_recipe(slug="...", nutrition={"fatContent": "12"})
```

### Notes Are Replaced by `update_recipe`, Appended by `add_recipe_note`

Recipe notes are a list of `{title, text}` entries. Like ingredients and
instructions, `update_recipe(notes=[...])` replaces the whole list, so include
the existing notes you want to keep. `add_recipe_note` reads the current notes
and appends one:

```python
add_recipe_note(slug="...", title="Storage", text="Keeps 4 days refrigerated.")
```

Mealie requires a note title but accepts an empty one; `title` defaults to `""`.

### Parsing Ingredients in Bulk

Resolving ingredients by hand costs one to two `get_foods` / `get_units` calls
each. `parse_ingredients` does a whole recipe in one request and returns results
that can be handed straight to `create_recipe`:

```python
parse_ingredients(ingredients=["1/4 cup chopped onion", "2 large eggs"])
# -> [{"input": "1/4 cup chopped onion", "confidence": 0.99, "quantity": 0.25,
#      "unit": {"id": "...", "name": "cup"},
#      "food": {"id": "...", "name": "onion"}, "note": "chopped"}, ...]
```

A `null` unit or food means your instance has no matching entry; create one
with `create_food` / `create_unit`, or leave the text in the note. Pass
`verbose=True` for Mealie's full response including per-field confidences.

### Uploaded Assets and Nutrition Can Be Stored but Hidden

A recipe's `settings` object controls what the UI renders. `showAssets` and
`showNutrition` gate the assets and nutrition cards, so an asset uploaded with
`upload_recipe_asset_file` can be present in the API response and still be
invisible in the web UI. Flip the toggle with:

```python
update_recipe(slug="...", settings={"showAssets": True})
```

Mealie seeds a new recipe's settings from the household preferences
(`recipeShowAssets`, `recipeShowNutrition`, ...), so the defaults differ per
instance. Check rather than assume.

Only the toggles you pass are changed. The tool reads the recipe's current
settings and sends the merged object, because Mealie does not reliably preserve
toggles omitted from a settings PATCH.

### Field Preservation

When updating shopping list items, both single and bulk updates fetch the current
records and preserve omitted fields. You only need to specify the fields you
want to change:

```python
# Only updates 'checked' field, preserves note, quantity, etc.
update_shopping_list_item(item_id="...", checked=True)
```

Bulk shopping inputs accept snake_case names such as `shopping_list_id` and
Mealie's camelCase names such as `shoppingListId`. Conflicting aliases and
duplicate IDs in a bulk update are rejected before writing.

### Meal Plan Validation and Clearing

Meal dates must use `YYYY-MM-DD`, and entry types must be `breakfast`, `lunch`,
`dinner`, or `side`. Creation requires a recipe or a nonblank title. Bulk meal
plans are validated in full before any entries are created.

Omitted update fields remain unchanged. To remove an existing recipe link,
use `update_mealplan(entry_id="...", clear_recipe=True, title="Leftovers")`.
Do not combine `clear_recipe` with a replacement `recipe_id`.

### Recovering from Partially Completed Writes

Recipe creation/population and bulk meal-plan creation require multiple API
requests and are not atomic. If a later request fails, the tool error includes
recovery information identifying completed work. Inspect that information and
the current Mealie state rather than blindly retrying the entire operation.
A failed or timed-out request may have completed remotely.

### Imports from Your Own Network Fail on Mealie 3.26+

Since 3.26, Mealie only fetches public internet addresses on your behalf. That
covers `import_recipe_from_url`, `set_recipe_image_from_url`, and image URLs on
`create_recipe`. Requests to a host on your LAN or a Tailscale address fail
unless you allow it on the Mealie server, e.g. `HTTP_ALLOW_LIST=100.64.0.0/10`.
See Mealie's [security settings](https://docs.mealie.io/documentation/getting-started/installation/backend-config/#security).

### Newer Mealie Fields

Structured recipe times, `recipe_scale` on meal plans, food substitutions,
note-to-step links, organizer merges, the iCal feed, week-long meal plan
entries (`end_date`), and step durations (`durationSeconds`) need the Mealie
version that introduced them (3.25 to 3.30). On older servers, the tools that call a
new endpoint fail with an HTTP error, and new fields may be ignored.

## Support and Contributing

- Check the [changelog](CHANGELOG.md) for changes and migration notes.
- Review the [usage guide](USAGE_EXAMPLES.md) and
  [Mealie documentation](https://docs.mealie.io).
- Report problems through [GitHub issues](https://github.com/rldiao/mealie-mcp-server/issues).
- For pull requests, follow the [development workflow](#development) and include
  tests for behavior changes.

## License and Credits

Licensed under the [MIT License](LICENSE).

- [Mealie](https://github.com/mealie-recipes/mealie) - The recipe management system
- [Python MCP SDK](https://github.com/modelcontextprotocol/python-sdk) - SDK and
  bundled FastMCP server
- [Model Context Protocol](https://modelcontextprotocol.io) - Protocol documentation
- [Claude Desktop](https://claude.ai/download)

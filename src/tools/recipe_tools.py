import json
import math
import re
import uuid
from contextlib import contextmanager
from copy import deepcopy
from typing import Annotated, Any, Dict, List, Literal, Optional, Union

from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.exceptions import ToolError
from pydantic import AnyHttpUrl, Field, TypeAdapter

from mealie import MealieFetcher
from models.recipe import (
    OrganizerRef,
    Recipe,
    RecipeIngredient,
    RecipeIngredientInput,
    RecipeInstruction,
    RecipeInstructionInput,
    RecipeNoteInput,
    RecipeNutritionInput,
    RecipeSettingsInput,
)
from tools.errors import tool_error_boundary


def _build_ingredient(
    ingredient: Union[str, RecipeIngredientInput, Dict[str, Any]],
) -> RecipeIngredient:
    """Coerce a flat string or structured ingredient into a RecipeIngredient.

    A plain string is stored as a note without implicit parsing; a structured object maps its fields straight onto the Mealie
    RecipeIngredient model.
    """
    if isinstance(ingredient, str):
        return RecipeIngredient(note=ingredient)
    if isinstance(ingredient, RecipeIngredientInput):
        ingredient = ingredient.model_dump(exclude_none=True)
    return RecipeIngredient(**ingredient)


def _build_instruction(
    instruction: Union[str, RecipeInstructionInput, Dict[str, Any]],
) -> RecipeInstruction:
    """Coerce a flat string or structured step into a RecipeInstruction."""
    if isinstance(instruction, str):
        return RecipeInstruction(text=instruction)
    if isinstance(instruction, RecipeInstructionInput):
        instruction = instruction.model_dump(exclude_none=True)
    return RecipeInstruction(**instruction)


_REF_NAMESPACE = uuid.uuid5(
    uuid.NAMESPACE_URL, "mealie-mcp/recipe-ingredient-reference"
)


def _slugify(name: str) -> str:
    """Best-effort Mealie-style slug, used to fill an omitted organizer slug."""
    slug = name.strip().lower()
    for umlaut, ascii_ in (("ä", "a"), ("ö", "o"), ("ü", "u"), ("ß", "ss")):
        slug = slug.replace(umlaut, ascii_)
    return re.sub(r"[^a-z0-9]+", "-", slug).strip("-")


def _organizer_payload(org: OrganizerRef) -> Dict[str, Any]:
    """Map an OrganizerRef to the {id, name, slug} Mealie requires for tags/tools.

    Mealie requires a slug on every tag/tool reference; derive one from the name
    when the caller omits it (Mealie links the organizer by its id, so the exact
    slug only needs to be present).
    """
    return {"id": org.id, "name": org.name, "slug": org.slug or _slugify(org.name)}


def _coerce_reference_id(value: Optional[str]) -> Optional[str]:
    """Return a UUID v4 string for an ingredient referenceId.

    Mealie validates instruction ingredientReferences as UUID **v4**. An
    existing v4 UUID passes through unchanged; anything else (a non-UUID, or a
    UUID of another version) is mapped to a stable v4 UUID derived from it — a
    uuid5 hash with the version/variant bits forced to 4/RFC-4122. It is
    deterministic, so the same caller-supplied id used on an ingredient and on
    an instruction step resolves to the same v4 UUID and keeps the link intact.
    """
    if not value:
        return value
    try:
        existing = uuid.UUID(str(value))
        if existing.version == 4:
            return str(existing)
    except (ValueError, AttributeError, TypeError):
        pass
    return str(uuid.UUID(int=uuid.uuid5(_REF_NAMESPACE, str(value)).int, version=4))


def _normalize_references(
    ingredients: List[RecipeIngredient], instructions: List[RecipeInstruction]
) -> None:
    """Coerce every ingredient referenceId and instruction link to a UUID."""
    for ingredient in ingredients:
        if ingredient.referenceId:
            ingredient.referenceId = _coerce_reference_id(ingredient.referenceId)
    for step in instructions:
        for ref in [*step.ingredientReferences, *(step.noteReferences or [])]:
            if ref.referenceId:
                ref.referenceId = _coerce_reference_id(ref.referenceId)


def _carry_over_ingredient_links(
    existing: List[Dict[str, Any]], updated: List[Dict[str, Any]]
) -> None:
    """Keep substitutions and recipe links the caller did not restate.

    An updated ingredient whose referenceId matches an existing one inherits
    that ingredient's substitutions and referencedRecipe when it leaves them
    unset, so rewriting a recipe's ingredients does not silently drop them.
    """
    by_ref = {i["referenceId"]: i for i in existing if i.get("referenceId")}
    for ingredient in updated:
        previous = by_ref.get(ingredient.get("referenceId"))
        if previous is None:
            continue
        for key in ("substitutions", "referencedRecipe"):
            if ingredient.get(key) is None and previous.get(key) is not None:
                ingredient[key] = previous[key]


def _require_text(value: str, label: str) -> None:
    if not value.strip():
        raise ValueError(f"{label} cannot be empty")


MAX_DURATION_SECONDS = 2**31 - 1


def _require_duration(value: Any, label: str) -> None:
    if (
        isinstance(value, bool)
        or not isinstance(value, int)
        or not 0 <= value <= MAX_DURATION_SECONDS
    ):
        raise ValueError(f"{label} must be a whole number of seconds from 0")


def _recipe_changes(
    *,
    ingredients: Optional[List[Union[str, RecipeIngredientInput]]] = None,
    instructions: Optional[List[Union[str, RecipeInstructionInput]]] = None,
    tags: Optional[List[OrganizerRef]] = None,
    tools: Optional[List[OrganizerRef]] = None,
    notes: Optional[List[RecipeNoteInput]] = None,
    nutrition: Optional[RecipeNutritionInput] = None,
    settings: Optional[RecipeSettingsInput] = None,
    **fields: Any,
) -> Dict[str, Any]:
    """Validate and serialize caller content before any creation request."""
    field_names = {
        "name": "name",
        "description": "description",
        "org_url": "orgURL",
        "total_time": "totalTime",
        "prep_time": "prepTime",
        "cook_time": "cookTime",
        "perform_time": "performTime",
        "total_time_seconds": "totalTimeSeconds",
        "prep_time_seconds": "prepTimeSeconds",
        "perform_time_seconds": "performTimeSeconds",
        "recipe_yield": "recipeYield",
        "servings": "recipeServings",
    }
    changes = {
        field_names[key]: value for key, value in fields.items() if value is not None
    }
    # Mealie 3.29 displays structured duration and free text together. An explicit
    # text replacement must clear only that duration; unrelated times stay intact.
    for field in ("totalTime", "prepTime", "performTime"):
        if field in changes:
            changes.setdefault(field + "Seconds", None)
    if "name" in changes:
        _require_text(changes["name"], "Recipe name")
    if "recipeServings" in changes and not math.isfinite(changes["recipeServings"]):
        raise ValueError("Servings must be finite")
    for key in ("totalTimeSeconds", "prepTimeSeconds", "performTimeSeconds"):
        if changes.get(key) is not None:
            _require_duration(changes[key], key)
    built_ingredients = [_build_ingredient(i) for i in ingredients or []]
    built_instructions = [_build_instruction(i) for i in instructions or []]
    _normalize_references(built_ingredients, built_instructions)
    if ingredients is not None:
        changes["recipeIngredient"] = [
            i.model_dump(exclude_none=True, exclude_unset=True, exclude={"display"})
            for i in built_ingredients
        ]
    if instructions is not None:
        changes["recipeInstructions"] = [
            i.model_dump(exclude_none=True, exclude_unset=True) for i in built_instructions
        ]
    if tags is not None:
        changes["tags"] = [_organizer_payload(t) for t in tags]
    if tools is not None:
        changes["tools"] = [_organizer_payload(t) for t in tools]
    if notes is not None:
        changes["notes"] = [n.model_dump(exclude_none=True) for n in notes]
        for note in changes["notes"]:
            if "referenceId" in note:
                note["referenceId"] = _coerce_reference_id(note["referenceId"])
    if nutrition is not None:
        # Only the fields given; merged into the current values on write.
        changes["nutrition"] = nutrition.model_dump(include=nutrition.model_fields_set)
    if nutrition is not None or settings is not None:
        # Nutrition is hidden in the UI unless showNutrition is on; an explicit
        # settings toggle still wins.
        changes["settings"] = {
            **({"showNutrition": True} if nutrition is not None else {}),
            **(settings.model_dump(exclude_none=True) if settings else {}),
        }
    return changes


def _compose_recipe(
    current: Dict[str, Any], changes: Dict[str, Any]
) -> Dict[str, Any]:
    """Preserve fetched fields, replacing content but merging nutrition and settings."""
    recipe = deepcopy(current)
    recipe.setdefault("nutrition", {})
    recipe.update(deepcopy(changes))
    for key in ("nutrition", "settings"):
        if key in changes:
            recipe[key] = {**deepcopy(current.get(key) or {}), **changes[key]}
    if "recipeIngredient" in changes:
        _carry_over_ingredient_links(
            current.get("recipeIngredient") or [], recipe["recipeIngredient"]
        )
    return recipe


@contextmanager
def _created_recipe_stage(slug: str, stage: str):
    """Expose recovery information only to the caller, never to logs."""
    try:
        with tool_error_boundary("Error completing created recipe"):
            yield
    except ToolError as error:
        raise ToolError(
            json.dumps(
                {
                    "message": (
                        "Recipe was created; inspect it and resume using its slug "
                        "instead of creating it again."
                    ),
                    "created_slug": slug,
                    "stage": stage,
                    "detail": str(error),
                }
            )
        ) from None


def _create_populated_recipe(
    mealie: MealieFetcher,
    name: str,
    changes: Dict[str, Any],
    image_url: Optional[str] = None,
) -> Dict[str, Any]:
    _require_text(name, "Recipe name")
    if image_url is not None:
        TypeAdapter(AnyHttpUrl).validate_python(image_url)
    slug = mealie.create_recipe(name)
    with _created_recipe_stage(slug, "fetch"):
        current = mealie.get_recipe(slug)
    with _created_recipe_stage(slug, "populate"):
        updated = mealie.update_recipe(slug, _compose_recipe(current, changes))
    if image_url is not None:
        with _created_recipe_stage(slug, "image"):
            mealie.scrape_recipe_image_from_url(slug, image_url)
        with _created_recipe_stage(slug, "fetch_image"):
            updated = mealie.get_recipe(slug)
    return updated


def _update_summary(
    slug: str, result: Any, updated_fields: List[str], **extra: Any
) -> Dict[str, Any]:
    """Compact confirmation of a recipe write, instead of the full recipe."""
    recipe = result if isinstance(result, dict) else {}
    return {
        "success": True,
        "slug": recipe.get("slug") or slug,
        "name": recipe.get("name"),
        "updated_fields": updated_fields,
        **extra,
    }


def _organizer_names(recipe: Any, key: str) -> List[str]:
    items = recipe.get(key) if isinstance(recipe, dict) else None
    return [item.get("name") for item in items or [] if isinstance(item, dict)]


def _patch_recipe_metadata(
    mealie: MealieFetcher, slug: str, recipe_data: Dict[str, Any]
) -> Any:
    patch = dict(recipe_data)
    if "settings" in patch:
        # Mealie drops some toggles omitted from a settings PATCH and
        # replaces the whole nutrition object, so send complete objects
        # built from the recipe's current ones
        current = mealie.get_recipe(slug)
        for key in ("nutrition", "settings"):
            if key in patch:
                patch[key] = {**(current.get(key) or {}), **patch[key]}
    return mealie.patch_recipe(slug, patch)


def register_recipe_tools(mcp: FastMCP, mealie: MealieFetcher) -> None:
    """Register all recipe-related tools with the MCP server."""

    @mcp.tool()
    def get_recipes(
        search: Optional[str] = None,
        page: Optional[int] = None,
        per_page: Optional[int] = None,
        categories: Optional[List[str]] = None,
        tags: Optional[List[str]] = None,
        require_all_tags: Optional[bool] = None,
        require_all_categories: Optional[bool] = None,
        query_filter: Optional[str] = None,
        order_by: Optional[str] = None,
        order_direction: Literal["asc", "desc"] = "desc",
        cookbook: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Provides a paginated list of recipes with optional filtering.

        IMPORTANT: When filtering by tags or categories, you MUST use slugs or UUIDs, NOT display names!
        - ✅ Correct: tags=["quick-meals", "vegetarian"]
        - ❌ Wrong: tags=["Quick Meals", "Vegetarian"]

        Use get_tags() or get_categories() first to find the correct slugs.

        Args:
            search: Filters recipes by name or description.
            page: Page number for pagination.
            per_page: Number of items per page.
            categories: Filter by category SLUGS (e.g., ["breakfast", "dinner"]).
            tags: Filter by tag SLUGS or UUIDs (e.g., ["quick", "healthy"]).
            require_all_tags: If True, recipe must have ALL specified tags (AND). Default False (OR).
            require_all_categories: If True, recipe must have ALL specified categories (AND).
            query_filter: Mealie query filter on recipe fields, e.g.
                "totalTimeSeconds <= 1800" for recipes ready within 30 minutes,
                "rating >= 4", or both joined with AND. Time fields are
                totalTimeSeconds, prepTimeSeconds, and performTimeSeconds
                (Mealie 3.29+); recipes without a structured time never match.
            order_by: Field to sort by, e.g. "totalTimeSeconds", "rating",
                "createdAt", or "lastMade".
            order_direction: "asc" or "desc".
            cookbook: Cookbook slug or ID; returns only the recipes that
                cookbook's filter matches (see get_cookbooks).

        Returns:
            Dict[str, Any]: Recipe summaries with details like ID, name, description, and image information.
        """
        with tool_error_boundary("Error fetching recipes"):
            return mealie.get_recipes(
                search=search,
                page=page,
                per_page=per_page,
                categories=categories,
                tags=tags,
                require_all_tags=require_all_tags,
                require_all_categories=require_all_categories,
                query_filter=query_filter,
                order_by=order_by,
                order_direction=order_direction,
                cookbook=cookbook,
            )

    @mcp.tool()
    def get_recipe(slug: str, concise: bool = False) -> Dict[str, Any]:
        """Retrieve a recipe, optionally returning only a concise summary.

        Args:
            slug: The unique text identifier for the recipe, typically found in recipe URLs
                or from get_recipes results.
            concise: Return essential fields for meal planning instead of full
                ingredients, instructions, nutrition, notes, and metadata.

        Returns:
            Dict[str, Any]: Full recipe details by default, or a concise summary.
        """
        with tool_error_boundary("Error fetching recipe"):
            recipe_json = mealie.get_recipe(slug)
            if not concise:
                return recipe_json
            recipe = Recipe.model_validate(
                {**recipe_json, "lastMade": mealie.get_recipe_last_made(slug)}
            )
            return recipe.model_dump(
                include={
                    "name",
                    "slug",
                    "recipeServings",
                    "recipeYieldQuantity",
                    "recipeYield",
                    "totalTime",
                    "totalTimeSeconds",
                    "prepTimeSeconds",
                    "performTimeSeconds",
                    "rating",
                    "orgURL",
                    "tags",
                    "tools",
                    "recipeIngredient",
                    "lastMade",
                },
                exclude_none=True,
            )

    @mcp.tool()
    def import_recipe_from_url(
        url: str, include_tags: bool = False
    ) -> Dict[str, Any]:
        """Import a recipe into Mealie by scraping a URL.

        Prefer this for ordinary recipe webpages.

        Uses Mealie's server-side scraper (the `recipe-scrapers` library), which
        has built-in adapters for many recipe sites and falls back to
        JSON-LD/Schema.org parsing for sites without a dedicated adapter.
        Mealie may fall back to AI when configured. Coverage varies by Mealie
        version; URLs Mealie cannot parse return an error.

        The created recipe is fetched and returned so the caller can verify the
        scrape result. Some sources (notably paywalled URLs that redirect) can
        cause the scraper to land on the wrong page and silently return the
        wrong recipe — always confirm the returned `name` matches what was
        requested.

        Args:
            url: Source URL of the recipe to import.
            include_tags: If True, import tags Mealie extracts from the source.
                Defaults to False.

        Returns:
            Dict[str, Any]: The created recipe, including slug, name,
            ingredients, and instructions.

        If fetching the imported recipe fails, the error includes created_slug
        and stage so the recipe can be retrieved without importing it again.
        """
        with tool_error_boundary("Error importing recipe from URL"):
            slug = mealie.import_recipe_from_url(url, include_tags=include_tags)
            with _created_recipe_stage(slug, "fetch"):
                return mealie.get_recipe(slug)

    @mcp.tool()
    def create_recipe(
        name: str,
        description: Optional[str] = None,
        org_url: Optional[str] = None,
        total_time: Optional[str] = None,
        prep_time: Optional[str] = None,
        cook_time: Optional[str] = None,
        perform_time: Optional[str] = None,
        total_time_seconds: Optional[int] = None,
        prep_time_seconds: Optional[int] = None,
        perform_time_seconds: Optional[int] = None,
        recipe_yield: Optional[str] = None,
        servings: Optional[float] = None,
        image_url: Optional[str] = None,
        ingredients: Optional[List[Union[str, RecipeIngredientInput]]] = None,
        instructions: Optional[List[Union[str, RecipeInstructionInput]]] = None,
        tags: Optional[List[OrganizerRef]] = None,
        tools: Optional[List[OrganizerRef]] = None,
        notes: Optional[List[RecipeNoteInput]] = None,
        nutrition: Optional[RecipeNutritionInput] = None,
        settings: Optional[RecipeSettingsInput] = None,
        ) -> Dict[str, Any]:
        """Create a recipe and populate all of its content in one call.

        Use when the recipe is already composed into ingredients and instructions.
        Only name is required. Provide ingredients and instructions for a basic
        recipe, or include metadata, nutrition, and display settings for a
        complete recipe. Omitted or null fields keep Mealie's defaults; empty
        lists clear those fields. An image_url is scraped after content is saved.

        Ingredients and instructions each accept either a plain string or a
        structured object:

        - An ingredient string (e.g. "200 g basmati rice") is stored as a text
          note. Use parse_ingredients explicitly for quantity/unit/food.
        - An ingredient object can set quantity, note, title, an existing
          Mealie unit/food (by id and name), a referenceId for step links, and
          substitutions (each a substituteFoodId of an existing food, a note, or
          both) that Mealie shows as "may be replaced by".
        - An instruction string is the step text; an instruction object can
          also carry a summary (heading shown in place of "Step N"), a title
          (section banner above the step), ingredientReferences for
          cook-mode highlights, and noteReferences to show a recipe note on
          that step (match the referenceId given to the note), and
          durationSeconds for how long the step takes (Mealie 3.30+).

        Args:
            name: The name of the new recipe.
            description: Recipe description.
            org_url: Source URL for the recipe (shown as a link in the Mealie UI).
            total_time: Total time as free text, e.g. "35 min".
            prep_time: Preparation time, same format as total_time.
            cook_time: Cooking time, same format as total_time.
            perform_time: Hands-on/active time, same format as total_time.
            total_time_seconds: Structured total time in seconds (Mealie 3.29+),
                used by time filters such as "totalTimeSeconds <= 1800". Set it
                alongside total_time; Mealie shows the free text when present.
            prep_time_seconds: Structured preparation time in seconds.
            perform_time_seconds: Structured hands-on time in seconds.
            recipe_yield: Yield as free text, e.g. "4 Portionen".
            servings: Number of servings (numeric).
            image_url: URL of an image to scrape and set as the recipe image.
            ingredients: Ingredient strings and/or structured ingredient objects.
            instructions: Instruction strings and/or structured instruction objects.
            tags: Existing Mealie tags (id+name) to assign; look up with get_tags.
            tools: Existing Mealie tools (id+name) to assign; look up with get_tools.
            notes: Entries for the recipe's Notes panel, each a title and text,
                plus an optional referenceId for steps to link to.
            nutrition: Per-serving macros (calories, proteinContent,
                carbohydrateContent, fatContent, ...) as numbers without units:
                calories in kcal, sodium and cholesterol in mg, the rest in
                grams. Also turns on the recipe's showNutrition setting.
            settings: Display toggles to override on the new recipe. Only the
                toggles you pass are changed; the rest keep the defaults Mealie
                seeds from the household preferences. Set showAssets here when
                you know you are about to attach a file.
            notes: Recipe notes (tips, substitutions, storage advice), each a
                text with an optional title.

        Returns:
            Dict[str, Any]: The created recipe details.

        If a later API step fails, the error includes created_slug and stage.
        Inspect that recipe and resume the failed step instead of creating again.
        """
        with tool_error_boundary("Error creating recipe"):
            changes = _recipe_changes(
                description=description,
                org_url=org_url,
                total_time=total_time,
                prep_time=prep_time,
                cook_time=cook_time,
                perform_time=perform_time,
                total_time_seconds=total_time_seconds,
                prep_time_seconds=prep_time_seconds,
                perform_time_seconds=perform_time_seconds,
                recipe_yield=recipe_yield,
                servings=servings,
                ingredients=ingredients,
                instructions=instructions,
                tags=tags,
                tools=tools,
                notes=notes,
                nutrition=nutrition,
                settings=settings,
            )
            return _create_populated_recipe(mealie, name, changes, image_url)

    @mcp.tool()
    def update_recipe(
        slug: str,
        name: Optional[str] = None,
        description: Optional[str] = None,
        recipe_yield: Optional[str] = None,
        servings: Optional[float] = None,
        total_time: Optional[str] = None,
        prep_time: Optional[str] = None,
        cook_time: Optional[str] = None,
        perform_time: Optional[str] = None,
        total_time_seconds: Optional[int] = None,
        prep_time_seconds: Optional[int] = None,
        perform_time_seconds: Optional[int] = None,
        org_url: Optional[str] = None,
        tags: Optional[List[OrganizerRef]] = None,
        tools: Optional[List[OrganizerRef]] = None,
        notes: Optional[List[RecipeNoteInput]] = None,
        nutrition: Optional[RecipeNutritionInput] = None,
        settings: Optional[RecipeSettingsInput] = None,
        ingredients: Optional[List[Union[str, RecipeIngredientInput]]] = None,
        instructions: Optional[List[Union[str, RecipeInstructionInput]]] = None,
        return_recipe: bool = False,
    ) -> Dict[str, Any]:
        """Partially update a recipe (only updates provided fields).

        Omitted or null fields are unchanged. Provided ingredient/instruction
        lists replace those fields; empty lists clear them. Content changes use
        a read-merge-write to preserve other recipe fields; metadata-only changes
        use PATCH. Setting total_time, prep_time, or perform_time clears the
        corresponding structured duration in Mealie 3.29 and later.

        Args:
            slug: The unique text identifier for the recipe to be updated.
            name: New name for the recipe.
            description: New description for the recipe.
            recipe_yield: Yield as free text, e.g. "4 Portionen".
            servings: Number of servings (numeric).
            total_time: Total time as free text, e.g. "35 min".
            prep_time: Preparation time, same format as total_time.
            cook_time: Cooking time, same format as total_time.
            perform_time: Hands-on/active time, same format as total_time.
            total_time_seconds: Structured total time in seconds (Mealie 3.29+),
                used by time filters such as "totalTimeSeconds <= 1800". Set it
                alongside total_time; Mealie shows the free text when present.
            prep_time_seconds: Structured preparation time in seconds.
            perform_time_seconds: Structured hands-on time in seconds.
            org_url: Source URL for the recipe (shown as a link in the Mealie UI).
            tags: Existing Mealie tags (id+name) to set; look up with get_tags.
            tools: Existing Mealie tools (id+name) to set; look up with get_tools.
            notes: The full list of entries for the recipe's Notes panel, each a
                title and text. Replaces the existing notes, so to add a note
                read the current ones with get_recipe first and pass them
                together with the new one; [] removes all notes. Keep each
                note's referenceId so steps that link to it stay linked.
            nutrition: Per-serving macros (calories, proteinContent,
                carbohydrateContent, fatContent, ...) as numbers without units:
                calories in kcal, sodium and cholesterol in mg, the rest in
                grams. Only the fields given change; null clears one. Also turns
                on the recipe's showNutrition setting so Mealie displays them.
            settings: Display toggles to change, e.g. showAssets to make an
                uploaded asset visible in the UI, or showNutrition to reveal
                stored nutrition. Only the toggles you pass are changed: the
                current settings are read first and merged, because Mealie does
                not reliably preserve toggles left out of a settings PATCH.
            ingredients: Ingredient strings and/or structured objects, as in
                create_recipe. Replaces the ingredient list when provided. A
                structured ingredient whose referenceId matches an existing one
                keeps that ingredient's substitutions and linked recipe unless
                it sets substitutions itself ([] removes them).
            instructions: Step strings and/or structured objects, as in
                create_recipe. Replaces the instruction list when provided.
            return_recipe: Return the full updated recipe instead of a compact
                {success, slug, name, updated_fields} summary. Leave False
                unless you need to inspect the result; use the returned slug
                for later calls, as a rename can change it.

        Returns:
            Dict[str, Any]: A compact summary, or the full updated recipe when
            return_recipe is True.
        """
        with tool_error_boundary("Error updating recipe"):
            recipe_data = _recipe_changes(
                name=name,
                description=description,
                recipe_yield=recipe_yield,
                servings=servings,
                total_time=total_time,
                prep_time=prep_time,
                cook_time=cook_time,
                perform_time=perform_time,
                total_time_seconds=total_time_seconds,
                prep_time_seconds=prep_time_seconds,
                perform_time_seconds=perform_time_seconds,
                org_url=org_url,
                tags=tags,
                tools=tools,
                notes=notes,
                nutrition=nutrition,
                settings=settings,
                ingredients=ingredients,
                instructions=instructions,
            )
            if not recipe_data:
                raise ValueError("At least one field must be provided to update")
            if ingredients is not None or instructions is not None:
                current = mealie.get_recipe(slug)
                result = mealie.update_recipe(
                    slug, _compose_recipe(current, recipe_data)
                )
            else:
                result = _patch_recipe_metadata(mealie, slug, recipe_data)
            if return_recipe:
                return result
            return _update_summary(slug, result, list(recipe_data))

    @mcp.tool()
    def add_recipe_note(slug: str, text: str, title: str = "") -> Dict[str, Any]:
        """Append one note to a recipe, keeping its existing notes.

        Use for adding a tip, substitution, or storage advice without having to
        resend the other notes. To edit, reorder, or delete notes, pass the
        complete list to update_recipe instead.

        Args:
            slug: The unique text identifier for the recipe.
            text: The note body. Markdown is rendered by Mealie.
            title: Optional heading for the note, e.g. "Storage".

        Returns:
            Dict[str, Any]: The updated recipe details.
        """
        with tool_error_boundary("Error adding recipe note"):
            _require_text(slug, "Recipe slug")
            _require_text(text, "Note text")
            note = RecipeNoteInput(title=title, text=text).model_dump(exclude_none=True)
            current = mealie.get_recipe(slug).get("notes") or []
            return mealie.patch_recipe(slug, {"notes": [*current, note]})

    @mcp.tool()
    def duplicate_recipe(slug: str, name: Optional[str] = None) -> Dict[str, Any]:
        """Duplicate an existing recipe, creating a copy with a new slug.

        Args:
            slug: The unique text identifier for the recipe to duplicate.
            name: Optional new name for the duplicate (if not provided, uses original name with copy indicator).

        Returns:
            Dict[str, Any]: The newly created duplicate recipe details.
        """
        with tool_error_boundary("Error duplicating recipe"):
            return mealie.duplicate_recipe(slug, name)

    @mcp.tool()
    def mark_recipe_last_made(slug: str, return_recipe: bool = False) -> Dict[str, Any]:
        """Mark a recipe as having been made today (updates last made timestamp).

        Args:
            slug: The unique text identifier for the recipe.
            return_recipe: Return the full updated recipe instead of a compact
                summary.

        Returns:
            Dict[str, Any]: A compact summary, or the full updated recipe when
            return_recipe is True.
        """
        with tool_error_boundary("Error updating recipe last made"):
            result = mealie.update_recipe_last_made(slug)
            if return_recipe:
                return result
            return _update_summary(slug, result, ["lastMade"])

    @mcp.tool()
    def rate_recipe(
        slug: str,
        rating: Optional[Annotated[float, Field(ge=0, le=5)]] = None,
        is_favorite: Optional[bool] = None,
    ) -> Dict[str, Any]:
        """Set your star rating and/or favorite flag on a recipe.

        Ratings belong to the API key's user; the recipe's rating field is the
        household-wide average. Leave an argument out to keep its current value.

        Args:
            slug: The unique text identifier for the recipe.
            rating: Stars from 0 to 5; half stars such as 4.5 are allowed.
            is_favorite: True to add to favorites, False to remove.

        Returns:
            Dict[str, Any]: {success, slug} plus the rating and isFavorite set.
        """
        with tool_error_boundary("Error rating recipe"):
            return mealie.rate_recipe(slug, rating=rating, is_favorite=is_favorite)

    @mcp.tool()
    def get_my_recipe_ratings() -> Dict[str, Any]:
        """List your recipe ratings and favorites.

        Returns:
            Dict[str, Any]: {"ratings": [{recipeId, rating, isFavorite}, ...]}.
            Use get_recipes with query_filter 'id IN [...]' or get_recipe to
            resolve recipe names.
        """
        with tool_error_boundary("Error fetching recipe ratings"):
            return mealie.get_my_ratings()

    @mcp.tool()
    def set_recipe_image_from_url(slug: str, image_url: str) -> Dict[str, Any]:
        """Set a recipe's image by scraping it from a URL.

        Args:
            slug: The unique text identifier for the recipe.
            image_url: URL of the image to scrape and use as the recipe image.

        Returns:
            Dict[str, Any]: Confirmation that the image was set.
        """
        with tool_error_boundary("Error setting recipe image from URL"):
            return mealie.scrape_recipe_image_from_url(slug, image_url)

    @mcp.tool()
    def upload_recipe_image_file(
        slug: str, image_path: str, extension: Optional[str] = None
    ) -> Dict[str, Any]:
        """Upload an image file for a recipe.

        Attach a photo to an existing recipe; this does not extract recipe text
        from the image or create a new recipe.
        Args:
            slug: The unique text identifier for the recipe.
            image_path: Local file path to the image to upload.
            extension: Image extension such as "jpg". Derived from image_path when omitted.

        Returns:
            Dict[str, Any]: Confirmation that the image was uploaded.
        """
        with tool_error_boundary("Error uploading recipe image"):
            import os

            if not os.path.exists(image_path):
                raise ValueError("Image file not found")

            with open(image_path, "rb") as f:
                image_data = f.read()

            filename = os.path.basename(image_path)
            return mealie.upload_recipe_image(slug, image_data, filename, extension)

    @mcp.tool()
    def upload_recipe_asset_file(
        slug: str,
        asset_path: str,
        name: Optional[str] = None,
        icon: Optional[str] = None,
        extension: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Upload an asset file (document, PDF, etc.) for a recipe.

        Args:
            slug: The unique text identifier for the recipe.
            asset_path: Local file path to the asset to upload.
            name: Display name for the asset. Derived from the file name when omitted.
            icon: Material Design icon name, for example "mdi-file-pdf-box".
            extension: Asset extension such as "pdf". Derived from asset_path when omitted.

        Returns:
            Dict[str, Any]: Details of the uploaded asset.
        """
        with tool_error_boundary("Error uploading recipe asset"):
            import os

            if not os.path.exists(asset_path):
                raise ValueError("Asset file not found")

            with open(asset_path, "rb") as f:
                asset_data = f.read()

            filename = os.path.basename(asset_path)
            return mealie.upload_recipe_asset(
                slug, asset_data, filename, name=name, icon=icon, extension=extension
            )

    @mcp.tool()
    def add_recipe_tags(
        slug: str, tags: List[str], return_recipe: bool = False
    ) -> Dict[str, Any]:
        """Add one or more tags to a recipe, keeping any tags it already has.

        Unlike update_recipe_categories_and_tags (which replaces the whole tag list), this is
        additive: existing tags are preserved. Tag names are matched
        case-insensitively against the recipe's current tags and against
        Mealie's existing tags; any name with no match is created as a new
        tag automatically, so there's no need to call get_tags() first.

        Args:
            slug: The unique text identifier for the recipe.
            tags: Tag names to add, e.g. ["Quick", "Healthy"]. An empty list
                is rejected with an error rather than treated as a no-op.
            return_recipe: Return the full updated recipe instead of a compact
                summary listing the recipe's tags.

        Returns:
            Dict[str, Any]: A compact summary (including the resulting tag
            names), or the full updated recipe when return_recipe is True.
        """
        with tool_error_boundary("Error adding recipe tags"):
            result = mealie.add_recipe_tags(slug, tags)
            if return_recipe:
                return result
            return _update_summary(
                slug, result, ["tags"], tags=_organizer_names(result, "tags")
            )

    @mcp.tool()
    def update_recipe_categories_and_tags(
        slug: str,
        category_ids: Optional[List[str]] = None,
        tag_ids: Optional[List[str]] = None,
        return_recipe: bool = False,
    ) -> Dict[str, Any]:
        """Update categories and/or tags for a recipe in a single API call.
        Use get_categories() and get_tags() first to find valid IDs.
        Passing an empty list for either field will clear it; omitting (None) leaves it unchanged.

        Args:
            slug: The unique text identifier for the recipe.
            category_ids: List of category UUIDs to assign (omit to leave unchanged).
            tag_ids: List of tag UUIDs to assign (omit to leave unchanged).
            return_recipe: Return the full updated recipe instead of a compact
                summary listing the resulting category and tag names.

        Returns:
            Dict[str, Any]: A compact summary, or the full updated recipe when
            return_recipe is True.
        """
        with tool_error_boundary("Error updating recipe categories and tags"):
            result = mealie.set_recipe_categories_and_tags(
                slug, category_ids=category_ids, tag_ids=tag_ids
            )
            if return_recipe:
                return result
            fields = {}
            if category_ids is not None:
                fields["recipeCategory"] = _organizer_names(result, "recipeCategory")
            if tag_ids is not None:
                fields["tags"] = _organizer_names(result, "tags")
            return _update_summary(slug, result, list(fields), **fields)

    @mcp.tool()
    def delete_recipe(slug: str) -> Dict[str, Any]:
        """Delete a recipe permanently.

        Args:
            slug: The unique text identifier for the recipe to delete.

        Returns:
            Dict[str, Any]: Confirmation of deletion.
        """
        with tool_error_boundary("Error deleting recipe"):
            return mealie.delete_recipe(slug)

from typing import Any, Dict, List, Optional

from pydantic import BaseModel, ConfigDict, Field


class IngredientUnit(BaseModel):
    id: Optional[str] = None
    name: str
    pluralName: Optional[str] = None
    description: str = ""
    extras: Optional[Dict[str, Any]] = None
    standardQuantity: Optional[float] = None
    standardUnit: Optional[str] = None
    fraction: bool = True
    abbreviation: str = ""
    pluralAbbreviation: Optional[str] = ""
    useAbbreviation: bool = False
    aliases: List[Any] = Field(default_factory=list)
    createdAt: Optional[str] = None
    updatedAt: Optional[str] = None


class IngredientFood(BaseModel):
    id: Optional[str] = None
    name: str
    pluralName: Optional[str] = None
    description: str = ""
    extras: Optional[Dict[str, Any]] = None
    labelId: Optional[str] = None
    label: Optional[Any] = None
    aliases: List[Any] = Field(default_factory=list)
    substitutions: List[Dict[str, Any]] = Field(default_factory=list)
    householdsWithIngredientFood: List[str] = Field(default_factory=list)
    createdAt: Optional[str] = None
    updatedAt: Optional[str] = None


class RecipeIngredient(BaseModel):
    # Version-dependent ingredient flags: preserve when supplied, omit when absent.
    isFood: Optional[bool] = None
    disableAmount: Optional[bool] = None
    quantity: Optional[float] = Field(default=None, allow_inf_nan=False)
    unit: Optional[IngredientUnit] = None
    food: Optional[IngredientFood] = None
    note: Optional[str] = None
    display: Optional[str] = None
    title: Optional[str] = None
    originalText: Optional[str] = None
    referencedRecipe: Optional[Dict[str, Any]] = None
    substitutions: List[Dict[str, Any]] = Field(default_factory=list)
    referenceId: Optional[str] = None


class IngredientReference(BaseModel):
    referenceId: Optional[str] = None


class RecipeInstruction(BaseModel):
    id: Optional[str] = None
    title: Optional[str] = None
    summary: Optional[str] = None
    text: str
    ingredientReferences: List[IngredientReference] = Field(default_factory=list)
    noteReferences: List[IngredientReference] = Field(default_factory=list)
    durationSeconds: Optional[int] = None


class RecipeNutrition(BaseModel):
    """Per-serving nutrition values.

    Mealie stores every value as a string holding a bare number, without a unit
    suffix: calories in kcal, sodium and cholesterol in milligrams, everything
    else in grams. Numbers are accepted and converted to strings.

    Mealie replaces the whole nutrition object on write, so omitted keys are
    cleared rather than preserved.
    """

    model_config = ConfigDict(coerce_numbers_to_str=True)

    calories: Optional[str] = Field(default=None, description="Energy in kcal.")
    carbohydrateContent: Optional[str] = Field(
        default=None, description="Carbohydrates in grams."
    )
    cholesterolContent: Optional[str] = Field(
        default=None, description="Cholesterol in milligrams."
    )
    fatContent: Optional[str] = Field(default=None, description="Total fat in grams.")
    fiberContent: Optional[str] = Field(
        default=None, description="Dietary fiber in grams."
    )
    proteinContent: Optional[str] = Field(default=None, description="Protein in grams.")
    saturatedFatContent: Optional[str] = Field(
        default=None, description="Saturated fat in grams."
    )
    sodiumContent: Optional[str] = Field(
        default=None, description="Sodium in milligrams."
    )
    sugarContent: Optional[str] = Field(default=None, description="Sugars in grams.")
    transFatContent: Optional[str] = Field(
        default=None, description="Trans fat in grams."
    )
    unsaturatedFatContent: Optional[str] = Field(
        default=None, description="Unsaturated fat in grams."
    )


class RecipeSettingsInput(BaseModel):
    """Display toggles accepted by the create/update recipe tools.

    Every field is optional: only the toggles you pass are changed, the rest
    keep their current value. Mealie seeds a new recipe's settings from the
    household preferences (`recipeShowAssets`, `recipeShowNutrition`, and
    friends), so the defaults differ per instance.
    """

    public: Optional[bool] = Field(
        default=None,
        description="Make the recipe readable without logging in.",
    )
    showNutrition: Optional[bool] = Field(
        default=None,
        description=(
            "Render the nutrition card. Nutrition values are stored either way, "
            "but stay hidden in the UI while this is false."
        ),
    )
    showAssets: Optional[bool] = Field(
        default=None,
        description=(
            "Render the assets card. Uploaded assets are stored either way, but "
            "stay hidden in the UI while this is false."
        ),
    )
    landscapeView: Optional[bool] = Field(
        default=None, description="Use the landscape recipe layout."
    )
    disableComments: Optional[bool] = Field(
        default=None, description="Hide the comments section."
    )
    disableAmount: Optional[bool] = Field(
        default=None,
        description=(
            "Hide ingredient quantities and units. Not present on every Mealie "
            "version; ignored where absent."
        ),
    )
    locked: Optional[bool] = Field(
        default=None, description="Prevent other users from editing the recipe."
    )


class RecipeSettings(BaseModel):
    public: bool = False
    showNutrition: bool = False
    showAssets: bool = False
    landscapeView: bool = False
    disableComments: bool = False
    disableAmount: bool = False
    locked: bool = False


class RecipeNote(BaseModel):
    """A free-form note shown under a recipe (tips, substitutions, storage).

    Mealie requires a title on every note but accepts an empty one, so the
    title defaults to "" for bare notes.
    """

    title: str = Field(
        default="", description='Optional heading, e.g. "Storage". May be empty.'
    )
    text: str = Field(description="The note body. Markdown is rendered by Mealie.")


class RecipeCategory(BaseModel):
    id: Optional[str] = None
    name: Optional[str] = None
    slug: Optional[str] = None


class RecipeTag(BaseModel):
    id: Optional[str] = None
    name: Optional[str] = None
    slug: Optional[str] = None


class RecipeTool(BaseModel):
    id: Optional[str] = None
    name: Optional[str] = None
    slug: Optional[str] = None
    householdsWithTool: List[str] = Field(default_factory=list)


class Recipe(BaseModel):
    id: Optional[str] = None
    userId: str
    householdId: str
    groupId: str
    name: Optional[str] = None
    slug: str
    image: Any = None
    recipeServings: Optional[float] = None
    recipeYieldQuantity: Optional[float] = 0
    recipeYield: Optional[str] = None
    totalTime: Optional[str] = None
    prepTime: Optional[str] = None
    cookTime: Optional[str] = None
    performTime: Optional[str] = None
    totalTimeSeconds: Optional[int] = None
    prepTimeSeconds: Optional[int] = None
    performTimeSeconds: Optional[int] = None
    description: Optional[str] = None
    recipeCategory: Optional[List[RecipeCategory]] = Field(default_factory=list)
    tags: Optional[List[RecipeTag]] = Field(default_factory=list)
    tools: List[RecipeTool] = Field(default_factory=list)
    rating: Optional[float] = None
    orgURL: Optional[str] = None
    dateAdded: Optional[str] = None
    dateUpdated: Optional[str] = None
    createdAt: Optional[str] = None
    updatedAt: Optional[str] = None
    lastMade: Optional[str] = None
    recipeIngredient: List[RecipeIngredient] = Field(default_factory=list)
    recipeInstructions: Optional[List[RecipeInstruction]] = Field(default_factory=list)
    nutrition: Optional[RecipeNutrition] = Field(default_factory=RecipeNutrition)
    settings: Optional[RecipeSettings] = Field(default_factory=RecipeSettings)
    assets: Optional[List[Any]] = Field(default_factory=list)
    notes: Optional[List[Any]] = Field(default_factory=list)
    extras: Optional[Dict[str, Any]] = Field(default_factory=dict)
    comments: Optional[List[Any]] = Field(default_factory=list)


class RecipeIngredientInput(BaseModel):
    """Structured ingredient accepted by the create/update recipe tools.

    A plain string is stored as a text note. Call parse_ingredients explicitly
    and reuse its structured quantity/unit/food objects for scalable amounts.
    Lists replace the whole collection: copy originalText, referencedRecipe and
    substitutions from get_recipe unchanged; omitted fields are lost. Keep each
    ingredient's referenceId too: update_recipe refuses a list that would leave
    a step linked to an ingredient that is no longer there.
    """

    originalText: Optional[str] = None
    referencedRecipe: Optional[Dict[str, Any]] = None
    substitutions: Optional[List[Dict[str, Any]]] = None
    # Version-dependent ingredient flags: preserve when supplied, omit when absent.
    isFood: Optional[bool] = None
    disableAmount: Optional[bool] = None

    referenceId: Optional[str] = Field(
        default=None,
        description=(
            "Id used to link instruction steps to this ingredient. Mealie stores "
            "it as a UUID v4; any string is accepted and non-v4 values are "
            "converted to a stable UUID v4 server-side. Reuse the same value on "
            "the step's ingredientReferences to keep the link."
        ),
    )
    quantity: Optional[float] = Field(
        default=None, allow_inf_nan=False, description="Numeric amount, e.g. 200."
    )
    unit: Optional[Dict[str, Any]] = Field(
        default=None,
        description=(
            "Existing Mealie unit object. Mealie requires both the id and the "
            'name, e.g. {"id": "<uuid>", "name": "gram"}.'
        ),
    )
    food: Optional[Dict[str, Any]] = Field(
        default=None,
        description=(
            "Existing Mealie food object. Mealie requires both the id and the "
            'name, e.g. {"id": "<uuid>", "name": "rice"}.'
        ),
    )
    note: Optional[str] = Field(
        default=None,
        description='Free-text qualifier shown after the food, e.g. "Basmati".',
    )
    title: Optional[str] = Field(
        default=None,
        description=(
            "Section heading (Mealie's 'Add Section'), shown above this "
            "ingredient. Set it on the first ingredient of a section only: the "
            "section runs until the next ingredient with a title. Reuse the "
            "name of the matching step section, e.g. 'Sauce'."
        ),
    )


class RecipeInstructionInput(BaseModel):
    """Structured preparation step accepted by the create/update recipe tools.

    Pass a plain string instead of this object for a new step with no section
    title, ingredient links or timer. When update_recipe replaces the steps, a
    step object carrying its id from get_recipe keeps its current title,
    summary, ingredientReferences, noteReferences and durationSeconds for each
    of those fields it omits; pass "", [] or null to clear one.
    """

    id: Optional[str] = None
    noteReferences: Optional[List[IngredientReference]] = None

    text: str = Field(description="The instruction text for this step.")
    title: Optional[str] = Field(
        default=None,
        description=(
            "Section heading (Mealie's 'Add Section'), shown as a banner above "
            "this step; the 'Step N' label stays below it. Set it on the first "
            "step of a section only: the section runs until the next step with "
            "a title. Not a per-step heading: use summary for that."
        ),
    )
    summary: Optional[str] = Field(
        default=None,
        description=(
            "Per-step heading shown in place of this step's 'Step N' label. "
            "Not a section: use title for that. Mealie only renders the step "
            "number when this is empty."
        ),
    )
    ingredientReferences: Optional[List[IngredientReference]] = Field(
        default=None,
        description=(
            "referenceIds of the ingredients used in this step; must match the "
            "referenceId set on those ingredients (Mealie requires UUID v4 here; "
            "non-v4 values are converted to a stable UUID v4 server-side). "
            "Enables Mealie's cook-mode highlighting. On update_recipe, a step "
            "that keeps its id keeps its links when this is omitted; pass [] "
            "to remove them."
        ),
    )
    durationSeconds: Optional[int] = Field(
        default=None,
        ge=1,
        le=2147483647,
        description=(
            "Timer for this step in whole seconds, e.g. 900 for 15 minutes. "
            "Requires Mealie 3.30 or later. On update_recipe, a step that keeps "
            "its id from get_recipe keeps its timer when this is omitted; pass "
            "null to clear it."
        ),
    )


class OrganizerRef(BaseModel):
    """Reference to an existing Mealie tag, category, or tool.

    Look up ids with get_tags / get_categories / get_tools. Mealie requires
    both the id and the name.
    """

    id: str = Field(description="UUID of the existing organizer.")
    name: str = Field(description="Display name of the existing organizer.")
    slug: Optional[str] = Field(
        default=None, description="Optional slug; Mealie derives it when omitted."
    )

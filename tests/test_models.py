"""Tests for the Pydantic recipe models, including the typing fixes."""

import pytest
from conftest import BASE_RECIPE
from pydantic import ValidationError

from models.recipe import (
    OrganizerRef,
    Recipe,
    RecipeIngredientInput,
    RecipeIngredientSubstitutionInput,
    RecipeInstructionInput,
    RecipeNutrition,
)


def test_time_fields_accept_text():
    # Previously typed as int, which raised on textual times returned by Mealie.
    r = Recipe.model_validate(
        {
            **BASE_RECIPE,
            "totalTime": "35 Minutes",
            "prepTime": "10 min",
            "cookTime": "PT25M",
            "performTime": "20 Minuten",
        }
    )
    assert r.totalTime == "35 Minutes"
    assert r.cookTime == "PT25M"
    assert r.performTime == "20 Minuten"


def test_instruction_ingredient_references_are_objects():
    r = Recipe.model_validate(
        {
            **BASE_RECIPE,
            "recipeInstructions": [
                {"text": "Mix", "ingredientReferences": [{"referenceId": "abc"}]}
            ],
        }
    )
    assert r.recipeInstructions[0].ingredientReferences[0].referenceId == "abc"


def test_tags_tools_categories_are_objects():
    # Previously typed as list[str]; Mealie returns objects.
    r = Recipe.model_validate(
        {
            **BASE_RECIPE,
            "tags": [{"id": "t1", "name": "Quick", "slug": "quick"}],
            "tools": [
                {
                    "id": "k1",
                    "name": "Pfanne",
                    "slug": "pfanne",
                    "householdsWithTool": ["h1"],
                }
            ],
            "recipeCategory": [{"id": "c1", "name": "Dinner", "slug": "dinner"}],
        }
    )
    assert r.tags[0].name == "Quick"
    assert r.tools[0].householdsWithTool == ["h1"]
    assert r.recipeCategory[0].slug == "dinner"


def test_recipe_ingredient_input_serialisation():
    ing = RecipeIngredientInput(
        quantity=2,
        food={"id": "f1", "name": "egg"},
        unit={"id": "u1", "name": "piece"},
        note="large",
        title="Eggs",
        referenceId="r1",
    )
    dumped = ing.model_dump(exclude_none=True)
    assert dumped["food"] == {"id": "f1", "name": "egg"}
    assert dumped["referenceId"] == "r1"


def test_recipe_instruction_input_serialisation():
    step = RecipeInstructionInput(
        text="Do it", title="Step", ingredientReferences=[{"referenceId": "r1"}]
    )
    assert step.ingredientReferences[0].referenceId == "r1"


def test_instruction_reads_step_duration():
    r = Recipe.model_validate(
        {
            **BASE_RECIPE,
            "recipeInstructions": [
                {"text": "Simmer", "durationSeconds": 900},
                {"text": "Serve", "durationSeconds": None},
            ],
        }
    )
    assert r.recipeInstructions[0].durationSeconds == 900
    assert r.recipeInstructions[1].durationSeconds is None


def test_recipe_instruction_input_carries_duration():
    dumped = RecipeInstructionInput(text="Simmer", durationSeconds=900).model_dump(
        exclude_none=True
    )
    assert dumped["durationSeconds"] == 900
    assert "durationSeconds" not in RecipeInstructionInput(text="Serve").model_dump(
        exclude_none=True
    )


@pytest.mark.parametrize("value", [0, -60, 1.5, 2147483648, "ten minutes"])
def test_recipe_instruction_input_rejects_invalid_duration(value):
    with pytest.raises(ValidationError):
        RecipeInstructionInput(text="Simmer", durationSeconds=value)


def test_recipe_instruction_input_carries_summary():
    step = RecipeInstructionInput(text="Do it", summary="Prep")
    dumped = step.model_dump(exclude_none=True)
    assert dumped["summary"] == "Prep"
    # title stays independent of summary: the two render differently in Mealie
    assert "title" not in dumped


def test_organizer_ref_requires_id_and_name():
    org = OrganizerRef(id="t1", name="Quick")
    assert org.model_dump(exclude_none=True) == {"id": "t1", "name": "Quick"}


def test_recipe_ingredient_input_accepts_substitutions():
    ing = RecipeIngredientInput(
        note="buttermilk",
        substitutions=[
            {"substituteFoodId": "a1000001-0000-4000-8000-000000000009"},
            {"note": "milk with a squeeze of lemon"},
        ],
    )
    assert ing.model_dump(exclude_none=True)["substitutions"] == [
        {"substituteFoodId": "a1000001-0000-4000-8000-000000000009"},
        {"note": "milk with a squeeze of lemon"},
    ]


def test_substitution_input_requires_food_or_note():
    with pytest.raises(ValidationError):
        RecipeIngredientSubstitutionInput()
    with pytest.raises(ValidationError):
        RecipeIngredientSubstitutionInput(note="   ")


def test_recipe_round_trip_keeps_unmodelled_mealie_fields():
    recipe = Recipe.model_validate(
        {
            **BASE_RECIPE,
            "someFutureField": {"keep": True},
            "recipeIngredient": [
                {
                    "note": "Cos",
                    "referenceId": "a1000001-0000-4000-8000-000000000001",
                    "substitutions": [
                        {
                            "substituteFoodId": "a1000001-0000-4000-8000-000000000002",
                            "note": None,
                            "substituteFood": {"id": "x", "name": "Romaine"},
                        }
                    ],
                    "referencedRecipe": {"id": "r", "slug": "dressing"},
                    "anotherNewField": 1,
                }
            ],
        }
    )
    dumped = recipe.model_dump(exclude_none=True)
    ing = dumped["recipeIngredient"][0]
    assert dumped["someFutureField"] == {"keep": True}
    assert ing["substitutions"][0]["substituteFoodId"] == (
        "a1000001-0000-4000-8000-000000000002"
    )
    assert ing["referencedRecipe"] == {"id": "r", "slug": "dressing"}
    assert ing["anotherNewField"] == 1


def test_recipe_nutrition_coerces_numbers_to_strings():
    nutrition = RecipeNutrition(calories=450, fatContent=31.5)
    assert nutrition.calories == "450"
    assert nutrition.fatContent == "31.5"
    assert nutrition.model_dump(exclude_none=True) == {
        "calories": "450",
        "fatContent": "31.5",
    }


@pytest.mark.parametrize("field", ["recipeServings", "recipeYieldQuantity"])
def test_recipe_accepts_fractional_quantities(field):
    recipe = Recipe.model_validate({**BASE_RECIPE, field: 2.5})
    assert getattr(recipe, field) == 2.5


@pytest.mark.parametrize(
    "field",
    [
        "id",
        "name",
        "dateAdded",
        "dateUpdated",
        "createdAt",
        "updatedAt",
        "recipeCategory",
        "tags",
        "recipeInstructions",
        "nutrition",
        "settings",
        "assets",
        "notes",
        "extras",
        "comments",
    ],
)
def test_recipe_accepts_api_nullable_fields(field):
    recipe = Recipe.model_validate({**BASE_RECIPE, field: None})
    assert getattr(recipe, field) is None


@pytest.mark.parametrize("missing", ["id", "name"])
def test_organizer_ref_rejects_missing_required_fields(missing):
    data = {"id": "a0819c33-1a5e-4374-9151-ed85160c0049", "name": "Quick"}
    del data[missing]
    with pytest.raises(ValidationError):
        OrganizerRef.model_validate(data)


@pytest.mark.parametrize("quantity", [float("inf"), float("-inf"), float("nan")])
def test_ingredient_rejects_nonfinite_quantity(quantity):
    with pytest.raises(ValidationError):
        RecipeIngredientInput(quantity=quantity)

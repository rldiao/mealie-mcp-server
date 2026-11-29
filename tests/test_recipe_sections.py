"""Editing recipe sections and steps without losing links or timers.

Instruction and ingredient lists replace the whole collection in Mealie. Steps
resent with their id keep fields they omit, and ingredient changes that would
strand a step's links are refused before the write.
"""

import pytest
from mcp.server.fastmcp.exceptions import ToolError

EGG = "8f4c3a52-2f0e-4c39-9b3c-6c1c7b0b5a01"
FLOUR = "0d9e1f4b-7a3e-4f0c-8d55-2b8f6c9e1a02"
GONE = "4b7d2c10-5e8a-4d3f-a1b2-c3d4e5f6a7b8"
NOTE_LINK = "c2a7e6f1-3b9d-4e8a-b5c4-d1e2f3a4b5c6"


def _put(fetcher):
    return fetcher.last("PUT", "/api/recipes/test-recipe")


def _seed(fetcher):
    fetcher.recipe["recipeIngredient"] = [
        {"title": "Cake", "note": "2 eggs", "referenceId": EGG},
        {"note": "100 g flour", "referenceId": FLOUR},
    ]
    fetcher.recipe["recipeInstructions"] = [
        {
            "id": "step-1",
            "title": "",
            "summary": "Mix",
            "text": "Whisk the eggs.",
            "ingredientReferences": [{"referenceId": EGG}],
            "noteReferences": [{"referenceId": NOTE_LINK}],
            "durationSeconds": 120,
        },
        {
            "id": "step-2",
            "title": "",
            "summary": "",
            "text": "Fold in the flour and bake.",
            "ingredientReferences": [{"referenceId": FLOUR}],
            "noteReferences": [],
            "durationSeconds": 3600,
        },
    ]


async def test_adding_a_section_title_keeps_links_and_timers(invoke, fetcher):
    _seed(fetcher)
    await invoke(
        "update_recipe",
        slug="test-recipe",
        instructions=[
            {"id": "step-1", "text": "Whisk the eggs.", "title": "Cake"},
            {"id": "step-2", "text": "Fold in the flour and bake."},
        ],
    )
    first, second = _put(fetcher)["json"]["recipeInstructions"]

    assert first == {
        "id": "step-1",
        "title": "Cake",
        "summary": "Mix",
        "text": "Whisk the eggs.",
        "ingredientReferences": [{"referenceId": EGG}],
        "noteReferences": [{"referenceId": NOTE_LINK}],
        "durationSeconds": 120,
    }
    assert second["ingredientReferences"] == [{"referenceId": FLOUR}]
    assert second["durationSeconds"] == 3600
    # the ingredient list was not part of the call and is preserved as read
    assert (
        _put(fetcher)["json"]["recipeIngredient"] == fetcher.recipe["recipeIngredient"]
    )


async def test_steps_follow_their_id_when_reordered(invoke, fetcher):
    _seed(fetcher)
    await invoke(
        "update_recipe",
        slug="test-recipe",
        instructions=[
            {"id": "step-2", "text": "Fold in the flour and bake."},
            {"id": "step-1", "text": "Whisk the eggs."},
        ],
    )
    steps = _put(fetcher)["json"]["recipeInstructions"]

    assert [s["durationSeconds"] for s in steps] == [3600, 120]
    assert steps[1]["summary"] == "Mix"


@pytest.mark.parametrize(
    ("field", "sent", "stored"),
    [
        ("title", "", ""),
        ("title", None, ""),
        ("summary", "", ""),
        ("summary", None, ""),
        ("ingredientReferences", [], []),
        ("ingredientReferences", None, []),
        ("noteReferences", None, []),
        ("durationSeconds", None, None),
    ],
)
async def test_explicit_empty_or_null_clears_a_kept_step_field(
    invoke, fetcher, field, sent, stored
):
    _seed(fetcher)
    fetcher.recipe["recipeInstructions"][0]["title"] = "Cake"
    await invoke(
        "update_recipe",
        slug="test-recipe",
        instructions=[
            {"id": "step-1", "text": "Whisk the eggs.", field: sent},
            {"id": "step-2", "text": "Fold in the flour and bake."},
        ],
    )
    first = _put(fetcher)["json"]["recipeInstructions"][0]

    assert first[field] == stored
    # other omitted fields on the same step are still kept
    kept = {"title", "summary", "ingredientReferences", "durationSeconds"} - {field}
    for other in kept:
        assert first[other] == fetcher.recipe["recipeInstructions"][0][other]


async def test_explicit_values_replace_kept_fields(invoke, fetcher):
    _seed(fetcher)
    await invoke(
        "update_recipe",
        slug="test-recipe",
        instructions=[
            {
                "id": "step-1",
                "text": "Whisk the eggs well.",
                "summary": "Whisk",
                "ingredientReferences": [{"referenceId": EGG}, {"referenceId": FLOUR}],
                "durationSeconds": 180,
            },
            {"id": "step-2", "text": "Fold in the flour and bake."},
        ],
    )
    first = _put(fetcher)["json"]["recipeInstructions"][0]

    assert first["text"] == "Whisk the eggs well."
    assert first["summary"] == "Whisk"
    assert first["durationSeconds"] == 180
    assert first["ingredientReferences"] == [
        {"referenceId": EGG},
        {"referenceId": FLOUR},
    ]


@pytest.mark.parametrize(
    "step",
    [
        "Whisk the eggs.",
        {"text": "Whisk the eggs."},
        {"id": "unknown-step", "text": "Whisk the eggs."},
    ],
)
async def test_steps_without_a_current_id_are_new(invoke, fetcher, step):
    _seed(fetcher)
    await invoke("update_recipe", slug="test-recipe", instructions=[step])
    (sent,) = _put(fetcher)["json"]["recipeInstructions"]

    assert sent["text"] == "Whisk the eggs."
    for field in ("title", "summary", "ingredientReferences", "durationSeconds"):
        assert field not in sent


async def test_create_recipe_does_not_carry_fields_and_sends_explicit_clears(
    invoke, fetcher
):
    await invoke(
        "create_recipe",
        name="Cake",
        instructions=[
            {"text": "Whisk.", "title": "Cake"},
            {"text": "Bake.", "durationSeconds": None},
        ],
    )
    first, second = fetcher.last("PUT", "/api/recipes/test-recipe")["json"][
        "recipeInstructions"
    ]

    assert first == {"title": "Cake", "text": "Whisk."}
    assert second == {"text": "Bake.", "durationSeconds": None}


@pytest.mark.parametrize(
    "ingredients",
    [
        ["2 eggs", {"note": "100 g flour", "referenceId": FLOUR}],
        [{"note": "2 eggs"}, {"note": "100 g flour", "referenceId": FLOUR}],
        [
            {"note": "2 eggs", "referenceId": GONE},
            {"note": "100 g flour", "referenceId": FLOUR},
        ],
    ],
)
async def test_ingredient_change_that_strands_step_links_is_refused(
    invoke, fetcher, ingredients
):
    _seed(fetcher)
    with pytest.raises(ToolError, match=r"Nothing was changed: step\(s\) 1 "):
        await invoke("update_recipe", slug="test-recipe", ingredients=ingredients)

    assert _put(fetcher) is None
    assert [r["method"] for r in fetcher.requests] == ["GET"]


async def test_every_stranded_step_is_named(invoke, fetcher):
    _seed(fetcher)
    with pytest.raises(ToolError, match=r"step\(s\) 1, 2 would link"):
        await invoke("update_recipe", slug="test-recipe", ingredients=["2 eggs"])
    assert _put(fetcher) is None


async def test_ingredient_change_keeping_reference_ids_is_allowed(invoke, fetcher):
    _seed(fetcher)
    await invoke(
        "update_recipe",
        slug="test-recipe",
        ingredients=[
            {"title": "Cake", "note": "3 eggs", "referenceId": EGG},
            {"note": "120 g flour", "referenceId": FLOUR},
            "pinch of salt",
        ],
    )
    sent = _put(fetcher)["json"]

    assert [i.get("referenceId") for i in sent["recipeIngredient"]] == [
        EGG,
        FLOUR,
        None,
    ]
    assert sent["recipeInstructions"] == fetcher.recipe["recipeInstructions"]


async def test_unlinking_in_the_same_call_is_allowed(invoke, fetcher):
    _seed(fetcher)
    await invoke(
        "update_recipe",
        slug="test-recipe",
        ingredients=[{"note": "100 g flour", "referenceId": FLOUR}],
        instructions=[
            {"id": "step-1", "text": "Whisk the eggs.", "ingredientReferences": []},
            {"id": "step-2", "text": "Fold in the flour and bake."},
        ],
    )
    steps = _put(fetcher)["json"]["recipeInstructions"]

    assert steps[0]["ingredientReferences"] == []
    assert steps[1]["ingredientReferences"] == [{"referenceId": FLOUR}]


async def test_new_step_link_to_a_missing_ingredient_is_refused(invoke, fetcher):
    _seed(fetcher)
    with pytest.raises(ToolError, match=r"step\(s\) 2 would link"):
        await invoke(
            "update_recipe",
            slug="test-recipe",
            instructions=[
                {"id": "step-1", "text": "Whisk the eggs."},
                {
                    "id": "step-2",
                    "text": "Fold in the flour and bake.",
                    "ingredientReferences": [{"referenceId": GONE}],
                },
            ],
        )
    assert _put(fetcher) is None


async def test_links_already_broken_do_not_block_other_edits(invoke, fetcher):
    _seed(fetcher)
    fetcher.recipe["recipeInstructions"][1]["ingredientReferences"].append(
        {"referenceId": GONE}
    )
    await invoke(
        "update_recipe",
        slug="test-recipe",
        instructions=[
            {"id": "step-1", "text": "Whisk the eggs.", "title": "Cake"},
            {"id": "step-2", "text": "Fold in the flour and bake."},
        ],
    )
    steps = _put(fetcher)["json"]["recipeInstructions"]

    assert steps[0]["title"] == "Cake"
    assert {"referenceId": GONE} in steps[1]["ingredientReferences"]


async def test_metadata_only_update_skips_the_link_check(invoke, fetcher):
    _seed(fetcher)
    fetcher.recipe["recipeIngredient"] = []
    await invoke("update_recipe", slug="test-recipe", description="Fluffy")

    assert fetcher.last("PATCH", "/api/recipes/test-recipe")["json"] == {
        "description": "Fluffy"
    }


async def test_descriptions_explain_sections_and_step_editing(server):
    mcp, _ = server
    tools = {tool.name: tool for tool in await mcp.list_tools()}
    create = tools["create_recipe"].description
    update = tools["update_recipe"].description
    schema = str(tools["update_recipe"].inputSchema)

    assert "first item of each section" in create
    assert "summary is a per-step heading, not a section" in create
    assert "keeps its current title, summary, ingredient links and timer" in update
    assert "The update is refused" in update
    assert "Set it on the first step of a section only" in schema
    assert "Set it on the first ingredient of a section only" in schema
    assert "Not a section: use title for that" in schema

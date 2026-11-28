"""Marking recipe tools (kitchen equipment) as on hand for the current household.

Mealie stores on-hand status as ``householdsWithTool``, a list of household
*slugs* (household IDs are silently dropped), and tool updates are full PUTs.
"""

import pytest
from mcp.server.fastmcp.exceptions import ToolError

TOOL_URL = "/api/organizers/tools/tool-1"
HOUSEHOLD_URL = "/api/households/self"


def _existing(households):
    return {
        "id": "tool-1",
        "groupId": "group-1",
        "name": "Dutch oven",
        "slug": "dutch-oven",
        "householdsWithTool": households,
    }


def _methods(fetcher):
    return [(r["method"], r["url"]) for r in fetcher.requests]


@pytest.mark.parametrize(
    ("before", "on_hand", "after"),
    [
        ([], True, ["family"]),
        (["other-house"], True, ["other-house", "family"]),
        (["family"], True, ["family"]),
        (["family", "other-house"], False, ["other-house"]),
        (["other-house"], False, ["other-house"]),
        (None, True, ["family"]),
    ],
)
async def test_update_tool_sets_on_hand_for_current_household_only(
    invoke, fetcher, before, on_hand, after
):
    fetcher.responses["GET", TOOL_URL] = _existing(before)
    result = await invoke("update_tool", tool_id="tool-1", on_hand=on_hand)

    put = fetcher.last("PUT", TOOL_URL)["json"]
    assert put["householdsWithTool"] == after
    # full-replace PUT keeps the rest of the record
    assert put["name"] == "Dutch oven"
    assert put["slug"] == "dutch-oven"
    assert result["onHand"] is on_hand
    assert _methods(fetcher) == [
        ("GET", HOUSEHOLD_URL),
        ("GET", TOOL_URL),
        ("PUT", TOOL_URL),
    ]


async def test_update_tool_renames_and_sets_on_hand_in_one_put(invoke, fetcher):
    fetcher.responses["GET", TOOL_URL] = _existing(["other-house"])
    await invoke("update_tool", tool_id="tool-1", name="Big pot", on_hand=True)

    puts = [r for r in fetcher.requests if r["method"] == "PUT"]
    assert len(puts) == 1
    assert puts[0]["json"]["name"] == "Big pot"
    assert puts[0]["json"]["householdsWithTool"] == ["other-house", "family"]


async def test_rename_without_on_hand_keeps_households(invoke, fetcher):
    fetcher.responses["GET", TOOL_URL] = _existing(["family", "other-house"])
    result = await invoke("update_tool", tool_id="tool-1", name="Big pot")

    put = fetcher.last("PUT", TOOL_URL)["json"]
    assert put["householdsWithTool"] == ["family", "other-house"]
    assert result["onHand"] is True
    # no household read is needed before the write
    assert _methods(fetcher)[:2] == [("GET", TOOL_URL), ("PUT", TOOL_URL)]


async def test_create_tool_on_hand_sends_household_slug(invoke, fetcher):
    result = await invoke("create_tool", name="Wok", on_hand=True)

    assert fetcher.last("POST", "/api/organizers/tools")["json"] == {
        "name": "Wok",
        "householdsWithTool": ["family"],
    }
    assert result["onHand"] is True


@pytest.mark.parametrize("arguments", [{}, {"on_hand": False}, {"on_hand": None}])
async def test_create_tool_without_on_hand_omits_households(invoke, fetcher, arguments):
    result = await invoke("create_tool", name="Wok", **arguments)

    assert fetcher.last("POST", "/api/organizers/tools")["json"] == {"name": "Wok"}
    assert result["onHand"] is False
    # the household is only read after the create, to report onHand
    assert _methods(fetcher)[0] == ("POST", "/api/organizers/tools")


async def test_get_tools_reports_on_hand_per_item(invoke, fetcher):
    fetcher.responses["GET", "/api/organizers/tools"] = {
        "items": [
            {"id": "a", "name": "Wok", "householdsWithTool": ["family"]},
            {"id": "b", "name": "Mandoline", "householdsWithTool": ["other-house"]},
            {"id": "c", "name": "Ladle", "householdsWithTool": []},
            {"id": "d", "name": "Sieve"},
        ],
        "page": 1,
        "perPage": 50,
        "total": 4,
    }
    result = await invoke("get_tools")

    assert [(i["name"], i["onHand"]) for i in result["items"]] == [
        ("Wok", True),
        ("Mandoline", False),
        ("Ladle", False),
        ("Sieve", False),
    ]
    assert result["total"] == 4


async def test_household_slug_is_read_once_per_process(invoke, fetcher):
    fetcher.responses["GET", TOOL_URL] = _existing([])
    await invoke("get_tool", tool_id="tool-1")
    await invoke("update_tool", tool_id="tool-1", on_hand=True)
    await invoke("get_tools")

    assert [r["url"] for r in fetcher.requests].count(HOUSEHOLD_URL) == 1


async def test_update_tool_requires_a_change_before_any_request(invoke, fetcher):
    with pytest.raises(ToolError):
        await invoke("update_tool", tool_id="tool-1")
    assert fetcher.requests == []


async def test_household_lookup_failure_prevents_the_write(invoke, fetcher):
    fetcher.fail_on(HOUSEHOLD_URL, status_code=500)
    with pytest.raises(ToolError, match="Error updating tool"):
        await invoke("update_tool", tool_id="tool-1", on_hand=True)
    assert fetcher.last("PUT") is None


@pytest.mark.parametrize("household", [{"id": "household-1"}, {"slug": ""}, ["family"]])
async def test_missing_household_slug_prevents_the_write(invoke, fetcher, household):
    fetcher.responses["GET", HOUSEHOLD_URL] = household
    with pytest.raises(ToolError, match="Error updating tool"):
        await invoke("update_tool", tool_id="tool-1", on_hand=True)
    assert fetcher.last("PUT") is None


@pytest.mark.parametrize("households", ["family", [1, 2], {"family": True}])
async def test_malformed_households_list_prevents_the_write(invoke, fetcher, households):
    fetcher.responses["GET", TOOL_URL] = _existing(households)
    with pytest.raises(ToolError, match="Error updating tool"):
        await invoke("update_tool", tool_id="tool-1", on_hand=True)
    assert fetcher.last("PUT") is None


@pytest.mark.parametrize("value", ["yes", 1, 0])
def test_mixin_rejects_non_boolean_on_hand_before_requests(fetcher, value):
    with pytest.raises(ValueError, match="on_hand"):
        fetcher.update_tool("tool-1", {}, on_hand=value)
    with pytest.raises(ValueError, match="on_hand"):
        fetcher.create_tool("Wok", on_hand=value)
    assert fetcher.requests == []

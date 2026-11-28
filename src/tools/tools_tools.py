from typing import Any, Dict, Optional

from mcp.server.fastmcp import FastMCP

from mealie import MealieFetcher
from tools.errors import tool_error_boundary


def _with_on_hand(tool: Any, household_slug: str) -> Any:
    """Add ``onHand``: whether the current household has this tool on hand."""
    if isinstance(tool, dict):
        households = tool.get("householdsWithTool") or []
        return {**tool, "onHand": household_slug in households}
    return tool


def _list_with_on_hand(result: Any, household_slug: str) -> Any:
    if isinstance(result, dict) and isinstance(result.get("items"), list):
        return {
            **result,
            "items": [_with_on_hand(item, household_slug) for item in result["items"]],
        }
    return result


def register_tools_tools(mcp: FastMCP, mealie: MealieFetcher) -> None:
    """Register all recipe-tool (kitchen equipment) tools with the MCP server."""

    @mcp.tool()
    def get_tools(
        search: Optional[str] = None,
        page: Optional[int] = None,
        per_page: Optional[int] = None,
    ) -> Dict[str, Any]:
        """List the household's recipe tools, optionally filtered by a search term.

        Use this to resolve a tool id+name before assigning it to a recipe via
        create_recipe or update_recipe. Each item includes ``onHand`` (whether
        the current household has the tool) and ``householdsWithTool`` (the
        slugs of every household that has it on hand).

        Args:
            search: Search term to filter tools by name.
            page: Page number to retrieve.
            per_page: Number of items per page.

        Returns:
            Dict[str, Any]: Tools (under "items") with pagination information.
        """
        with tool_error_boundary("Error fetching tools"):
            result = mealie.get_tools(search=search, page=page, per_page=per_page)
            return _list_with_on_hand(result, mealie.current_household_slug())

    @mcp.tool()
    def create_tool(name: str, on_hand: Optional[bool] = None) -> Dict[str, Any]:
        """Create a new recipe tool.

        Args:
            name: Name of the tool (e.g. "Kochtopf", "Backofen").
            on_hand: Mark the tool as on hand for the current household.

        Returns:
            Dict[str, Any]: The created tool, including ``onHand``.
        """
        with tool_error_boundary("Error creating tool"):
            created = mealie.create_tool(name, on_hand=on_hand)
            return _with_on_hand(created, mealie.current_household_slug())

    @mcp.tool()
    def get_tool(
        tool_id: Optional[str] = None,
        tool_slug: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Get a specific tool by ID or slug. Provide exactly one nonempty identifier.

        Args:
            tool_id: The UUID of the tool.
            tool_slug: The slug of the tool (e.g. "kochtopf").

        Returns:
            Dict[str, Any]: The tool details, including ``onHand`` for the
            current household.
        """
        with tool_error_boundary("Error fetching tool"):
            if (
                (tool_id is None) == (tool_slug is None)
                or (tool_id is not None and not tool_id.strip())
                or (tool_slug is not None and not tool_slug.strip())
            ):
                raise ValueError("Provide exactly one nonempty tool_id or tool_slug")
            if tool_id is not None:
                tool = mealie.get_tool(tool_id)
            else:
                tool = mealie.get_tool_by_slug(tool_slug)
            return _with_on_hand(tool, mealie.current_household_slug())

    @mcp.tool()
    def update_tool(
        tool_id: str,
        name: Optional[str] = None,
        on_hand: Optional[bool] = None,
    ) -> Dict[str, Any]:
        """Update a tool's details (only provided fields are changed).

        Args:
            tool_id: The UUID of the tool to update.
            name: New name for the tool.
            on_hand: Mark the tool as on hand (true) or not (false) for the
                current household. Other households' on-hand status is kept.

        Returns:
            Dict[str, Any]: The updated tool, including ``onHand``.
        """
        with tool_error_boundary("Error updating tool"):
            tool_data: Dict[str, Any] = {}
            if name is not None:
                tool_data["name"] = name

            if not tool_data and on_hand is None:
                raise ValueError("At least one field must be provided to update")

            updated = mealie.update_tool(tool_id, tool_data, on_hand=on_hand)
            return _with_on_hand(updated, mealie.current_household_slug())

    @mcp.tool()
    def delete_tool(tool_id: str) -> Dict[str, Any]:
        """Delete a specific tool.

        Args:
            tool_id: The UUID of the tool to delete.

        Returns:
            Dict[str, Any]: Confirmation of deletion.
        """
        with tool_error_boundary("Error deleting tool"):
            return mealie.delete_tool(tool_id)

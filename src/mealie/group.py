import logging
from typing import Any, Dict

logger = logging.getLogger("mealie-mcp")


class GroupMixin:
    """Mixin class for group-related API endpoints"""

    def get_current_group(self) -> Dict[str, Any]:
        """Get information about the current user's group.

        Returns:
            Dictionary containing group details such as id, name, slug, and other group information.
        """
        logger.info({"message": "Retrieving current group information"})
        return self._handle_request("GET", "/api/groups/self")

    def get_current_household(self) -> Dict[str, Any]:
        """Get information about the current user's household.

        Returns:
            Dictionary containing household details such as id, name and slug.
        """
        logger.info({"message": "Retrieving current household information"})
        return self._handle_request("GET", "/api/households/self")

    def current_household_slug(self) -> str:
        """Slug of the current user's household.

        Mealie records per-household state such as a tool being on hand as a
        list of household slugs (household IDs are silently ignored).
        """
        cached = getattr(self, "_household_slug", None)
        if cached:
            return cached
        household = self.get_current_household()
        slug = household.get("slug") if isinstance(household, dict) else None
        if not isinstance(slug, str) or not slug.strip():
            raise ValueError("Mealie returned no household slug")
        # A credential's household doesn't change while the server runs.
        self._household_slug = slug
        return slug

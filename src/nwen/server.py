"""Minimal nwen MCP server."""

import json

from mcp.server import MCPServer

from nwen.db import (
    get_active_goal,
    get_skill_map,
    import_content_item,
    init_db,
    save_learning_goal,
)
from nwen.models import (
    ImportContentInput,
    ImportContentOut,
    LearningGoalOut,
    Platform,
    SetGoalInput,
    SkillLevel,
)

mcp = MCPServer(
    name="nwen",
    instructions=(
        "Turn saved YouTube and LinkedIn content into daily practice tasks "
        "backed by verified proof of work."
    ),
)


@mcp.tool()
def set_learning_goal(
    goal_text: str,
    target_days: int = 14,
    daily_minutes: int = 30,
    skill_level: SkillLevel = "beginner",
) -> LearningGoalOut:
    """Save the user's active learning goal, timeline, daily time budget, and level."""
    validated = SetGoalInput(
        goal_text=goal_text,
        target_days=target_days,
        daily_minutes=daily_minutes,
        skill_level=skill_level,
    )
    return save_learning_goal(validated)


@mcp.tool()
def import_content(
    platform: Platform,
    title: str,
    raw_text: str,
    source_url: str | None = None,
    skills: list[str] | None = None,
) -> ImportContentOut:
    """Import YouTube transcript, LinkedIn post, GitHub README, or notes and deduplicate."""
    validated = ImportContentInput(
        platform=platform,
        title=title,
        raw_text=raw_text,
        source_url=source_url,
        skills=skills or [],
    )
    return import_content_item(validated)


@mcp.resource("nwen://goal/active")
def read_active_goal() -> str:
    """Read the currently active learning goal as JSON."""
    goal = get_active_goal()
    if goal is None:
        return '{"active_goal": null}'
    return goal.model_dump_json(indent=2)


@mcp.resource("nwen://skills/map")
def read_skill_map() -> str:
    """Read the current skill dependency map for the active goal as JSON."""
    return json.dumps({"skills": get_skill_map()}, indent=2)


def main() -> None:
    """Initialize SQLite storage and start the MCP server over stdio."""
    init_db()
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()

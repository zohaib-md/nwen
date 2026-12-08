"""Minimal nwen MCP server."""

from mcp.server import MCPServer

from nwen.db import get_active_goal, init_db, save_learning_goal
from nwen.models import LearningGoalOut, SetGoalInput, SkillLevel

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


@mcp.resource("nwen://goal/active")
def read_active_goal() -> str:
    """Read the currently active learning goal as JSON."""
    goal = get_active_goal()
    if goal is None:
        return '{"active_goal": null}'
    return goal.model_dump_json(indent=2)


def main() -> None:
    """Initialize SQLite storage and start the MCP server over stdio."""
    init_db()
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()

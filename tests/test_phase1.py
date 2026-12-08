"""Phase 1 tests: SQLite persistence and minimal MCP server."""

import asyncio
import json
from pathlib import Path

from nwen.db import get_active_goal, init_db, save_learning_goal
from nwen.models import SetGoalInput
from nwen.server import mcp


def test_save_and_switch_active_goal(tmp_path: Path) -> None:
    """Saving a new goal deactivates the previous active goal."""
    db_file = tmp_path / "test.db"
    init_db(db_file)

    first = save_learning_goal(
        SetGoalInput(goal_text="Learn MCP basics", target_days=7, daily_minutes=20),
        db_path=db_file,
    )
    second = save_learning_goal(
        SetGoalInput(
            goal_text="Build production MCP server",
            target_days=14,
            daily_minutes=45,
            skill_level="intermediate",
        ),
        db_path=db_file,
    )

    active = get_active_goal(db_path=db_file)
    assert active is not None
    assert active.id == second.id
    assert active.id != first.id
    assert active.skill_level == "intermediate"


def test_mcp_lists_and_calls_set_learning_goal(tmp_path: Path, monkeypatch) -> None:
    """MCP server exposes set_learning_goal and persists via NWEN_DB."""
    db_file = tmp_path / "mcp_test.db"
    monkeypatch.setenv("NWEN_DB", str(db_file))

    tools = asyncio.run(mcp.list_tools())
    tool_names = [tool.name for tool in tools]
    assert "set_learning_goal" in tool_names

    result = asyncio.run(
        mcp.call_tool(
            "set_learning_goal",
            {
                "goal_text": "Ship nwen v1",
                "target_days": 14,
                "daily_minutes": 30,
                "skill_level": "beginner",
            },
        )
    )
    assert not result.is_error
    payload = json.loads(result.content[0].text)
    assert payload["goal_text"] == "Ship nwen v1"
    assert payload["is_active"] is True

    active = get_active_goal(db_path=db_file)
    assert active is not None
    assert active.goal_text == "Ship nwen v1"

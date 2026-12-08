"""Phase 4 tests: content import, idempotency, deduplication, and skill mapping."""

import asyncio
import json
from pathlib import Path
import pytest

from nwen.db import get_skill_map, import_content_item, save_learning_goal
from nwen.models import ImportContentInput, SetGoalInput
from nwen.server import mcp


def test_import_requires_active_goal(tmp_path: Path) -> None:
    """Importing content fails clearly if no learning goal exists."""
    db_file = tmp_path / "no_goal.db"
    with pytest.raises(ValueError, match="No active learning goal"):
        import_content_item(
            ImportContentInput(
                platform="linkedin",
                title="MCP Tips",
                raw_text="Model Context Protocol tools need clear JSON schemas and descriptions.",
            ),
            db_path=db_file,
        )


def test_import_is_idempotent_on_identical_content(tmp_path: Path) -> None:
    """Re-importing normalized identical text returns existing item without duplicating."""
    db_file = tmp_path / "idempotent.db"
    save_learning_goal(SetGoalInput(goal_text="Build an MCP server"), db_path=db_file)

    first = import_content_item(
        ImportContentInput(
            platform="youtube",
            title="MCP Intro Video",
            raw_text="Learn JSON-RPC basics and typed MCP tool schemas in Python.",
            skills=["JSON-RPC basics", "MCP tool schemas"],
        ),
        db_path=db_file,
    )
    second = import_content_item(
        ImportContentInput(
            platform="youtube",
            title="MCP Intro Video",
            raw_text="  learn json-rpc   basics and typed mcp tool schemas in python! ",
            skills=["JSON-RPC basics", "MCP tool schemas"],
        ),
        db_path=db_file,
    )

    assert first.already_imported is False
    assert second.already_imported is True
    assert second.content_id == first.content_id


def test_cross_platform_near_duplicate_and_distinct_skill_chain(tmp_path: Path) -> None:
    """Near-duplicate LinkedIn post is flagged while distinct content chains new skills."""
    db_file = tmp_path / "dedup.db"
    save_learning_goal(SetGoalInput(goal_text="Build production MCP server"), db_path=db_file)

    yt = import_content_item(
        ImportContentInput(
            platform="youtube",
            title="YouTube: MCP Tool Schemas Guide",
            raw_text=(
                "MCP servers expose typed tools over JSON-RPC using Pydantic schemas "
                "for strict input validation and reliable model tool calling."
            ),
            source_url="https://youtube.com/watch?v=demo1",
            skills=["JSON-RPC basics", "MCP tool schemas"],
        ),
        db_path=db_file,
    )
    li_dup = import_content_item(
        ImportContentInput(
            platform="linkedin",
            title="LinkedIn: Why MCP Tool Schemas Matter",
            raw_text=(
                "MCP servers expose typed tools over JSON-RPC with Pydantic schemas "
                "so input validation makes model tool calling reliable."
            ),
            source_url="https://linkedin.com/posts/demo2",
            skills=["JSON-RPC basics", "MCP tool schemas"],
        ),
        db_path=db_file,
    )
    li_new = import_content_item(
        ImportContentInput(
            platform="linkedin",
            title="LinkedIn: OAuth and Rate Limiting for Hosted MCP",
            raw_text=(
                "Production HTTP transports require OAuth bearer token checks, "
                "per-user rate limits, and structured OpenTelemetry audit logs."
            ),
            skills=["OAuth permissions", "Rate limiting"],
        ),
        db_path=db_file,
    )

    assert yt.is_duplicate is False
    assert li_dup.is_duplicate is True
    assert li_dup.duplicate_of_id == yt.content_id
    assert li_dup.similarity_score >= 0.40

    assert li_new.is_duplicate is False
    assert [s.name for s in li_new.skills] == ["OAuth permissions", "Rate limiting"]
    assert li_new.skills[1].prerequisite_skill_id == li_new.skills[0].id

    skill_map = get_skill_map(db_path=db_file)
    assert [s["name"] for s in skill_map] == [
        "JSON-RPC basics",
        "MCP tool schemas",
        "OAuth permissions",
        "Rate limiting",
    ]


def test_mcp_import_content_tool_and_skill_map_resource(tmp_path: Path, monkeypatch) -> None:
    """MCP server imports content and exposes the resulting skill map resource."""
    db_file = tmp_path / "mcp_import.db"
    monkeypatch.setenv("NWEN_DB", str(db_file))

    asyncio.run(mcp.call_tool("set_learning_goal", {"goal_text": "Learn MCP testing"}))
    result = asyncio.run(
        mcp.call_tool(
            "import_content",
            {
                "platform": "notes",
                "title": "Protocol Testing Notes",
                "raw_text": "Write pytest protocol tests using MCP list_tools and call_tool.",
                "skills": ["Protocol testing", "Pytest fixtures"],
            },
        )
    )
    assert not result.is_error
    payload = json.loads(result.content[0].text)
    assert payload["already_imported"] is False
    assert len(payload["skills"]) == 2

    res = asyncio.run(mcp.read_resource("nwen://skills/map"))
    res_data = json.loads(res[0].content)
    assert len(res_data["skills"]) == 2
    assert res_data["skills"][1]["prerequisite_name"] == "Protocol testing"

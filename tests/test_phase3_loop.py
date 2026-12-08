"""Phase 5 tests: daily plan ordering, evidence verification, and spaced repetition."""

import asyncio
import json
from pathlib import Path

from nwen.db import (
    generate_daily_plan,
    get_connection,
    get_progress_summary,
    import_content_item,
    save_learning_goal,
    submit_practice_evidence,
)
from nwen.models import ImportContentInput, SetGoalInput, SubmitPracticeInput
from nwen.server import mcp


def test_daily_plan_guides_empty_library(tmp_path: Path) -> None:
    """When goal has no imported content yet, daily plan prompts user to import first."""
    db_file = tmp_path / "empty.db"
    save_learning_goal(SetGoalInput(goal_text="Learn MCP servers"), db_path=db_file)

    plan = generate_daily_plan(db_path=db_file)
    assert plan.focus_type == "empty_library"
    assert plan.task_id is None


def test_evidence_gating_prerequisites_and_spaced_repetition(tmp_path: Path) -> None:
    """Skills unlock in prerequisite order, reject weak proof, and schedule 2->7->30 reviews."""
    db_file = tmp_path / "loop.db"
    save_learning_goal(
        SetGoalInput(goal_text="Master MCP server architecture", daily_minutes=30),
        db_path=db_file,
    )
    import_content_item(
        ImportContentInput(
            platform="youtube",
            title="MCP Core Architecture",
            raw_text=(
                "MCP servers communicate via JSON-RPC requests and expose typed tool schemas "
                "for AI clients to call safely."
            ),
            source_url="https://youtube.com/watch?v=core1",
            skills=["JSON-RPC basics", "MCP tool schemas"],
        ),
        db_path=db_file,
    )

    day1 = generate_daily_plan(db_path=db_file)
    assert day1.focus_type == "new_skill"
    assert day1.skill_name == "JSON-RPC basics"
    assert day1.task_id is not None

    rejected = submit_practice_evidence(
        SubmitPracticeInput(
            task_id=day1.task_id,
            evidence_type="github_commit",
            evidence_ref="not-a-valid-url",
            notes="done",
        ),
        db_path=db_file,
    )
    assert rejected.verified is False
    assert rejected.skill_status == "in_progress"
    assert rejected.next_review_at is None

    still_day1 = generate_daily_plan(db_path=db_file)
    assert still_day1.task_id == day1.task_id

    accepted = submit_practice_evidence(
        SubmitPracticeInput(
            task_id=day1.task_id,
            evidence_type="github_commit",
            evidence_ref="https://github.com/zohaib-md/nwen/commit/0599d32",
            notes="Implemented JSON-RPC tool registration and tested request parsing.",
        ),
        db_path=db_file,
    )
    assert accepted.verified is True
    assert accepted.skill_status == "proven"
    assert accepted.next_interval_days == 2

    day2 = generate_daily_plan(db_path=db_file)
    assert day2.focus_type == "new_skill"
    assert day2.skill_name == "MCP tool schemas"

    with get_connection(db_file) as conn:
        conn.execute(
            "UPDATE review_schedule SET due_at = '2020-01-01T00:00:00+00:00' WHERE skill_id = ?",
            (day1.skill_id,),
        )

    review_day = generate_daily_plan(db_path=db_file)
    assert review_day.focus_type == "review_due"
    assert review_day.skill_name == "JSON-RPC basics"
    assert review_day.due_reviews_count == 1
    assert review_day.task_id is not None

    reviewed = submit_practice_evidence(
        SubmitPracticeInput(
            task_id=review_day.task_id,
            evidence_type="written_note",
            evidence_ref=(
                "JSON-RPC basics use structured request ids, method names, and typed params "
                "so client and server stay deterministic."
            ),
        ),
        db_path=db_file,
    )
    assert reviewed.verified is True
    assert reviewed.next_interval_days == 7

    summary = get_progress_summary(db_path=db_file)
    assert summary["proven_skills"] == 1
    assert summary["remaining_skills"] == 1
    assert summary["verified_evidence_count"] == 2


def test_mcp_full_four_tool_loop_and_progress_resource(tmp_path: Path, monkeypatch) -> None:
    """Full 4-tool MCP workflow runs end-to-end and updates nwen://progress."""
    db_file = tmp_path / "full_mcp.db"
    monkeypatch.setenv("NWEN_DB", str(db_file))

    tools = asyncio.run(mcp.list_tools())
    assert {t.name for t in tools} >= {
        "set_learning_goal",
        "import_content",
        "get_daily_plan",
        "submit_practice",
    }

    asyncio.run(mcp.call_tool("set_learning_goal", {"goal_text": "Learn MCP end to end"}))
    asyncio.run(
        mcp.call_tool(
            "import_content",
            {
                "platform": "linkedin",
                "title": "MCP Schemas Post",
                "raw_text": "Typed Pydantic schemas prevent malformed arguments in MCP server tool calls.",
                "skills": ["Pydantic tool validation"],
            },
        )
    )

    plan_res = asyncio.run(mcp.call_tool("get_daily_plan", {}))
    assert not plan_res.is_error
    plan = json.loads(plan_res.content[0].text)
    assert plan["skill_name"] == "Pydantic tool validation"

    submit_res = asyncio.run(
        mcp.call_tool(
            "submit_practice",
            {
                "task_id": plan["task_id"],
                "evidence_type": "written_note",
                "evidence_ref": (
                    "Pydantic tool validation checks types and bounds before database writes "
                    "and exposes clean JSON schemas to AI clients."
                ),
            },
        )
    )
    assert not submit_res.is_error
    submit_data = json.loads(submit_res.content[0].text)
    assert submit_data["verified"] is True

    done_res = asyncio.run(mcp.call_tool("get_daily_plan", {}))
    done_plan = json.loads(done_res.content[0].text)
    assert done_plan["focus_type"] == "completed"

    prog_res = asyncio.run(mcp.read_resource("nwen://progress"))
    prog_data = json.loads(prog_res[0].content)
    assert prog_data["proven_skills"] == 1
    assert prog_data["verified_evidence_count"] == 1

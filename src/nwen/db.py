"""SQLite persistence layer for nwen."""

from datetime import datetime, timezone
import os
from pathlib import Path
import sqlite3

from nwen.dedup import (
    DEFAULT_DUPLICATE_THRESHOLD,
    combined_similarity,
    compute_content_hash,
    normalize_skill_name,
)
from nwen.models import (
    DailyPlanOut,
    ImportContentInput,
    ImportContentOut,
    ImportedSkillOut,
    LearningGoalOut,
    SetGoalInput,
    SubmitPracticeInput,
    SubmitPracticeOut,
)
from nwen.verifier import compute_next_review, verify_evidence

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS learning_goals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    goal_text TEXT NOT NULL,
    target_days INTEGER NOT NULL,
    daily_minutes INTEGER NOT NULL,
    skill_level TEXT NOT NULL CHECK (skill_level IN ('beginner', 'intermediate', 'advanced')),
    is_active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS content_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    goal_id INTEGER NOT NULL REFERENCES learning_goals(id) ON DELETE CASCADE,
    platform TEXT NOT NULL CHECK (platform IN ('youtube', 'linkedin', 'github', 'notes')),
    source_url TEXT,
    title TEXT NOT NULL,
    raw_text TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    is_duplicate INTEGER NOT NULL DEFAULT 0,
    canonical_item_id INTEGER REFERENCES content_items(id) ON DELETE SET NULL,
    created_at TEXT NOT NULL,
    UNIQUE (goal_id, content_hash)
);

CREATE TABLE IF NOT EXISTS skills (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    goal_id INTEGER NOT NULL REFERENCES learning_goals(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    prerequisite_skill_id INTEGER REFERENCES skills(id) ON DELETE SET NULL,
    source_item_id INTEGER NOT NULL REFERENCES content_items(id) ON DELETE CASCADE,
    status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'in_progress', 'proven')),
    created_at TEXT NOT NULL,
    UNIQUE (goal_id, name)
);

CREATE TABLE IF NOT EXISTS practice_tasks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    goal_id INTEGER NOT NULL REFERENCES learning_goals(id) ON DELETE CASCADE,
    skill_id INTEGER NOT NULL REFERENCES skills(id) ON DELETE CASCADE,
    title TEXT NOT NULL,
    instructions TEXT NOT NULL,
    acceptance_criteria TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'completed')),
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS evidence_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id INTEGER NOT NULL REFERENCES practice_tasks(id) ON DELETE CASCADE,
    evidence_type TEXT NOT NULL CHECK (evidence_type IN ('github_commit', 'github_repo', 'written_note', 'quiz')),
    evidence_ref TEXT NOT NULL,
    notes TEXT NOT NULL DEFAULT '',
    verified INTEGER NOT NULL DEFAULT 0,
    verification_summary TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS review_schedule (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    skill_id INTEGER NOT NULL REFERENCES skills(id) ON DELETE CASCADE,
    due_at TEXT NOT NULL,
    interval_days INTEGER NOT NULL,
    last_score INTEGER,
    completed_at TEXT
);
"""


def default_db_path() -> Path:
    """Return the configured SQLite database path."""
    return Path(os.environ.get("NWEN_DB", "nwen.db"))


def utc_now_iso() -> str:
    """Return the current UTC timestamp as an ISO-8601 string."""
    return datetime.now(timezone.utc).isoformat()


def get_connection(db_path: Path | None = None) -> sqlite3.Connection:
    """Open a SQLite connection with foreign keys and dict-like row access."""
    path = db_path or default_db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    return conn


def init_db(db_path: Path | None = None) -> Path:
    """Initialize database tables if they do not exist."""
    path = db_path or default_db_path()
    with get_connection(path) as conn:
        conn.executescript(SCHEMA_SQL)
    return path


def save_learning_goal(
    goal: SetGoalInput,
    db_path: Path | None = None,
) -> LearningGoalOut:
    """Deactivate previous active goals and store a new active learning goal."""
    init_db(db_path)
    now = utc_now_iso()
    with get_connection(db_path) as conn:
        conn.execute("UPDATE learning_goals SET is_active = 0 WHERE is_active = 1;")
        cursor = conn.execute(
            """
            INSERT INTO learning_goals (
                goal_text, target_days, daily_minutes, skill_level, is_active, created_at
            )
            VALUES (?, ?, ?, ?, 1, ?)
            """,
            (goal.goal_text, goal.target_days, goal.daily_minutes, goal.skill_level, now),
        )
        row = conn.execute(
            "SELECT * FROM learning_goals WHERE id = ?",
            (cursor.lastrowid,),
        ).fetchone()

    return LearningGoalOut(
        id=row["id"],
        goal_text=row["goal_text"],
        target_days=row["target_days"],
        daily_minutes=row["daily_minutes"],
        skill_level=row["skill_level"],
        is_active=bool(row["is_active"]),
        created_at=row["created_at"],
    )


def get_active_goal(db_path: Path | None = None) -> LearningGoalOut | None:
    """Return the currently active learning goal, if one exists."""
    init_db(db_path)
    with get_connection(db_path) as conn:
        row = conn.execute(
            "SELECT * FROM learning_goals WHERE is_active = 1 ORDER BY id DESC LIMIT 1"
        ).fetchone()
    if row is None:
        return None
    return LearningGoalOut(
        id=row["id"],
        goal_text=row["goal_text"],
        target_days=row["target_days"],
        daily_minutes=row["daily_minutes"],
        skill_level=row["skill_level"],
        is_active=bool(row["is_active"]),
        created_at=row["created_at"],
    )


def _upsert_skills_for_item(
    conn: sqlite3.Connection,
    goal_id: int,
    item_id: int,
    skill_names: list[str],
    now: str,
) -> list[ImportedSkillOut]:
    """Insert ordered skills for a goal while avoiding duplicate skill names."""
    results: list[ImportedSkillOut] = []
    prev_skill_id: int | None = None

    for raw_name in skill_names:
        clean_name = normalize_skill_name(raw_name)
        if not clean_name:
            continue

        existing = conn.execute(
            """
            SELECT id, name, prerequisite_skill_id, status
            FROM skills
            WHERE goal_id = ? AND LOWER(name) = LOWER(?)
            """,
            (goal_id, clean_name),
        ).fetchone()

        if existing is not None:
            results.append(
                ImportedSkillOut(
                    id=existing["id"],
                    name=existing["name"],
                    prerequisite_skill_id=existing["prerequisite_skill_id"],
                    is_new=False,
                    status=existing["status"],
                )
            )
            prev_skill_id = existing["id"]
            continue

        cursor = conn.execute(
            """
            INSERT INTO skills (goal_id, name, prerequisite_skill_id, source_item_id, status, created_at)
            VALUES (?, ?, ?, ?, 'pending', ?)
            """,
            (goal_id, clean_name, prev_skill_id, item_id, now),
        )
        new_id = cursor.lastrowid
        results.append(
            ImportedSkillOut(
                id=new_id,
                name=clean_name,
                prerequisite_skill_id=prev_skill_id,
                is_new=True,
                status="pending",
            )
        )
        prev_skill_id = new_id

    return results


def import_content_item(
    data: ImportContentInput,
    db_path: Path | None = None,
) -> ImportContentOut:
    """Store normalized content, check idempotency, detect near-duplicates, and link skills."""
    goal = get_active_goal(db_path)
    if goal is None:
        raise ValueError("No active learning goal. Call set_learning_goal first.")

    content_hash = compute_content_hash(data.raw_text)
    now = utc_now_iso()

    with get_connection(db_path) as conn:
        existing = conn.execute(
            """
            SELECT c.*, orig.title AS canonical_title
            FROM content_items c
            LEFT JOIN content_items orig ON orig.id = c.canonical_item_id
            WHERE c.goal_id = ? AND c.content_hash = ?
            """,
            (goal.id, content_hash),
        ).fetchone()

        if existing is not None:
            linked_skills = conn.execute(
                "SELECT id, name, prerequisite_skill_id, status FROM skills WHERE source_item_id = ?",
                (existing["id"],),
            ).fetchall()
            return ImportContentOut(
                content_id=existing["id"],
                goal_id=goal.id,
                platform=existing["platform"],
                title=existing["title"],
                already_imported=True,
                is_duplicate=bool(existing["is_duplicate"]),
                duplicate_of_id=existing["canonical_item_id"],
                duplicate_of_title=existing["canonical_title"],
                similarity_score=1.0,
                skills=[
                    ImportedSkillOut(
                        id=s["id"],
                        name=s["name"],
                        prerequisite_skill_id=s["prerequisite_skill_id"],
                        is_new=False,
                        status=s["status"],
                    )
                    for s in linked_skills
                ],
                recommendation="Already imported earlier; skipped duplicate write.",
            )

        candidates = conn.execute(
            """
            SELECT id, title, raw_text
            FROM content_items
            WHERE goal_id = ? AND is_duplicate = 0
            ORDER BY id ASC
            """,
            (goal.id,),
        ).fetchall()

        best_score = 0.0
        best_match: sqlite3.Row | None = None
        for cand in candidates:
            cand_skills_rows = conn.execute(
                "SELECT name FROM skills WHERE source_item_id = ?",
                (cand["id"],),
            ).fetchall()
            cand_skills = [row["name"] for row in cand_skills_rows]
            score = combined_similarity(data.raw_text, data.skills, cand["raw_text"], cand_skills)
            if score > best_score:
                best_score = score
                best_match = cand

        is_duplicate = best_match is not None and best_score >= DEFAULT_DUPLICATE_THRESHOLD
        canonical_id = best_match["id"] if is_duplicate and best_match is not None else None
        canonical_title = best_match["title"] if is_duplicate and best_match is not None else None

        cursor = conn.execute(
            """
            INSERT INTO content_items (
                goal_id, platform, source_url, title, raw_text,
                content_hash, is_duplicate, canonical_item_id, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                goal.id,
                data.platform,
                data.source_url,
                data.title,
                data.raw_text,
                content_hash,
                int(is_duplicate),
                canonical_id,
                now,
            ),
        )
        new_item_id = cursor.lastrowid
        skills_out = _upsert_skills_for_item(conn, goal.id, new_item_id, data.skills, now)

    if is_duplicate and canonical_title is not None:
        recommendation = (
            f"Skip as primary study source ({int(best_score * 100)}% overlap with "
            f"'{canonical_title}')."
        )
    else:
        recommendation = "Keep as primary study source and practice its extracted skills."

    return ImportContentOut(
        content_id=new_item_id,
        goal_id=goal.id,
        platform=data.platform,
        title=data.title,
        already_imported=False,
        is_duplicate=is_duplicate,
        duplicate_of_id=canonical_id,
        duplicate_of_title=canonical_title,
        similarity_score=best_score,
        skills=skills_out,
        recommendation=recommendation,
    )


def get_skill_map(db_path: Path | None = None) -> list[dict[str, object]]:
    """Return ordered skills with prerequisite and source details for the active goal."""
    goal = get_active_goal(db_path)
    if goal is None:
        return []

    with get_connection(db_path) as conn:
        rows = conn.execute(
            """
            SELECT
                s.id,
                s.name,
                s.status,
                prereq.name AS prerequisite_name,
                c.title AS source_title,
                c.platform AS source_platform
            FROM skills s
            LEFT JOIN skills prereq ON prereq.id = s.prerequisite_skill_id
            JOIN content_items c ON c.id = s.source_item_id
            WHERE s.goal_id = ?
            ORDER BY s.id ASC
            """,
            (goal.id,),
        ).fetchall()

    return [dict(row) for row in rows]


def _create_or_get_task_for_skill(
    conn: sqlite3.Connection,
    goal_id: int,
    daily_minutes: int,
    skill_row: sqlite3.Row,
    is_review: bool,
    now: str,
) -> sqlite3.Row:
    """Reuse an open task for the skill or create a focused daily practice task."""
    existing = conn.execute(
        """
        SELECT * FROM practice_tasks
        WHERE goal_id = ? AND skill_id = ? AND status = 'pending'
        ORDER BY id DESC LIMIT 1
        """,
        (goal_id, skill_row["id"]),
    ).fetchone()
    if existing is not None:
        return existing

    skill_name = skill_row["name"]
    if is_review:
        title = f"Review and re-prove: {skill_name}"
        instructions = (
            f"Spend {min(daily_minutes, 15)} minutes recalling {skill_name} from memory "
            "and write a short working example or explanation without checking notes."
        )
        criteria = f"Explain {skill_name} accurately in your own words or commit a small follow-up test."
    else:
        title = f"Build small proof for: {skill_name}"
        instructions = (
            f"Spend {daily_minutes} minutes studying '{skill_row['source_title']}', "
            f"then implement or explain one concrete piece of {skill_name}."
        )
        criteria = f"Submit a GitHub commit/repo link or 40+ char explanation demonstrating {skill_name}."

    cursor = conn.execute(
        """
        INSERT INTO practice_tasks (
            goal_id, skill_id, title, instructions, acceptance_criteria, status, created_at
        )
        VALUES (?, ?, ?, ?, ?, 'pending', ?)
        """,
        (goal_id, skill_row["id"], title, instructions, criteria, now),
    )
    return conn.execute(
        "SELECT * FROM practice_tasks WHERE id = ?",
        (cursor.lastrowid,),
    ).fetchone()


def generate_daily_plan(db_path: Path | None = None) -> DailyPlanOut:
    """Pick today's single highest-priority learning, review, or practice task."""
    goal = get_active_goal(db_path)
    if goal is None:
        raise ValueError("No active learning goal. Call set_learning_goal first.")

    now = utc_now_iso()
    with get_connection(db_path) as conn:
        due_reviews = conn.execute(
            """
            SELECT r.id AS review_id, s.id, s.name, c.title AS source_title,
                   c.platform AS source_platform, c.source_url
            FROM review_schedule r
            JOIN skills s ON s.id = r.skill_id
            JOIN content_items c ON c.id = s.source_item_id
            WHERE s.goal_id = ? AND r.completed_at IS NULL AND r.due_at <= ?
            ORDER BY r.due_at ASC, r.id ASC
            """,
            (goal.id, now),
        ).fetchall()

        if due_reviews:
            top = due_reviews[0]
            task = _create_or_get_task_for_skill(conn, goal.id, goal.daily_minutes, top, True, now)
            return DailyPlanOut(
                goal_text=goal.goal_text,
                daily_minutes=goal.daily_minutes,
                focus_type="review_due",
                task_id=task["id"],
                skill_id=top["id"],
                skill_name=top["name"],
                source_title=top["source_title"],
                source_platform=top["source_platform"],
                source_url=top["source_url"],
                practice_title=task["title"],
                instructions=task["instructions"],
                acceptance_criteria=task["acceptance_criteria"],
                recall_prompt=f"Without looking at '{top['source_title']}', how does {top['name']} work and why does it matter?",
                due_reviews_count=len(due_reviews),
            )

        pending_task = conn.execute(
            """
            SELECT t.*, s.name AS skill_name, c.title AS source_title,
                   c.platform AS source_platform, c.source_url
            FROM practice_tasks t
            JOIN skills s ON s.id = t.skill_id
            JOIN content_items c ON c.id = s.source_item_id
            WHERE t.goal_id = ? AND t.status = 'pending'
            ORDER BY t.id ASC LIMIT 1
            """,
            (goal.id,),
        ).fetchone()

        if pending_task is not None:
            return DailyPlanOut(
                goal_text=goal.goal_text,
                daily_minutes=goal.daily_minutes,
                focus_type="new_skill",
                task_id=pending_task["id"],
                skill_id=pending_task["skill_id"],
                skill_name=pending_task["skill_name"],
                source_title=pending_task["source_title"],
                source_platform=pending_task["source_platform"],
                source_url=pending_task["source_url"],
                practice_title=pending_task["title"],
                instructions=pending_task["instructions"],
                acceptance_criteria=pending_task["acceptance_criteria"],
                recall_prompt=f"Explain the core idea of {pending_task['skill_name']} in 2-3 sentences.",
                due_reviews_count=0,
            )

        next_skill = conn.execute(
            """
            SELECT s.id, s.name, c.title AS source_title, c.platform AS source_platform, c.source_url
            FROM skills s
            JOIN content_items c ON c.id = s.source_item_id
            LEFT JOIN skills prereq ON prereq.id = s.prerequisite_skill_id
            WHERE s.goal_id = ?
              AND s.status IN ('pending', 'in_progress')
              AND (s.prerequisite_skill_id IS NULL OR prereq.status = 'proven')
            ORDER BY s.id ASC LIMIT 1
            """,
            (goal.id,),
        ).fetchone()

        if next_skill is not None:
            conn.execute(
                "UPDATE skills SET status = 'in_progress' WHERE id = ? AND status = 'pending'",
                (next_skill["id"],),
            )
            task = _create_or_get_task_for_skill(conn, goal.id, goal.daily_minutes, next_skill, False, now)
            return DailyPlanOut(
                goal_text=goal.goal_text,
                daily_minutes=goal.daily_minutes,
                focus_type="new_skill",
                task_id=task["id"],
                skill_id=next_skill["id"],
                skill_name=next_skill["name"],
                source_title=next_skill["source_title"],
                source_platform=next_skill["source_platform"],
                source_url=next_skill["source_url"],
                practice_title=task["title"],
                instructions=task["instructions"],
                acceptance_criteria=task["acceptance_criteria"],
                recall_prompt=f"What problem does {next_skill['name']} solve, and when would you apply it?",
                due_reviews_count=0,
            )

        total_skills = conn.execute(
            "SELECT COUNT(*) AS cnt FROM skills WHERE goal_id = ?",
            (goal.id,),
        ).fetchone()["cnt"]

    if total_skills == 0:
        return DailyPlanOut(
            goal_text=goal.goal_text,
            daily_minutes=goal.daily_minutes,
            focus_type="empty_library",
            practice_title="Import your first learning source",
            instructions="Call import_content with a YouTube transcript, LinkedIn post, or study notes first.",
            acceptance_criteria="At least one non-empty content item with extracted skills is saved.",
            recall_prompt="What specific skill do you want to practice first today?",
            due_reviews_count=0,
        )

    return DailyPlanOut(
        goal_text=goal.goal_text,
        daily_minutes=goal.daily_minutes,
        focus_type="completed",
        practice_title="All imported skills proven",
        instructions="Import new content or wait for your next spaced-repetition review.",
        acceptance_criteria="All current skills in this goal have verified evidence.",
        recall_prompt="Which proven skill can you combine into a small portfolio project?",
        due_reviews_count=0,
    )


def submit_practice_evidence(
    data: SubmitPracticeInput,
    db_path: Path | None = None,
) -> SubmitPracticeOut:
    """Verify practice proof, store evidence, mark skill proven, and schedule next review."""
    now = utc_now_iso()
    with get_connection(db_path) as conn:
        task = conn.execute(
            """
            SELECT t.*, s.name AS skill_name, s.status AS skill_status
            FROM practice_tasks t
            JOIN skills s ON s.id = t.skill_id
            WHERE t.id = ?
            """,
            (data.task_id,),
        ).fetchone()

        if task is None:
            raise ValueError(f"Practice task {data.task_id} not found.")

        verified, summary = verify_evidence(
            evidence_type=data.evidence_type,
            evidence_ref=data.evidence_ref,
            notes=data.notes,
            skill_name=task["skill_name"],
            acceptance_criteria=task["acceptance_criteria"],
        )

        conn.execute(
            """
            INSERT INTO evidence_items (
                task_id, evidence_type, evidence_ref, notes, verified, verification_summary, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                task["id"],
                data.evidence_type,
                data.evidence_ref.strip(),
                data.notes.strip(),
                int(verified),
                summary,
                now,
            ),
        )

        if not verified:
            return SubmitPracticeOut(
                task_id=task["id"],
                skill_id=task["skill_id"],
                skill_name=task["skill_name"],
                verified=False,
                verification_summary=summary,
                skill_status=task["skill_status"],
            )

        conn.execute("UPDATE practice_tasks SET status = 'completed' WHERE id = ?", (task["id"],))
        conn.execute("UPDATE skills SET status = 'proven' WHERE id = ?", (task["skill_id"],))

        last_review = conn.execute(
            """
            SELECT interval_days FROM review_schedule
            WHERE skill_id = ?
            ORDER BY id DESC LIMIT 1
            """,
            (task["skill_id"],),
        ).fetchone()
        prev_interval = last_review["interval_days"] if last_review is not None else None

        conn.execute(
            """
            UPDATE review_schedule
            SET completed_at = ?, last_score = 1
            WHERE skill_id = ? AND completed_at IS NULL
            """,
            (now, task["skill_id"]),
        )

        next_interval, due_at = compute_next_review(prev_interval)
        conn.execute(
            """
            INSERT INTO review_schedule (skill_id, due_at, interval_days)
            VALUES (?, ?, ?)
            """,
            (task["skill_id"], due_at, next_interval),
        )

    return SubmitPracticeOut(
        task_id=task["id"],
        skill_id=task["skill_id"],
        skill_name=task["skill_name"],
        verified=True,
        verification_summary=summary,
        skill_status="proven",
        next_review_at=due_at,
        next_interval_days=next_interval,
    )


def get_progress_summary(db_path: Path | None = None) -> dict[str, object]:
    """Return measurable learning, deduplication, and proof metrics for the active goal."""
    goal = get_active_goal(db_path)
    if goal is None:
        return {"active_goal": None}

    with get_connection(db_path) as conn:
        content_stats = conn.execute(
            """
            SELECT
                COUNT(*) AS total_imports,
                COALESCE(SUM(CASE WHEN is_duplicate = 1 THEN 1 ELSE 0 END), 0) AS duplicates_filtered
            FROM content_items
            WHERE goal_id = ?
            """,
            (goal.id,),
        ).fetchone()
        skill_stats = conn.execute(
            """
            SELECT
                COUNT(*) AS total_skills,
                COALESCE(SUM(CASE WHEN status = 'proven' THEN 1 ELSE 0 END), 0) AS proven_skills,
                COALESCE(SUM(CASE WHEN status != 'proven' THEN 1 ELSE 0 END), 0) AS remaining_skills
            FROM skills
            WHERE goal_id = ?
            """,
            (goal.id,),
        ).fetchone()
        verified_evidence = conn.execute(
            """
            SELECT COUNT(*) AS cnt
            FROM evidence_items e
            JOIN practice_tasks t ON t.id = e.task_id
            WHERE t.goal_id = ? AND e.verified = 1
            """,
            (goal.id,),
        ).fetchone()["cnt"]

    return {
        "active_goal": goal.goal_text,
        "total_imports": content_stats["total_imports"],
        "duplicates_filtered": content_stats["duplicates_filtered"],
        "total_skills": skill_stats["total_skills"],
        "proven_skills": skill_stats["proven_skills"],
        "remaining_skills": skill_stats["remaining_skills"],
        "verified_evidence_count": verified_evidence,
    }

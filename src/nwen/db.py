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
    ImportContentInput,
    ImportContentOut,
    ImportedSkillOut,
    LearningGoalOut,
    SetGoalInput,
)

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

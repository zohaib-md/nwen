"""SQLite persistence layer for nwen."""

from datetime import datetime, timezone
import os
from pathlib import Path
import sqlite3

from nwen.models import LearningGoalOut, SetGoalInput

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

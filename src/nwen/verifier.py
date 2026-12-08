"""Evidence verification and spaced-repetition scheduling for nwen."""

from datetime import datetime, timedelta, timezone
import re

from nwen.dedup import tokenize
from nwen.models import EvidenceType

GITHUB_COMMIT_RE = re.compile(
    r"^https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/commit/[0-9a-fA-F]{7,40}/?$"
)
GITHUB_REPO_RE = re.compile(
    r"^https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+(?:/tree/[^/\s]+.*)?/?$"
)

REVIEW_INTERVALS_DAYS = (2, 7, 30)


def verify_evidence(
    evidence_type: EvidenceType,
    evidence_ref: str,
    notes: str,
    skill_name: str,
    acceptance_criteria: str,
) -> tuple[bool, str]:
    """Check whether submitted proof satisfies task requirements."""
    ref = evidence_ref.strip()
    clean_notes = notes.strip()

    if evidence_type == "github_commit":
        if not GITHUB_COMMIT_RE.match(ref):
            return (
                False,
                "Invalid GitHub commit URL. Expected https://github.com/<owner>/<repo>/commit/<sha>.",
            )
        if len(clean_notes) < 15:
            return (
                False,
                "Add a short explanation (at least 15 characters) in notes describing what the commit proves.",
            )
        return (True, "Verified GitHub commit URL and implementation summary.")

    if evidence_type == "github_repo":
        if not GITHUB_REPO_RE.match(ref):
            return (
                False,
                "Invalid GitHub repository URL. Expected https://github.com/<owner>/<repo>.",
            )
        if len(clean_notes) < 15:
            return (
                False,
                "Add a short explanation (at least 15 characters) in notes describing what you built.",
            )
        return (True, "Verified GitHub repository URL and implementation summary.")

    combined = f"{ref} {clean_notes}".strip()
    if len(combined) < 40:
        return (
            False,
            "Written proof is too brief. Provide at least 40 characters explaining what you learned or built.",
        )

    expected_tokens = tokenize(f"{skill_name} {acceptance_criteria}")
    submitted_tokens = tokenize(combined)
    if expected_tokens and not (expected_tokens & submitted_tokens):
        return (
            False,
            f"Proof does not reference concepts from '{skill_name}' or the acceptance criteria.",
        )

    return (True, "Verified written proof against skill and acceptance criteria.")


def compute_next_review(
    previous_interval_days: int | None,
    now: datetime | None = None,
) -> tuple[int, str]:
    """Compute the next spaced-repetition interval (2 -> 7 -> 30 days) and UTC due timestamp."""
    current = now or datetime.now(timezone.utc)
    if previous_interval_days is None:
        next_interval = REVIEW_INTERVALS_DAYS[0]
    elif previous_interval_days < REVIEW_INTERVALS_DAYS[1]:
        next_interval = REVIEW_INTERVALS_DAYS[1]
    else:
        next_interval = REVIEW_INTERVALS_DAYS[2]

    due_at = (current + timedelta(days=next_interval)).isoformat()
    return (next_interval, due_at)

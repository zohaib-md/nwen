"""Text normalization, hashing, and near-duplicate detection for nwen."""

import hashlib
import re

STOP_WORDS = frozenset(
    {
        "a", "an", "and", "are", "as", "at", "be", "but", "by", "for",
        "from", "has", "have", "how", "i", "in", "into", "is", "it",
        "its", "of", "on", "or", "our", "so", "that", "the", "their",
        "this", "to", "use", "using", "we", "what", "when", "with", "you",
        "your",
    }
)

DEFAULT_DUPLICATE_THRESHOLD = 0.40


def normalize_text(text: str) -> str:
    """Lowercase text and collapse repeated whitespace for stable comparison."""
    cleaned = re.sub(r"[^\w\s]", " ", text.lower())
    return " ".join(cleaned.split())


def compute_content_hash(text: str) -> str:
    """Return SHA-256 hex digest of normalized text for idempotent imports."""
    normalized = normalize_text(text)
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def tokenize(text: str) -> set[str]:
    """Extract meaningful lowercase tokens excluding common stop words."""
    words = normalize_text(text).split()
    return {word for word in words if len(word) > 2 and word not in STOP_WORDS}


def jaccard_similarity(left: set[str], right: set[str]) -> float:
    """Compute intersection-over-union similarity between two token sets."""
    if not left or not right:
        return 0.0
    union = left | right
    if not union:
        return 0.0
    return len(left & right) / len(union)


def normalize_skill_name(skill: str) -> str:
    """Clean skill label whitespace and casing."""
    return " ".join(skill.strip().split())


def combined_similarity(
    text_a: str,
    skills_a: list[str],
    text_b: str,
    skills_b: list[str],
) -> float:
    """Blend text overlap and skill overlap into a single similarity score."""
    text_score = jaccard_similarity(tokenize(text_a), tokenize(text_b))
    norm_skills_a = {normalize_skill_name(s).lower() for s in skills_a if s.strip()}
    norm_skills_b = {normalize_skill_name(s).lower() for s in skills_b if s.strip()}

    if norm_skills_a and norm_skills_b:
        skill_score = jaccard_similarity(norm_skills_a, norm_skills_b)
        return round((0.6 * text_score) + (0.4 * skill_score), 4)
    return round(text_score, 4)

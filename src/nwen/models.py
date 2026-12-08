"""Validated input and output schemas for nwen."""

from typing import Literal
from pydantic import BaseModel, Field

SkillLevel = Literal["beginner", "intermediate", "advanced"]
Platform = Literal["youtube", "linkedin", "github", "notes"]


class SetGoalInput(BaseModel):
    """Input schema for setting a user's active learning goal."""

    goal_text: str = Field(
        ...,
        min_length=5,
        max_length=500,
        description="What the user wants to learn or build.",
    )
    target_days: int = Field(
        default=14,
        ge=1,
        le=365,
        description="Number of days to achieve the goal.",
    )
    daily_minutes: int = Field(
        default=30,
        ge=5,
        le=480,
        description="Available study and practice minutes per day.",
    )
    skill_level: SkillLevel = Field(
        default="beginner",
        description="Current skill level for this topic.",
    )


class LearningGoalOut(BaseModel):
    """Structured representation of a saved learning goal."""

    id: int
    goal_text: str
    target_days: int
    daily_minutes: int
    skill_level: SkillLevel
    is_active: bool
    created_at: str


class ImportContentInput(BaseModel):
    """Input schema for importing saved content into the active goal."""

    platform: Platform = Field(
        ...,
        description="Source platform: youtube, linkedin, github, or notes.",
    )
    title: str = Field(
        ...,
        min_length=3,
        max_length=200,
        description="Short title of the video, post, repo, or note.",
    )
    raw_text: str = Field(
        ...,
        min_length=20,
        max_length=50000,
        description="Transcript, pasted post text, README, or study notes.",
    )
    source_url: str | None = Field(
        default=None,
        description="Optional original URL for attribution.",
    )
    skills: list[str] = Field(
        default_factory=list,
        max_length=15,
        description="Ordered list of core skills taught by this content.",
    )


class ImportedSkillOut(BaseModel):
    """Skill created or reused during content import."""

    id: int
    name: str
    prerequisite_skill_id: int | None
    is_new: bool
    status: str


class ImportContentOut(BaseModel):
    """Result returned after importing and deduplicating content."""

    content_id: int
    goal_id: int
    platform: Platform
    title: str
    already_imported: bool
    is_duplicate: bool
    duplicate_of_id: int | None
    duplicate_of_title: str | None
    similarity_score: float
    skills: list[ImportedSkillOut]
    recommendation: str

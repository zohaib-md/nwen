"""Validated input and output schemas for nwen."""

from typing import Literal
from pydantic import BaseModel, Field

SkillLevel = Literal["beginner", "intermediate", "advanced"]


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

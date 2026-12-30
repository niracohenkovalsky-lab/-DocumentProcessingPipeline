from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from pipeline.domain.types import Category


class Prediction(BaseModel):
    """What a classifier must return. Anything else is a failure, never UNKNOWN."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    token_id: UUID
    category: Category
    confidence: float = Field(ge=0, le=1)
    reasoning: str | None = Field(default=None, max_length=300)

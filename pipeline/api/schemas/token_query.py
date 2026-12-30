from pydantic import BaseModel, ConfigDict, Field

from pipeline.domain.types import Category, TokenStatus


class TokenQuery(BaseModel):
    """Filters and paging. An unknown name is an error, so a typo cannot return wrong data."""

    model_config = ConfigDict(extra="forbid")
    classification: Category | None = None
    entity_type: str | None = Field(default=None, pattern=r"^[A-Z_]{1,32}$")
    page: int | None = Field(default=None, ge=1)
    status: TokenStatus | None = None
    limit: int = Field(default=50, ge=1, le=200)
    cursor: str | None = None

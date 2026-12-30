from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from pipeline.domain.types import DOCUMENT_ID_PATTERN


class Cursor(BaseModel):
    """The last token already sent, plus what the list was about."""

    model_config = ConfigDict(extra="forbid")
    document_id: str = Field(pattern=DOCUMENT_ID_PATTERN)
    seq: int = Field(ge=0, lt=2**31)
    run_id: UUID
    filters: dict[str, str | int]

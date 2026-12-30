from datetime import datetime
from uuid import UUID

from pydantic import BaseModel

from pipeline.domain.types import Category, TokenStatus


class TokenResponse(BaseModel):
    token_id: UUID
    document_id: str
    run_id: UUID
    seq: int
    text: str
    entity_type: str
    page: int
    sentence: int
    char_start: int
    char_end: int
    status: TokenStatus
    classification: Category | None
    confidence: float | None
    reasoning: str | None
    model: str | None
    error_code: str | None
    classified_at: datetime | None

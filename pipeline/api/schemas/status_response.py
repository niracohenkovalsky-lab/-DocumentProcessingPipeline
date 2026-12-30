from datetime import datetime
from uuid import UUID

from pydantic import BaseModel

from pipeline.domain.types import DocumentStatus


class StatusResponse(BaseModel):
    document_id: str
    run_id: UUID
    status: DocumentStatus
    processed_count: int
    total_tokens: int | None
    pending_count: int
    processing_count: int
    failed_count: int
    failure_stage: str | None
    error_code: str | None
    created_at: datetime
    extraction_started_at: datetime | None
    extraction_ended_at: datetime | None
    classification_started_at: datetime | None
    classification_ended_at: datetime | None
    extraction_seconds: float | None
    classification_seconds: float | None

from uuid import UUID

from pydantic import BaseModel

from pipeline.domain.types import DocumentStatus


class RunResponse(BaseModel):
    document_id: str
    run_id: UUID
    status: DocumentStatus
    status_url: str

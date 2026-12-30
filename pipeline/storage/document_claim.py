from dataclasses import dataclass
from uuid import UUID


@dataclass(frozen=True)
class DocumentClaim:
    document_id: str
    run_id: UUID
    claim_id: UUID
    attempts: int
    source_text: str

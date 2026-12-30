from dataclasses import dataclass
from uuid import UUID


@dataclass(frozen=True)
class RunInfo:
    document_id: str
    run_id: UUID
    status: str
    changed: bool  # False when the request had nothing to do

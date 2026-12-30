from dataclasses import dataclass
from uuid import UUID

from pipeline.domain.token_input import TokenInput


@dataclass(frozen=True)
class TokenClaim:
    document_id: str
    run_id: UUID
    claim_id: UUID
    attempts: int
    token: TokenInput

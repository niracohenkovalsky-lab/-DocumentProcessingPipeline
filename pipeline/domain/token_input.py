from uuid import UUID

from pipeline.domain.occurrence import Occurrence


class TokenInput(Occurrence):
    token_id: UUID

from pydantic import Field

from pipeline.api.schemas.token_query import TokenQuery
from pipeline.domain.types import DOCUMENT_ID_PATTERN


class AllTokensQuery(TokenQuery):
    document_id: str | None = Field(default=None, pattern=DOCUMENT_ID_PATTERN)

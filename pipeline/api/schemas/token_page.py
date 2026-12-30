from pydantic import BaseModel

from pipeline.api.schemas.token_response import TokenResponse


class TokenPage(BaseModel):
    items: list[TokenResponse]
    next_cursor: str | None

from pydantic import BaseModel, Field


class Occurrence(BaseModel):
    """One mention found by the extractor. source[char_start:char_end] == text."""

    text: str = Field(min_length=1)
    entity_type: str
    page: int = Field(ge=1)
    sentence: int = Field(ge=1)
    char_start: int = Field(ge=0)
    char_end: int = Field(gt=0)
    context: str

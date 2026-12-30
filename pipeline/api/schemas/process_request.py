from pydantic import BaseModel, ConfigDict, Field, field_validator

from pipeline.api.schemas.text_rules import check_text
from pipeline.domain.types import DOCUMENT_ID_PATTERN


class ProcessRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    document_id: str = Field(pattern=DOCUMENT_ID_PATTERN)
    text: str

    _text = field_validator("text")(check_text)

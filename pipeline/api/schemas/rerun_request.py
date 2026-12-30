from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, model_validator

from pipeline.api.schemas.text_rules import check_text


class RerunRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mode: Literal["partial", "full"]
    expected_run_id: UUID
    text: str | None = None

    @model_validator(mode="after")
    def check(self):
        if self.text is not None:
            if self.mode == "partial":
                raise ValueError("text is only allowed in full mode")
            check_text(self.text)
        return self

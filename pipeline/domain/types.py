"""The fixed words of the system."""

from typing import Literal

# Keep in sync with the CHECK on tokens.classification in the migration.
Category = Literal["PERSON", "COMPANY", "ADDRESS", "DATE", "LOCATION", "UNKNOWN"]
TokenStatus = Literal["PENDING", "PROCESSING", "CLASSIFIED", "FAILED"]
DocumentStatus = Literal["QUEUED", "EXTRACTING", "CLASSIFYING", "COMPLETED", "FAILED"]
DOCUMENT_ID_PATTERN = r"^[A-Za-z0-9_-]{1,128}$"

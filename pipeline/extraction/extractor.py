from typing import Protocol

from pipeline.domain.occurrence import Occurrence


class Extractor(Protocol):
    """Swap in a real NLP library by writing another class with this method."""

    def extract(self, text: str) -> list[Occurrence]: ...

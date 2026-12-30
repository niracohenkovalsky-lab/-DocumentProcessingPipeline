"""Small builders shared by the tests."""

import json
from uuid import uuid4

from pipeline.domain.occurrence import Occurrence
from pipeline.domain.prediction import Prediction
from pipeline.domain.token_input import TokenInput


def occurrences(count: int) -> list[Occurrence]:
    return [Occurrence(text=f"Name{i}", entity_type="PERSON", page=1 + i // 10, sentence=1,
                       char_start=i * 10, char_end=i * 10 + 5, context=f"Name{i} spoke.")
            for i in range(count)]


def answer(claim, category="PERSON") -> Prediction:
    return Prediction(token_id=claim.token.token_id, category=category, confidence=0.9)


def submit_extracted(store, document_id="doc-1", count=3):
    """A document whose tokens are ready to classify."""
    run = store.submit(document_id, "some text")
    claim = store.claim_document()
    assert claim.document_id == document_id
    assert store.publish_extraction(claim, occurrences(count))
    return run


def token(text="Acme Corp", entity_type="ORG", context="Acme Corp grew.") -> TokenInput:
    return TokenInput(token_id=uuid4(), text=text, entity_type=entity_type, page=1, sentence=1,
                      char_start=0, char_end=len(text), context=context)


def reply(token: TokenInput, **changes) -> str:
    """The JSON text of a valid model answer, with some fields changed."""
    return json.dumps({"token_id": str(token.token_id), "category": "COMPANY",
                       "confidence": 0.9, "reasoning": "because"} | changes)

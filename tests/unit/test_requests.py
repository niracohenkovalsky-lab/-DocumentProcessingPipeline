"""Input that PostgreSQL cannot store must be rejected at the door."""

from uuid import uuid4

import pytest
from pydantic import ValidationError

from pipeline.api.schemas.process_request import ProcessRequest
from pipeline.api.schemas.rerun_request import RerunRequest


@pytest.mark.parametrize("text", ["", "  \n", "a\x00b", "a\ud800b"])
def test_text_that_cannot_be_stored_is_rejected(text):
    with pytest.raises(ValidationError):
        ProcessRequest(document_id="doc-1", text=text)
    with pytest.raises(ValidationError):
        RerunRequest(mode="full", expected_run_id=uuid4(), text=text)


@pytest.mark.parametrize("document_id", ["", "a b", "a/b", "a\n", "x" * 129])
def test_bad_document_id_is_rejected(document_id):
    with pytest.raises(ValidationError):
        ProcessRequest(document_id=document_id, text="ok")


def test_normal_unicode_text_is_kept_as_it_is():
    text = "Zoë Müller 😀\f\r\n"
    assert ProcessRequest(document_id="doc-1", text=text).text == text

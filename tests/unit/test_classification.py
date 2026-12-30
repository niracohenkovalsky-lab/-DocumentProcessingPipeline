"""A bad model answer is always an error. It never becomes UNKNOWN."""

import json
from uuid import uuid4

import pytest

from pipeline.classification.factory import create_classifier
from pipeline.classification.mock_classifier import MockClassifier
from pipeline.classification.parsing import parse_prediction
from pipeline.classification.provider_error import ProviderError
from pipeline.config import load_settings
from tests.helpers import reply, token


@pytest.mark.parametrize("text, hint, context, expected", [
    ("Acme Corp", "ORG", "Acme Corp grew.", "COMPANY"),
    ("John Smith", "PERSON", "John Smith left.", "PERSON"),
    ("123 Main St", "ADDRESS", "Located at 123 Main St.", "ADDRESS"),
    ("March 2026", "DATE", "It ends in March 2026.", "DATE"),
    ("Paris", "GPE", "An office in Paris.", "LOCATION"),
    ("Jordan", "GPE", "Jordan signed the contract.", "PERSON"),
    ("Jordan", "GPE", "The factory in Jordan opened.", "LOCATION"),
    ("GDPR", "OTHER", "GDPR applies.", "UNKNOWN"),
])
def test_mock_uses_hint_and_context(text, hint, context, expected):
    item = token(text, hint, context)
    result = MockClassifier().classify(item)
    assert (result.category, result.token_id) == (expected, item.token_id)
    assert 0 < result.confidence <= 1 and result.reasoning


def test_mock_journal_has_one_line_per_call(tmp_path):
    path = tmp_path / "journal.jsonl"
    classifier = MockClassifier(journal_path=str(path))
    items = [token(), token()]
    for item in items:
        classifier.classify(item)
    lines = [json.loads(line) for line in path.read_text().splitlines()]
    assert lines == [{"call": n, "token_id": str(t.token_id)} for n, t in enumerate(items, 1)]


def expect_invalid(raw, item):
    with pytest.raises(ProviderError) as error:
        parse_prediction(raw, item)
    assert (error.value.code, error.value.retryable) == ("INVALID_OUTPUT", True)


def test_good_answer_is_accepted():
    item = token()
    assert parse_prediction(reply(item), item).category == "COMPANY"


@pytest.mark.parametrize("change", [
    {"token_id": str(uuid4())}, {"category": "ANIMAL"}, {"confidence": 1.5}, {"extra": 1},
    {"reasoning": 5}, {"confidence": float("nan")}])
def test_answer_with_a_bad_field_is_rejected(change):
    item = token()
    expect_invalid(reply(item, **change), item)


@pytest.mark.parametrize("raw", ["", "not json", "[]", "null", '{"a":1}{"b":2}', "[" * 100_000])
def test_answer_that_is_not_one_json_object_is_rejected(raw):
    expect_invalid(raw, token())


def test_reasoning_is_made_safe_to_store():
    item = token()
    result = parse_prediction(reply(item, reasoning="a\x00" + "b" * 400), item)
    assert result.reasoning == "a" + "b" * 299


def test_default_settings_give_the_mock():
    assert create_classifier(load_settings({})).model_name == "mock-v1"

"""Every span must point at the exact text, on any input."""

import time
from itertools import pairwise

import pytest

from pipeline.extraction.rule_based_extractor import RuleBasedExtractor
from pipeline.processes import ROOT

DOCUMENTS = ROOT / "documents"


def extract(text):
    return RuleBasedExtractor().extract(text)


def found(text):
    return [(o.text, o.entity_type) for o in extract(text)]


def test_assignment_example():
    items = extract("John Smith works at Acme Corp, located at 123 Main St.")
    assert [(o.text, o.entity_type, o.char_start, o.char_end) for o in items] == [
        ("John Smith", "PERSON", 0, 10),
        ("Acme Corp", "ORG", 20, 29),
        ("123 Main St", "ADDRESS", 42, 53),
    ]
    assert {(o.page, o.sentence) for o in items} == {(1, 1)}


@pytest.mark.parametrize("name, low, high", [
    ("small", 5, 10), ("medium", 20, 50), ("large", 100, 400), ("exactly_100", 100, 100)])
def test_sample_documents(name, low, high):
    text = (DOCUMENTS / f"{name}.txt").read_text(encoding="utf-8")
    items = extract(text)
    assert low <= len(items) <= high
    assert all(text[o.char_start:o.char_end] == o.text for o in items)
    assert all(o.text in o.context and len(o.context) <= 500 for o in items)
    assert all(a.char_end <= b.char_start for a, b in pairwise(items)), "sorted, no overlap"


@pytest.mark.parametrize("text, expected", [
    ("signed on March 3, 2026", "March 3, 2026"),
    ("signed on 3 March 2026", "3 March 2026"),
    ("signed in March 2026", "March 2026"),
    ("signed on 2026-03-03", "2026-03-03"),
    ("signed in Q3 2026", "Q3 2026"),
])
def test_date_formats(text, expected):
    assert found(text) == [(expected, "DATE")]


def test_repeated_name_gives_two_tokens():
    assert found("Maya Chen called. Maya Chen left.") == [("Maya Chen", "PERSON")] * 2


def test_pages_and_sentences():
    items = extract("Dr. Maya Chen came. Omar Haddad left.\fZoë Müller stayed.")
    assert [(o.text, o.page, o.sentence) for o in items] == [
        ("Maya Chen", 1, 1), ("Omar Haddad", 1, 2), ("Zoë Müller", 2, 1)]


@pytest.mark.parametrize("text, sentences", [
    ("He works at Acme Inc. Maya Chen left. Omar Haddad came.", [1, 2, 3]),
    ("Dr. Maya Chen came. Omar Haddad left.", [1, 2]),
    ("Acme Inc. reported growth. Omar Haddad left.", [1, 2]),
])
def test_abbreviation_can_end_a_sentence(text, sentences):
    assert [o.sentence for o in extract(text)] == sentences


def test_longest_match_wins():
    assert found("He joined Jordan Bank.") == [("Jordan Bank", "ORG")]


def test_leading_the_and_headings_are_not_names():
    assert found("The Acme Group met The Board.") == [("Acme Group", "ORG")]
    assert found("Annual Report") == []
    assert found("New GDPR rules apply.") == [("GDPR", "OTHER")]


def test_long_place_is_not_the_start_of_a_person():
    assert found("An office in New York City.") == [("New York City", "GPE")]
    assert found("The New York Times wrote.") == [("New York", "GPE")]
    assert found("He joined New York Bank.") == [("New York Bank", "ORG")]
    assert found("Jordan Lee left.") == [("Jordan Lee", "PERSON")]


def test_heading_word_can_be_a_last_name():
    assert found("He met Larry Page.") == [("Larry Page", "PERSON")]
    assert found("Maya Chen Head of Sales") == [("Maya Chen", "PERSON")]
    assert found("Table Page") == []


def test_names_do_not_cross_lines():
    assert found("Maya Chen\nOmar Haddad") == [("Maya Chen", "PERSON"), ("Omar Haddad", "PERSON")]


def test_text_without_entities():
    assert found("nothing to see here.") == []


@pytest.mark.parametrize("word", ["Aa ", "A", "word ", "1 Aa ", "A. ", ".", "\n"])
def test_one_mebibyte_is_fast_and_context_stays_small(word):
    text = (word * (2**20 // len(word) + 1))[:2**20]
    start = time.monotonic()
    items = extract(text)
    assert time.monotonic() - start < 20, "must finish well inside the 60 s lease"
    assert all(len(o.context) <= 500 for o in items)

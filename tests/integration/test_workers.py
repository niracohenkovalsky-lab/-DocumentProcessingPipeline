"""One step of each worker, and the loop around it. Real database, no processes."""

import threading
import time

import psycopg
import pytest

from pipeline.classification.mock_classifier import MockClassifier
from pipeline.classification.provider_error import ProviderError
from pipeline.classification.worker import classify_once
from pipeline.config import settings_for_process
from pipeline.domain.prediction import Prediction
from pipeline.extraction.rule_based_extractor import RuleBasedExtractor
from pipeline.extraction.worker import extract_once
from pipeline.workers.loop import retry_database, run_loop
from pipeline.workers.worker_pause import WorkerPause
from pipeline.workers.worker_stop import WorkerStop
from tests.fakes.fake_classifier import FakeClassifier
from tests.fakes.fake_extractor import FakeExtractor
from tests.helpers import occurrences, submit_extracted

SECRET = "secret document text"


def test_two_token_document_end_to_end(store):
    store.submit("doc-1", "John Smith works at Acme Corp.")
    assert extract_once(store, RuleBasedExtractor())
    assert not extract_once(store, RuleBasedExtractor())
    assert classify_once(store, MockClassifier()) and classify_once(store, MockClassifier())
    assert not classify_once(store, MockClassifier())
    assert store.get_status("doc-1")["status"] == "COMPLETED"
    assert [t["classification"] for t in store.list_tokens(limit=5)] == ["PERSON", "COMPANY"]


@pytest.mark.parametrize("error, code", [
    (ProviderError("TIMEOUT", retryable=True), "TIMEOUT"),
    (ProviderError("INVALID_OUTPUT", retryable=True), "INVALID_OUTPUT"),
    (RuntimeError(SECRET), "INTERNAL_ERROR")])
def test_error_goes_to_retry_and_is_not_leaked(store, caplog, error, code):
    submit_extracted(store, count=1)
    assert classify_once(store, FakeClassifier(error))
    row = store.list_tokens(limit=1)[0]
    assert (row["status"], row["error_code"], row["classification"]) == ("PENDING", code, None)
    assert SECRET not in caplog.text


def test_rate_limit_pauses_the_worker(store):
    submit_extracted(store, count=1)
    with pytest.raises(WorkerPause) as pause:
        classify_once(store, FakeClassifier(ProviderError("RATE_LIMITED", retryable=True)))
    assert pause.value.seconds >= 30
    assert store.list_tokens(limit=1)[0]["status"] == "PENDING"


def test_wrong_key_fails_one_token_and_stops(store):
    submit_extracted(store, count=2)
    bad_key = ProviderError("AUTH_REJECTED", retryable=False, stop_worker=True)
    with pytest.raises(WorkerStop):
        classify_once(store, FakeClassifier(bad_key))
    assert [t["status"] for t in store.list_tokens(limit=5)] == ["FAILED", "PENDING"]


def test_answer_from_before_a_full_rerun_is_dropped(store, caplog):
    run = submit_extracted(store, count=1)

    def rerun_then_answer(token):
        store.rerun("doc-1", run.run_id, "full")
        return Prediction(token_id=token.token_id, category="DATE", confidence=1)

    assert classify_once(store, FakeClassifier(rerun_then_answer))
    assert store.list_tokens(limit=5) == []
    assert "stale_result" in caplog.text


@pytest.mark.parametrize("action", [occurrences(2), RuntimeError(SECRET)])
def test_bad_extraction_is_never_published(store, caplog, action):
    """The spans of `occurrences` do not match this text, so nothing may be saved."""
    store.submit("doc-1", "a different text")
    assert extract_once(store, FakeExtractor(action))
    status = store.get_status("doc-1")
    assert (status["status"], status["error_code"]) == ("QUEUED", "EXTRACTION_ERROR")
    assert store.list_tokens(limit=5) == []
    assert SECRET not in caplog.text


# --- the loop ---

def test_paid_answer_survives_a_short_database_outage():
    results = iter([psycopg.OperationalError(), psycopg.OperationalError(), True])

    def operation():
        result = next(results)
        if isinstance(result, Exception):
            raise result
        return result

    assert retry_database(operation, timeout=5) is True


def test_long_database_outage_is_reported():
    def operation():
        raise psycopg.OperationalError()

    with pytest.raises(psycopg.OperationalError):
        retry_database(operation, timeout=0.2)


def always(error):
    def step():
        raise error
    return step


def test_stop_works_during_a_long_pause():
    stop = threading.Event()
    threading.Timer(0.2, stop.set).start()
    started = time.monotonic()
    assert run_loop(always(WorkerPause(3600)), stop, 0.01, 0.1) == 0
    assert time.monotonic() - started < 3


def test_worker_stop_gives_exit_code_2():
    assert run_loop(always(WorkerStop("AUTH_REJECTED")), threading.Event(), 0.01, 0.1) == 2


def test_loop_continues_after_errors_without_leaking_them(caplog):
    stop = threading.Event()
    results = iter([psycopg.OperationalError(SECRET), RuntimeError(SECRET), True])

    def step():
        result = next(results)
        if isinstance(result, Exception):
            raise result
        stop.set()
        return result

    assert run_loop(step, stop, 0.01, 0.1) == 0
    assert SECRET not in caplog.text


@pytest.mark.parametrize("name, value", [("DATABASE_URL", ""), ("API_PORT", "abc")])
def test_bad_settings_stop_the_process_with_a_clear_message(monkeypatch, capsys, name, value):
    monkeypatch.setenv("DATABASE_URL", "postgresql://x")
    monkeypatch.setenv(name, value)
    with pytest.raises(SystemExit) as exit:
        settings_for_process()
    assert exit.value.code == 2 and name in capsys.readouterr().err

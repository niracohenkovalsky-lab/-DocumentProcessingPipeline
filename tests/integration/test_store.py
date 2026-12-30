"""The recovery rules, tested through the Store with real PostgreSQL locks."""

import time
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest

from pipeline.storage.document_not_found import DocumentNotFound
from pipeline.storage.run_conflict import RunConflict
from tests.helpers import answer, occurrences, submit_extracted

EXPIRED = {"lease_seconds": -1}  # a lease that is already over when it starts


def together(*calls):
    """Run all calls at the same moment in separate threads."""
    barrier = Barrier(len(calls))

    def run(call):
        barrier.wait()
        try:
            return call()
        except RunConflict as error:
            return error

    with ThreadPoolExecutor(len(calls)) as threads:
        return list(threads.map(run, calls))


def finish(store):
    while claim := store.claim_token():
        assert store.save_prediction(claim, answer(claim), "test")


# --- happy path ---

def test_document_goes_from_submit_to_completed(store):
    run = store.submit("doc-1", "some text")
    assert (run.status, run.changed) == ("QUEUED", True)
    assert store.get_status("doc-1")["total_tokens"] is None

    store.publish_extraction(store.claim_document(), occurrences(2))
    first = store.claim_token()
    store.save_prediction(first, answer(first), "test")
    status = store.get_status("doc-1")
    assert (status["status"], status["processed_count"], status["total_tokens"]) == (
        "CLASSIFYING", 1, 2)
    assert status["classification_seconds"] is None

    finish(store)
    status = store.get_status("doc-1")
    assert (status["status"], status["processed_count"]) == ("COMPLETED", 2)
    assert (status["extraction_started_at"] <= status["extraction_ended_at"]
            <= status["classification_started_at"] <= status["classification_ended_at"])
    assert status["extraction_seconds"] >= 0 and status["classification_seconds"] >= 0


def test_document_without_entities_is_completed_at_once(store):
    submit_extracted(store, count=0)
    status = store.get_status("doc-1")
    assert (status["status"], status["total_tokens"]) == ("COMPLETED", 0)
    assert status["classification_seconds"] == 0
    assert store.claim_token() is None


def test_unknown_document(store):
    with pytest.raises(DocumentNotFound):
        store.get_status("missing")


# --- submit ---

def test_two_equal_submits_at_once_create_one_run(store):
    results = together(*[lambda: store.submit("doc-1", "same")] * 2)
    assert results[0].run_id == results[1].run_id
    assert sorted(r.changed for r in results) == [False, True]


def test_changed_text_needs_an_explicit_rerun(store):
    run = store.submit("doc-1", "old")
    with pytest.raises(RunConflict, match="SOURCE_CHANGED") as error:
        store.submit("doc-1", "new")
    assert error.value.current_run_id == run.run_id


# --- claims and leases ---

def test_two_workers_never_get_the_same_token(store):
    submit_extracted(store, count=2)
    first, second = together(store.claim_token, store.claim_token)
    assert first.token.token_id != second.token.token_id


def test_claim_waits_when_the_only_document_is_locked(store, pool):
    """Spec change 1. A short lock by another worker must not look like "no work"."""
    submit_extracted(store)
    with ThreadPoolExecutor(1) as thread:
        with pool.connection() as conn:
            conn.execute("SELECT 1 FROM documents FOR UPDATE")
            waiting = thread.submit(store.claim_token)
            time.sleep(0.3)
            assert not waiting.done()
        assert waiting.result(timeout=5) is not None


def test_documents_take_turns(store):
    submit_extracted(store, "big", 3)
    submit_extracted(store, "small", 3)
    assert [store.claim_token().document_id for _ in range(4)] == ["big", "small"] * 2


def test_late_worker_cannot_save_or_fail_after_a_takeover(store, make_store):
    submit_extracted(store, count=1)
    late = make_store(**EXPIRED).claim_token()
    owner = store.claim_token()
    assert owner.token.token_id == late.token.token_id

    assert not store.save_prediction(late, answer(late, "DATE"), "late")
    assert not store.fail_token(late, "TIMEOUT", None)
    assert store.save_prediction(owner, answer(owner), "owner")
    assert not store.save_prediction(late, answer(late, "DATE"), "late")
    assert store.list_tokens(limit=5)[0]["model"] == "owner"


def test_expired_but_not_taken_over_answer_is_kept(store, make_store):
    """Spec change 3. Nobody else owns the token, so the paid answer is still good."""
    submit_extracted(store, count=1)
    claim = make_store(**EXPIRED).claim_token()
    assert store.save_prediction(claim, answer(claim), "test")


def test_late_extractor_cannot_publish_after_a_takeover(store, make_store):
    store.submit("doc-1", "some text")
    late = make_store(**EXPIRED).claim_document()
    owner = store.claim_document()
    assert not store.publish_extraction(late, occurrences(5))
    assert not store.fail_document(late, "ERROR", None)
    assert store.publish_extraction(owner, occurrences(2))
    assert store.get_status("doc-1")["total_tokens"] == 2


def test_failed_publication_leaves_no_tokens(store):
    """The second row breaks a database rule. The first row must disappear too."""
    store.submit("doc-1", "some text")
    good, bad = occurrences(2)
    bad.page = 0
    with pytest.raises(Exception, match="tokens_page_check"):
        store.publish_extraction(store.claim_document(), [good, bad])
    assert store.list_tokens(limit=5) == []
    assert store.get_status("doc-1")["status"] == "EXTRACTING"


# --- finishing ---

def test_last_two_workers_close_the_document(store):
    for i in range(10):  # a race: repeat it
        submit_extracted(store, f"doc-{i}", 2)
        a, b = store.claim_token(), store.claim_token()
        assert together(lambda: store.save_prediction(a, answer(a), "t"),
                        lambda: store.save_prediction(b, answer(b), "t")) == [True, True]
        assert store.get_status(f"doc-{i}")["status"] == "COMPLETED"


def test_wrong_token_count_fails_and_does_not_block_others(store, pool):
    """Spec change 2."""
    submit_extracted(store, "broken", 1)
    submit_extracted(store, "good", 1)
    with pool.connection() as conn:
        conn.execute("UPDATE documents SET total_tokens = 9 WHERE document_id = 'broken'")
    finish(store)
    broken = store.get_status("broken")
    assert (broken["status"], broken["error_code"]) == ("FAILED", "TOKEN_COUNT_MISMATCH")
    assert store.get_status("good")["status"] == "COMPLETED"


# --- retries ---

def test_failed_token_waits_then_ends_as_failed(make_store):
    store = make_store(max_attempts=2)
    submit_extracted(store, count=1)
    store.fail_token(store.claim_token(), "TIMEOUT", 60)
    assert store.claim_token() is None, "it must wait for the retry delay"
    assert store.get_status("doc-1")["status"] == "CLASSIFYING"


def test_attempts_run_out(make_store):
    store = make_store(max_attempts=2)
    submit_extracted(store, count=1)
    store.fail_token(store.claim_token(), "TIMEOUT", 0)
    store.fail_token(store.claim_token(), "TIMEOUT", 0)
    status = store.get_status("doc-1")
    assert (status["status"], status["failure_stage"], status["failed_count"]) == (
        "FAILED", "classification", 1)
    assert status["classification_ended_at"] is not None


def test_worker_that_always_dies_does_not_loop_forever(make_store):
    store = make_store(max_attempts=2, **EXPIRED)
    submit_extracted(store, count=1)
    assert store.claim_token() and store.claim_token()
    assert store.claim_token() is None
    assert store.list_tokens(limit=1)[0]["error_code"] == "ATTEMPTS_EXHAUSTED"
    assert store.get_status("doc-1")["status"] == "FAILED"


def test_extractor_that_always_dies_does_not_loop_forever(make_store):
    store = make_store(max_attempts=2, **EXPIRED)
    store.submit("doc-1", "some text")
    assert store.claim_document() and store.claim_document()
    assert store.claim_document() is None
    status = store.get_status("doc-1")
    assert (status["status"], status["failure_stage"]) == ("FAILED", "extraction")


# --- reruns ---

def test_partial_rerun_retries_only_failed_tokens(store):
    run = submit_extracted(store, count=3)
    saved = [store.claim_token(), store.claim_token()]
    for claim in saved:
        store.save_prediction(claim, answer(claim), "first")
    store.fail_token(store.claim_token(), "BAD_OUTPUT", None)
    before = store.list_tokens(limit=5, status="CLASSIFIED")
    started = store.get_status("doc-1")["classification_started_at"]

    result = store.rerun("doc-1", run.run_id, "partial")
    assert (result.run_id, result.status, result.changed) == (run.run_id, "CLASSIFYING", True)
    finish(store)
    status = store.get_status("doc-1")
    assert (status["status"], status["processed_count"]) == ("COMPLETED", 3)
    assert status["classification_started_at"] == started
    assert store.list_tokens(limit=5)[:2] == before


def test_partial_rerun_after_failed_extraction(store):
    run = store.submit("doc-1", "some text")
    store.fail_document(store.claim_document(), "ERROR", None)
    assert store.rerun("doc-1", run.run_id, "partial").status == "QUEUED"
    assert store.claim_document().attempts == 1


def test_partial_rerun_of_active_or_finished_work_does_nothing(store):
    run = submit_extracted(store, count=1)
    assert not store.rerun("doc-1", run.run_id, "partial").changed
    finish(store)
    assert store.rerun("doc-1", run.run_id, "partial").status == "COMPLETED"


def test_full_rerun_replaces_everything(store):
    old = submit_extracted(store, count=5)
    finish(store)
    new = store.rerun("doc-1", old.run_id, "full", "shorter")
    status = store.get_status("doc-1")
    assert new.run_id != old.run_id
    assert (status["status"], status["total_tokens"]) == ("QUEUED", None)
    assert status["extraction_started_at"] is None and status["classification_ended_at"] is None
    assert store.list_tokens(limit=10) == []

    claim = store.claim_document()
    assert claim.source_text == "shorter"
    store.publish_extraction(claim, occurrences(2))
    finish(store)
    tokens = store.list_tokens(limit=10)
    assert len(tokens) == 2 and {t["run_id"] for t in tokens} == {new.run_id}


def test_old_workers_cannot_write_into_a_new_run(store):
    old = store.submit("doc-1", "some text")
    old_extraction = store.claim_document()
    middle = store.rerun("doc-1", old.run_id, "full")
    assert not store.publish_extraction(old_extraction, occurrences(5))

    store.publish_extraction(store.claim_document(), occurrences(1))
    old_token = store.claim_token()
    store.rerun("doc-1", middle.run_id, "full")
    assert not store.save_prediction(old_token, answer(old_token), "old")
    assert store.list_tokens(limit=5) == []


def test_two_full_reruns_at_once_replace_only_once(store):
    run = submit_extracted(store)
    results = together(*[lambda: store.rerun("doc-1", run.run_id, "full")] * 2)
    conflict = next(r for r in results if isinstance(r, RunConflict))
    winner = next(r for r in results if not isinstance(r, RunConflict))
    assert conflict.code == "STALE_RUN" and conflict.current_run_id == winner.run_id


# --- queries ---

def test_filters_and_paging(store):
    submit_extracted(store, "doc-a", 12)
    submit_extracted(store, "doc-b", 3)
    claim = store.claim_token()
    store.save_prediction(claim, answer(claim, "DATE"), "test")

    assert [t["seq"] for t in store.list_tokens(limit=50, document_id="doc-a", page=2)] == [10, 11]
    assert [t["token_id"] for t in store.list_tokens(limit=50, classification="DATE")] == [
        claim.token.token_id]
    seen, after = [], None
    while page := store.list_tokens(limit=4, after=after):
        seen += [(t["document_id"], t["seq"]) for t in page]
        after = seen[-1]
    assert seen == [("doc-a", i) for i in range(12)] + [("doc-b", i) for i in range(3)]

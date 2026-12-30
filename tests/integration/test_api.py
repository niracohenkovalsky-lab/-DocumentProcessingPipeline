"""The HTTP contract: codes, one error format, filters and paging."""

from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from pipeline.api.app import create_app
from pipeline.classification.mock_classifier import MockClassifier
from pipeline.classification.worker import classify_once
from pipeline.storage import db
from pipeline.storage.store import Store
from tests.helpers import submit_extracted


@pytest.fixture
def client(store):
    return TestClient(create_app(store), raise_server_exceptions=False)


def code(response):
    return response.status_code, response.json()["error"]["code"]


def test_submit_codes(client):
    body = {"document_id": "doc-1", "text": "John Smith left."}
    first, again = client.post("/process", json=body), client.post("/process", json=body)
    assert (first.status_code, again.status_code) == (202, 200)
    assert first.json() == {"document_id": "doc-1", "run_id": again.json()["run_id"],
                            "status": "QUEUED", "status_url": "/documents/doc-1/status"}
    assert first.headers["location"] == "/documents/doc-1/status"
    changed = client.post("/process", json=body | {"text": "other"})
    assert code(changed) == (409, "SOURCE_CHANGED")
    assert changed.json()["error"]["current_run_id"] == first.json()["run_id"]


@pytest.mark.parametrize("raw", [
    b"not json", b"{}", b'{"document_id":"a b","text":"x"}', b'{"document_id":"a","text":" "}',
    b'{"document_id":"a","text":"\\ud800"}', b'{"document_id":"a","text":"a\\u0000"}',
    b'{"document_id":"a","text":"\xff"}', b"[" * 100_000])
def test_bad_input_is_422(client, raw):
    response = client.post("/process", content=raw, headers={"Content-Type": "application/json"})
    assert code(response) == (422, "INVALID_REQUEST")


def test_validation_error_names_the_field_but_does_not_repeat_the_input(client):
    response = client.post("/process", json={"document_id": "my secret id", "text": "x"})
    assert "document_id" in response.json()["error"]["message"]
    assert "my secret id" not in response.text


def test_size_is_counted_in_bytes(client):
    text = "é" * 524_288  # exactly 1 MiB in UTF-8
    assert client.post("/process", json={"document_id": "a", "text": text}).status_code == 202
    too_large = client.post("/process", json={"document_id": "b", "text": text + "é"})
    assert code(too_large) == (413, "TEXT_TOO_LARGE")


def test_status_shows_progress(client, store):
    submit_extracted(store, count=3)
    classify_once(store, MockClassifier())
    status = client.get("/documents/doc-1/status").json()
    assert (status["status"], status["processed_count"], status["total_tokens"]) == (
        "CLASSIFYING", 1, 3)
    assert status["extraction_seconds"] >= 0 and status["classification_seconds"] is None


@pytest.mark.parametrize("query", [
    "classification=CAT", "status=x", "page=0", "limit=201", "limit=0", "entity_type=%00",
    "document_id=%00", "clasification=PERSON"])
def test_bad_filter_is_422(client, query):
    assert code(client.get(f"/tokens?{query}")) == (422, "INVALID_REQUEST")


@pytest.mark.parametrize("cursor", ["abc", "e30=", "é", "%00", "W10="])
def test_broken_cursor_is_422(client, cursor):
    assert code(client.get(f"/tokens?cursor={cursor}")) == (422, "INVALID_CURSOR")


def pages(client, url, **params):
    result, cursor = [], None
    while True:
        extra = {"cursor": cursor} if cursor else {}
        body = client.get(url, params=params | extra).json()
        result.append([(t["document_id"], t["seq"]) for t in body["items"]])
        cursor = body["next_cursor"]
        if cursor is None:
            return result


def test_paging_returns_each_token_once(client, store):
    submit_extracted(store, "doc-a", 5)
    submit_extracted(store, "doc-b", 2)
    everything = [("doc-a", i) for i in range(5)] + [("doc-b", i) for i in range(2)]
    result = pages(client, "/tokens", limit=2)
    assert [len(page) for page in result] == [2, 2, 2, 1]
    assert sum(result, []) == everything
    assert pages(client, "/tokens", limit=7) == [everything], "a full last page has no cursor"


def test_filters(client, store):
    submit_extracted(store, "doc-a", 12)
    submit_extracted(store, "doc-b", 1)
    classify_once(store, MockClassifier())
    assert pages(client, "/documents/doc-a/tokens", page=2) == [[("doc-a", 10), ("doc-a", 11)]]
    assert pages(client, "/tokens", document_id="doc-b") == [[("doc-b", 0)]]
    assert pages(client, "/tokens", classification="PERSON") == [[("doc-a", 0)]]
    assert pages(client, "/tokens", status="PENDING", entity_type="PERSON", page=2,
                 document_id="doc-a", limit=1) == [[("doc-a", 10)], [("doc-a", 11)]]
    assert pages(client, "/tokens", classification="DATE") == [[]]


def test_cursor_is_bound_to_filters_and_run(client, store):
    run = submit_extracted(store, count=3)
    url = "/documents/doc-1/tokens"
    cursor = client.get(url, params={"limit": 1}).json()["next_cursor"]
    assert code(client.get(url, params={"cursor": cursor, "page": 1})) == (422, "INVALID_CURSOR")
    store.rerun("doc-1", run.run_id, "full")
    assert code(client.get(url, params={"cursor": cursor})) == (409, "STALE_RUN")


def test_cursor_over_all_documents_also_notices_a_rerun(client, store):
    run = submit_extracted(store, "doc-a", 4)
    cursor = client.get("/tokens", params={"limit": 2}).json()["next_cursor"]
    submit_extracted(store, "doc-b", 1)  # another document does not matter
    assert client.get("/tokens", params={"cursor": cursor}).status_code == 200
    store.rerun("doc-a", run.run_id, "full")
    assert code(client.get("/tokens", params={"cursor": cursor})) == (409, "STALE_RUN")


def test_rerun_codes(client, store):
    run = submit_extracted(store, count=0)  # no tokens: already completed
    url, body = "/documents/doc-1/rerun", {"expected_run_id": str(run.run_id)}
    assert client.post(url, json=body | {"mode": "partial"}).status_code == 200
    assert code(client.post(url, json=body | {"mode": "partial", "text": "x"})) == (
        422, "INVALID_REQUEST")
    full = client.post(url, json=body | {"mode": "full"})
    assert full.status_code == 202 and full.json()["run_id"] != str(run.run_id)
    repeated = client.post(url, json=body | {"mode": "full"})
    assert code(repeated) == (409, "STALE_RUN")
    assert repeated.json()["error"]["current_run_id"] == full.json()["run_id"]
    too_large = {"mode": "full", "expected_run_id": full.json()["run_id"], "text": "a" * 1_048_577}
    assert code(client.post(url, json=too_large)) == (413, "TEXT_TOO_LARGE")


def test_unknown_document_and_no_match(client):
    assert code(client.get("/documents/none/status")) == (404, "DOCUMENT_NOT_FOUND")
    assert code(client.get("/documents/none/tokens")) == (404, "DOCUMENT_NOT_FOUND")
    rerun = {"mode": "full", "expected_run_id": str(uuid4())}
    assert code(client.post("/documents/none/rerun", json=rerun)) == (404, "DOCUMENT_NOT_FOUND")
    assert client.get("/tokens?document_id=none").json() == {"items": [], "next_cursor": None}
    assert code(client.get("/no-such-route")) == (404, "NOT_FOUND")


def test_health(client):
    assert client.get("/health/live").status_code == 200
    assert client.get("/health/ready").status_code == 200


def test_database_down_is_503():
    pool = db.open_pool("postgresql://127.0.0.1:1/none", max_size=1, timeout=0.5)
    try:
        client = TestClient(create_app(Store(pool)), raise_server_exceptions=False)
        assert client.get("/health/live").status_code == 200
        assert code(client.get("/health/ready")) == (503, "DATABASE_UNAVAILABLE")
        body = {"document_id": "doc-1", "text": "x"}
        assert code(client.post("/process", json=body)) == (503, "DATABASE_UNAVAILABLE")
    finally:
        pool.close()


def test_unexpected_error_is_500_without_details(client, store, monkeypatch, caplog):
    def broken(document_id):
        raise RuntimeError("secret document text")

    monkeypatch.setattr(store, "get_status", broken)
    response = client.get("/documents/doc-1/status")
    assert code(response) == (500, "INTERNAL_ERROR")
    assert "secret" not in response.text + caplog.text

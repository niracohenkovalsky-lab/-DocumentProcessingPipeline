"""The launcher and process helpers, with real processes and the packaged PostgreSQL."""

import os
import socket

import httpx
import pytest

from pipeline.config import load_settings
from pipeline.processes import free_port, mock_env, start_process, stop_processes, wait_until


@pytest.fixture
def run(tmp_path):
    """Start a module, write its output to a file, and always stop it at the end."""
    started = []

    def start(module, env):
        log_path = tmp_path / f"{len(started)}.log"
        process = start_process(module, env, log_path)
        started.append(process)
        return process, lambda: log_path.read_text(encoding="utf-8", errors="replace")

    yield start
    stop_processes(started, timeout=15)


def test_mock_env_ignores_a_live_key(monkeypatch):
    for name, value in {"LLM_PROVIDER": "gemini", "LLM_MODEL": "m", "LLM_API_KEY": "real",
                        "MAX_ATTEMPTS": "9"}.items():
        monkeypatch.setenv(name, value)
    env = mock_env("postgresql://x", LEASE_SECONDS=2)
    settings = load_settings(env)
    assert (settings.llm_provider, settings.llm_model, settings.llm_api_key) == ("mock", "", "")
    assert (settings.max_attempts, settings.lease_seconds) == (3, 2)
    # An empty value still counts as set, so a .env file cannot fill it in.
    assert env["LLM_API_KEY"] == ""


def test_wait_until_reports_what_is_missing():
    with pytest.raises(TimeoutError, match="the answer"):
        wait_until(lambda: None, timeout=0.1, what="the answer")


@pytest.mark.skipif("TEST_DATABASE_URL" in os.environ, reason="needs the packaged PostgreSQL")
def test_main_serves_the_assignment_requests_and_keeps_data(run, tmp_path):
    port = free_port()
    env = mock_env("", PGDATA_DIR=tmp_path / "pg", API_PORT=port, MOCK_DELAY_MS=0,
                   HTTP_PROXY="http://127.0.0.1:9", NO_PROXY="")  # main.py must ignore a proxy
    http = httpx.Client(base_url=f"http://localhost:{port}", trust_env=False)

    def finished():
        status = http.get("/documents/doc-123/status").json()
        return status if status["status"] == "COMPLETED" else None

    process, output = run("main", env)
    wait_until(lambda: "Ready" in output() or process.poll() is not None, 60, "main.py")
    assert process.poll() is None, output()
    body = {"document_id": "doc-123", "text": "John Smith works at Acme Corp..."}
    assert http.post("/process", json=body).status_code == 202
    before = wait_until(finished, 30, "the document")
    people = http.get("/documents/doc-123/tokens?classification=PERSON").json()["items"]
    assert [t["text"] for t in people] == ["John Smith"]
    assert stop_processes([process], timeout=30) == [0], output()

    process, output = run("main", env)
    wait_until(lambda: "Ready" in output() or process.poll() is not None, 60, "main.py again")
    assert process.poll() is None, output()
    assert finished() == before, "a restart keeps the saved data"


def test_port_in_use_is_an_error(run, database_url):
    with socket.socket() as other_program:
        other_program.bind(("127.0.0.1", 0))
        other_program.listen()
        port = other_program.getsockname()[1]
        process, output = run("main", mock_env(database_url, API_PORT=port))
        assert process.wait(timeout=30) == 1
    assert f"port {port}" in output() and "Ready" not in output()


@pytest.mark.parametrize("module", ["pipeline.extraction.worker", "pipeline.classification.worker"])
def test_worker_stops_cleanly_when_asked(run, database_url, module):
    process, output = run(module, mock_env(database_url))
    wait_until(lambda: "worker_started" in output(), 20, "the worker")
    assert stop_processes([process], timeout=10) == [0], output()
    assert "worker_ended" in output()

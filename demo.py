"""The six scenarios of the assignment, over HTTP, with real processes and the mock model.

It uses its own database in .local/demo and never touches the data of main.py.
The same scenarios run as tests in tests/integration/test_scenarios.py.
"""

import json
import sys
from collections import Counter
from pathlib import Path

import httpx
from psycopg import conninfo

from pipeline.processes import (ROOT, free_port, mock_env, start_process, stop_processes,
                                wait_until)
from pipeline.storage import db

FOLDER = ROOT / ".local" / "demo"


class System:
    """The API and the workers as real processes, seen only through HTTP."""

    def __init__(self, database_url: str, folder: Path):
        self._database_url = database_url
        self._folder = folder
        for journal in folder.glob("*.jsonl"):  # left over from the last demo
            journal.unlink()
        self._port = free_port()
        self._http = httpx.Client(base_url=f"http://127.0.0.1:{self._port}", timeout=10,
                                  trust_env=False)  # local, so never through a proxy
        self._processes = []

    def start(self, classifiers: int = 2, **settings) -> None:
        env = mock_env(self._database_url, API_PORT=self._port, LEASE_SECONDS=4, MOCK_DELAY_MS=30,
                       **settings)
        modules = (["pipeline.api", "pipeline.extraction.worker"]
                   + ["pipeline.classification.worker"] * classifiers)
        for number, module in enumerate(modules):
            log_path = self._folder / f"{number}-{module}.log"
            # The mock writes one line per call. One file per process: on Windows, two processes
            # that append to the same file overwrite each other's lines.
            journal = {"MOCK_JOURNAL_PATH": str(log_path.with_suffix(".jsonl"))}
            self._processes.append(start_process(module, env | journal, log_path))
        wait_until(self._is_ready, 30, "the API")

    def _is_ready(self) -> bool:
        try:
            return self._http.get("/health/ready").status_code == 200
        except httpx.TransportError:
            return False

    def kill(self) -> None:
        """Like a power cut: nobody gets a chance to finish or clean up."""
        for process in self._processes:
            process.kill()
        for process in self._processes:
            process.wait()
        self._processes = []

    def stop(self) -> None:
        stop_processes(self._processes, timeout=10)
        self._processes = []

    def submit(self, document_id: str, sample: str) -> None:
        text = (ROOT / "documents" / f"{sample}.txt").read_text(encoding="utf-8")
        response = self._http.post("/process", json={"document_id": document_id, "text": text})
        check(response.status_code == 202, f"{document_id}: accepted with 202")

    def rerun(self, document_id: str, **body) -> httpx.Response:
        return self._http.post(f"/documents/{document_id}/rerun", json=body)

    def status(self, document_id: str) -> dict:
        return self._http.get(f"/documents/{document_id}/status").raise_for_status().json()

    def wait_until_done(self, document_id: str) -> dict:
        def finished():
            status = self.status(document_id)
            return status if status["status"] in ("COMPLETED", "FAILED") else None

        status = wait_until(finished, 60, f"{document_id} to finish")
        check(status["status"] == "COMPLETED", f"{document_id}: COMPLETED, "
              f"{status['processed_count']} of {status['total_tokens']} tokens")
        return status

    def tokens(self, document_id: str, **filters) -> list[dict]:
        """All pages of the token list."""
        items, cursor = [], {}
        while True:
            page = self._http.get(f"/documents/{document_id}/tokens",
                                  params=filters | cursor).raise_for_status().json()
            items += page["items"]
            if page["next_cursor"] is None:
                return items
            cursor = {"cursor": page["next_cursor"]}

    def model_calls(self) -> Counter:
        """How often the model was asked about each token ID."""
        return Counter(json.loads(line)["token_id"]
                       for journal in self._folder.glob("*.jsonl")
                       for line in journal.read_text(encoding="utf-8").splitlines())


def check(passed: bool, what: str) -> None:
    if not passed:
        raise AssertionError(f"not true: {what}")
    print(f"    ok  {what}", flush=True)


def happy_path(system: System) -> None:
    system.submit("happy", "small")
    status = system.wait_until_done("happy")
    tokens = system.tokens("happy")
    for token in tokens:
        print(f"        {token['text']:<26} {token['classification']:<9} {token['confidence']}")
    check(len(tokens) == status["total_tokens"], "every token can be read from the API")
    print(f"        extraction {status['extraction_seconds']:.2f} s, "
          f"classification {status['classification_seconds']:.2f} s")


def progress(system: System) -> None:
    system.submit("progress", "large")
    seen = []

    def finished():
        status = system.status("progress")
        done, total = status["processed_count"], status["total_tokens"]
        if total and done >= (seen[-1] + 25 if seen else 1):
            seen.append(done)
            print(f"        {done} of {total}", flush=True)
        return status["status"] == "COMPLETED"

    wait_until(finished, 60, "the large document")
    check(len(seen) > 2, "the count was visible while the work was running")


def partial_rerun(system: System) -> None:
    system.stop()
    calls_before = system.model_calls().total()
    # One classifier. The model answers call 31, but the process hangs before it saves the answer.
    system.start(classifiers=1, MOCK_BLOCK_AT_CALL=31)
    system.submit("crash", "exactly_100")
    wait_until(lambda: system.model_calls().total() == calls_before + 31
               and system.status("crash")["processed_count"] == 30, 60, "30 saved tokens")
    before = system.status("crash")
    saved = system.tokens("crash", status="CLASSIFIED")
    system.kill()
    print("        killed every process at 30 of 100, with answer 31 not saved", flush=True)

    system.start()
    after = system.wait_until_done("crash")
    tokens = {token["token_id"]: token for token in system.tokens("crash")}
    calls = system.model_calls()
    check(after["processed_count"] == 100, "all 100 tokens are classified")
    check(after["extraction_ended_at"] == before["extraction_ended_at"],
          "the extraction did not run again")
    check(len(saved) == 30 and all(tokens[t["token_id"]] == t for t in saved),
          "the 30 saved tokens did not change")
    check(all(calls[t["token_id"]] == 1 for t in saved),
          "the model was not asked again about those 30")
    check(sum(calls[token_id] for token_id in tokens) == 101,
          "only the one lost answer was asked twice")


def full_rerun(system: System) -> None:
    system.submit("rerun", "medium")
    old_run = system.wait_until_done("rerun")["run_id"]
    old_ids = {token["token_id"] for token in system.tokens("rerun")}
    body = {"mode": "full", "expected_run_id": old_run, "text": "Maya Chen joined Orion Ltd."}
    check(system.rerun("rerun", **body).status_code == 202, "full rerun accepted with 202")
    system.wait_until_done("rerun")
    tokens = system.tokens("rerun")
    check([token["text"] for token in tokens] == ["Maya Chen", "Orion Ltd"],
          "only the tokens of the new text are left")
    check(old_ids.isdisjoint(token["token_id"] for token in tokens)
          and all(token["run_id"] != old_run for token in tokens), "nothing of the old run is left")
    check(system.rerun("rerun", **body).status_code == 409, "the same request again gives 409")


def concurrent_documents(system: System) -> None:
    samples = ("large", "exactly_100", "medium")
    for sample in samples:
        system.submit(f"together-{sample}", sample)
    statuses = [system.wait_until_done(f"together-{sample}") for sample in samples]
    # The times are UTC in one fixed format, so comparing the text compares the times.
    check(max(s["classification_started_at"] for s in statuses)
          < min(s["classification_ended_at"] for s in statuses),
          "all three were in classification at the same time")
    check([s["total_tokens"] for s in statuses] == [143, 100, 37],
          "each document has its own number of tokens")


def query_tokens(system: System) -> None:
    system.submit("query", "large")
    system.wait_until_done("query")
    everything = system.tokens("query", limit=200)
    companies = system.tokens("query", classification="COMPANY", page=1)
    check(bool(companies) and companies == [t for t in everything if t["page"] == 1
                                            and t["classification"] == "COMPANY"],
          f"filter by COMPANY and page 1 gives the right {len(companies)} tokens")
    check(system.tokens("query", limit=50) == everything,
          "reading in pages of 50 gives every token once")


SCENARIOS = {
    "Happy path": happy_path,
    "Progress visibility": progress,
    "Partial rerun after a crash": partial_rerun,
    "Full rerun": full_rerun,
    "Three documents at the same time": concurrent_documents,
    "Query tokens": query_tokens,
}


def main() -> int:
    FOLDER.mkdir(parents=True, exist_ok=True)
    print("Starting an own PostgreSQL, the API, one extractor and two classifiers ...", flush=True)
    server_url = db.start_local_server(str(FOLDER / "pgdata")).get_uri()
    with db.connect(server_url, autocommit=True) as conn:
        conn.execute("DROP DATABASE IF EXISTS demo WITH (FORCE)")  # only on the demo's own server
        conn.execute("CREATE DATABASE demo")
    database_url = conninfo.make_conninfo(server_url, dbname="demo")
    db.migrate(database_url)

    system = System(database_url, FOLDER)
    try:
        system.start()
        for number, (title, scenario) in enumerate(SCENARIOS.items(), start=1):
            print(f"\n[{number}/{len(SCENARIOS)}] {title}", flush=True)
            scenario(system)
    except (AssertionError, TimeoutError, httpx.HTTPError) as error:
        print(f"\nFAILED: {error}\nThe logs are in {FOLDER}", flush=True)
        return 1
    finally:
        system.stop()
    print("\nAll scenarios passed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())

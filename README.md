# Document processing pipeline

Send a text document and get an ID back at once. The system finds the entities in it (people, companies, addresses, dates, places), classifies each one, and lets you query the results over HTTP.

**The main promise is recovery.** If the system stops after 30 of 100 tokens, it continues with the other 70. Finished work is not done again.

[Architecture](#architecture) · [Where is the code](#where-is-the-code) · [Run it](#run-it) · [See the demo](#see-the-demo) · [Run the tests](#run-the-tests) · [API](#api) · [Data model](#data-model) · [Recovery](#recovery) · [Design decisions](#design-decisions)

| Part | State |
|---|---|
| Extraction, classification with a mock model, API, reruns, launcher | Built and tested |
| `demo.py`: the six scenarios with real processes and a real crash | Built and tested |
| Live models (Gemini, OpenAI, Anthropic) and evals | Planned. Only `LLM_PROVIDER=mock` works today |
| Production: gateway, tenants, S3, monitoring | Design only, see [production design](docs/PRODUCTION_DESIGN.md) |

## Architecture

Three kinds of processes and one PostgreSQL database. The processes never call each other. A token row holds both the result and the "still to do" state, so the two cannot disagree.

```mermaid
flowchart LR
    Client -->|submit, rerun, query| API[API]
    API <-->|text, status, results| PG[(PostgreSQL)]
    PG -->|1. claim a document| E[Extractor]
    E -->|2. save all tokens in one commit| PG
    PG -->|3. claim one token| C[Classifier x N]
    C <-->|text and sentence| M[Mock model]
    C -->|4. save the answer| PG
```

| Component | Does | Never does |
|---|---|---|
| API | Checks input, saves commands, reads results | Extraction or model calls |
| Extractor | Finds entities and saves all tokens of a document at once | Model calls |
| Classifier | Takes one token, asks the model, saves one answer | Changes the text or position of a token |
| PostgreSQL | Holds the text, the queue, the progress and the results | |

**Why each stage scales alone:** to get more classification, start more classifier processes. Nothing else changes, because the database gives each worker a different token.

### Example

`John Smith works at Acme Corp, located at 123 Main St.`

| Step | Result |
|---|---|
| Extraction | `John Smith` PERSON [0, 10) · `Acme Corp` ORG [20, 29) · `123 Main St` ADDRESS [42, 53) |
| Classification | PERSON · COMPANY · ADDRESS, each with a confidence and a short reason |

One token is **one occurrence**. The same name twice gives two tokens with different positions.

### One document, step by step

```mermaid
sequenceDiagram
    participant C as Client
    participant A as API
    participant P as PostgreSQL
    participant E as Extractor
    participant L as Classifiers
    C->>A: POST /process
    A->>P: Save the document as QUEUED
    A-->>C: 202 and a status URL
    E->>P: Claim the document
    E->>E: Extract, no transaction open
    E->>P: Save all tokens, status CLASSIFYING
    loop until no token is left
        L->>P: Claim one token
        L->>L: Ask the model, no transaction open
        L->>P: Save, if the claim is still mine
    end
    Note over P,L: The last save also sets COMPLETED
    C->>A: GET status, GET tokens
```

## Where is the code

Every class has its own file. Each folder has one job.

```text
main.py                      starts PostgreSQL, the API and the workers
demo.py                      shows the six scenarios of the assignment
pipeline/
  config.py                  settings from environment variables and .env
  processes.py               start and stop child processes
  domain/                    shared types: Occurrence, TokenInput, Prediction
  extraction/                STAGE 1
    extractor.py               the interface
    rule_based_extractor.py    the implementation: patterns and word lists
    worker.py                  the process: claim, extract, save
  classification/            STAGE 2
    classifier.py              the interface
    mock_classifier.py         the implementation: same input, same answer
    parsing.py                 checks a model's answer before it is saved
    retry.py                   how long to wait after an error
    factory.py                 picks the classifier from the settings
    worker.py                  the process: claim, classify, save
  storage/                   the only folder with SQL
    store.py                   claims, saves, reruns, queries
    db.py                      connections and migrations
    migrations/                the schema
  workers/                   what both workers share: loop, pause, stop, backoff
  api/                       HTTP routes
    schemas/                   one file per request or response
documents/                   small (8 entities), medium (37), large (143), exactly_100
tests/
  unit/                      no database
  integration/               real PostgreSQL and real processes
```

## Run it

You need Python 3.14. PostgreSQL 16 is installed by pip, so there is no Docker and no account to create. Tested on Windows 11 only.

**1. Install.** Poetry reads the exact versions from `poetry.lock`.

```powershell
# Windows PowerShell
py -3.14 -m venv .venv
.venv\Scripts\Activate.ps1
python -m pip install poetry==2.5.4
poetry install
```

```bash
# macOS or Linux
python3.14 -m venv .venv
source .venv/bin/activate
python -m pip install poetry==2.5.4
poetry install
```

`pyproject.toml` lists the packages, `poetry.lock` fixes the exact versions, and `poetry.toml` keeps the environment in `.venv`. Do not run `poetry sync` here: it removes everything that is not in the lock file, including Poetry itself.

**2. Start everything.**

```bash
python main.py
```

Wait for `Ready: http://127.0.0.1:8080`. The interactive API page is at `http://127.0.0.1:8080/docs`. Ctrl+C stops everything, and the data stays in `.local/pgdata`.

**3. Send a document**, from a second terminal.

```bash
# macOS, Linux or Git Bash
curl -X POST http://localhost:8080/process \
  -H "Content-Type: application/json" \
  -d '{"document_id": "doc-123", "text": "John Smith works at Acme Corp..."}'
curl http://localhost:8080/documents/doc-123/status
curl "http://localhost:8080/documents/doc-123/tokens?classification=PERSON"
```

```powershell
# Windows PowerShell: send the large sample document
$text = [IO.File]::ReadAllText("$PWD\documents\large.txt")
$body = @{ document_id = "large"; text = $text } | ConvertTo-Json
Invoke-RestMethod -Method Post http://localhost:8080/process -ContentType "application/json" -Body ([Text.Encoding]::UTF8.GetBytes($body))
Invoke-RestMethod http://localhost:8080/documents/large/status
(Invoke-RestMethod "http://localhost:8080/documents/large/tokens?classification=PERSON").items | Format-Table text, page, classification
```

**4. See the recovery by hand.** `main.py` prints the process ID of each worker. While the large document runs, stop one classifier with `taskkill /F /PID <pid>` (Windows) or `kill -9 <pid>`. The other one finishes the document. The lost token is taken again when its 60 second lease ends.

### See the demo

```bash
python demo.py
```

It needs no other program running. It starts its own PostgreSQL, API and workers on a free port, keeps its data in `.local/demo`, and ends with exit code 0 only if every check is true.

| Scenario | What you see |
|---|---|
| 1. Happy path | A small document, its tokens with their labels, and both durations |
| 2. Progress | The count grows while the large document is running |
| 3. Partial rerun | Every process is killed at 30 of 100. After the restart the 30 do not change, and the model is not asked about them again |
| 4. Full rerun | A new text replaces the old one, and no old token is left |
| 5. Three documents | All three are in classification at the same time |
| 6. Query tokens | Filters by classification and page, and reading page by page |

In scenario 3 the model has already answered token 31, but the process dies before the save. So exactly one answer is asked for twice. This is the first failure in the [failure analysis](#failure-analysis).

### Run the parts separately

Each part is a normal program. They only need the same `DATABASE_URL`. `main.py` prints it, so you can add a worker to a running system:

```powershell
$env:DATABASE_URL = "postgresql://postgres:@127.0.0.1:<port>/postgres"
python -m pipeline.classification.worker    # or pipeline.extraction.worker, or pipeline.api
```

### Settings

Copy `.env.example` to `.env` to change a value. Git ignores `.env`.

| Setting | Default | Meaning |
|---|---|---|
| `DATABASE_URL` | empty | Your own PostgreSQL 16. Empty means the one installed by pip |
| `PGDATA_DIR` | `.local/pgdata` | Where the pip-installed PostgreSQL keeps its data |
| `API_HOST`, `API_PORT` | `127.0.0.1`, `8080` | Address of the API |
| `EXTRACTOR_WORKERS`, `CLASSIFIER_WORKERS` | 1, 2 | Number of processes |
| `LEASE_SECONDS` | 60 | How long a worker owns its work before others may take it |
| `MAX_ATTEMPTS` | 3 | Tries per document extraction and per token |
| `DB_POOL_MAX` | 3 | Database connections per process |
| `POLL_MIN_MS`, `POLL_MAX_MS` | 100, 1000 | Wait between checks when there is no work |
| `MOCK_DELAY_MS` | 100 | Makes the mock slow, so progress is visible |

## Run the tests

```bash
python -m pytest -q                              # everything, about 1.5 minutes
python -m pytest -q tests/unit                   # no database, a few seconds
python -m pytest -q tests/integration/test_store.py   # one file
```

The integration tests start a real PostgreSQL and create their own databases. They never touch `.local/pgdata`, need no network and never use a live model. To use your own server, set `TEST_DATABASE_URL` to a user that may create databases.

| Tests | What they prove |
|---|---|
| `unit/test_extraction.py` | Every position points at the exact text. 1 MiB of difficult text stays fast |
| `unit/test_classification.py`, `test_retry.py` | A bad model answer is an error, never `UNKNOWN`. Waiting times are correct |
| `integration/test_store.py` | Claims, late workers, the last two workers together, both rerun modes |
| `integration/test_workers.py` | Errors go to retry. A late answer from an old run is dropped |
| `integration/test_api.py` | Status codes, filters, paging, database down |
| `integration/test_main.py` | The assignment's requests work, and data survives a restart |
| `integration/test_scenarios.py` | The six scenarios of `demo.py`: crash and restart, both reruns, three documents together |

## API

### Submit and observe

```bash
curl -i -X POST http://127.0.0.1:8080/process \
  -H 'Content-Type: application/json' \
  -d '{"document_id":"doc-123","text":"John Smith works at Acme Corp."}'

curl http://127.0.0.1:8080/documents/doc-123/status
curl 'http://127.0.0.1:8080/documents/doc-123/tokens?classification=PERSON'
curl 'http://127.0.0.1:8080/tokens?document_id=doc-123&page=1&limit=20'
```

The answer to a new document is HTTP 202, with a `Location` header pointing to the status route.

```json
{
  "document_id": "doc-123",
  "run_id": "400de40b-3db6-4ac9-bcca-932fb8a59ee8",
  "status": "QUEUED",
  "status_url": "/documents/doc-123/status"
}
```

Status while the document is running:

```json
{
  "document_id": "doc-123",
  "run_id": "400de40b-3db6-4ac9-bcca-932fb8a59ee8",
  "status": "CLASSIFYING",
  "processed_count": 1,
  "total_tokens": 2,
  "pending_count": 0,
  "processing_count": 1,
  "failed_count": 0,
  "failure_stage": null,
  "extraction_started_at": "2026-01-01T10:00:00Z",
  "extraction_ended_at": "2026-01-01T10:00:05Z",
  "classification_started_at": "2026-01-01T10:00:06Z",
  "classification_ended_at": null,
  "extraction_seconds": 5,
  "classification_seconds": null
}
```

Ask again every one or two seconds until the status is `COMPLETED` or `FAILED`. The work goes on if the client disconnects.

| Route | What it does |
|---|---|
| `POST /process` | New document: 202. Same ID and same text: 200 with the existing run. Same ID and other text: 409 |
| `GET /documents/{id}/status` | State, counts, timestamps and durations |
| `GET /documents/{id}/tokens` | Tokens of one document |
| `GET /tokens` | Tokens of all documents, with an optional `document_id` |
| `POST /documents/{id}/rerun` | Partial or full rerun |
| `GET /health/live`, `GET /health/ready` | Is the process alive, and can it use the database |

Both token routes accept `classification`, `entity_type`, `status`, `page`, `cursor` and `limit` (default 50, maximum 200). The order is always document ID, then position. To get the next page, send `next_cursor` back with the same filters. If a full rerun replaced the document where your last page ended, the answer is 409, so you never get half of an old run and half of a new one. Start again from the first page.

```json
{
  "items": [
    {
      "document_id": "doc-123",
      "run_id": "400de40b-3db6-4ac9-bcca-932fb8a59ee8",
      "token_id": "8f1c4d6e-e515-43e2-bda3-9b0ca9f020bc",
      "seq": 0, "text": "John Smith", "entity_type": "PERSON",
      "page": 1, "sentence": 1, "char_start": 0, "char_end": 10,
      "status": "CLASSIFIED", "classification": "PERSON",
      "confidence": 0.99, "reasoning": "Personal name in the subject position.",
      "model": "mock-v1"
    }
  ],
  "next_cursor": null
}
```

### Explicit reruns

Take `run_id` from the status and send it as `expected_run_id`. So two people cannot replace the same run by accident. A crash needs no request at all: the workers continue on their own.

```bash
curl -X POST http://127.0.0.1:8080/documents/doc-123/rerun \
  -H 'Content-Type: application/json' \
  -d '{"mode":"partial","expected_run_id":"400de40b-3db6-4ac9-bcca-932fb8a59ee8"}'

curl -X POST http://127.0.0.1:8080/documents/doc-123/rerun \
  -H 'Content-Type: application/json' \
  -d '{"mode":"full","expected_run_id":"400de40b-3db6-4ac9-bcca-932fb8a59ee8","text":"Maya Chen joined Orion Ltd."}'
```

**Partial** retries only the tokens that ended as `FAILED`. **Full** deletes the old tokens and starts again, with the old text or a new one.

Every error has the same shape: `{"error":{"code":"STALE_RUN","message":"Refresh status before retrying."}}`.

| Code | When |
|---|---|
| 404 | Unknown document |
| 409 | `SOURCE_CHANGED` or `STALE_RUN`. The answer includes `current_run_id` |
| 413 | The text is larger than 1 MiB |
| 422 | Bad input, filter or cursor. The message names the field and never repeats the input |
| 503 | The database is not available |

## Data model

The full schema, with checks and indexes, is in [001_initial.sql](pipeline/storage/migrations/001_initial.sql). Each document has one current run.

```mermaid
erDiagram
    DOCUMENTS ||--o{ TOKENS : contains
    DOCUMENTS {
        text document_id PK
        uuid run_id UK
        text source_text
        text status
        int total_tokens
        uuid claim_id
        timestamptz lease_until
        timestamptz extraction_started_at
        timestamptz extraction_ended_at
        timestamptz classification_started_at
        timestamptz classification_ended_at
    }
    TOKENS {
        uuid token_id PK
        text document_id FK
        uuid run_id FK
        int seq
        text token_text
        text entity_type
        int page
        int sentence
        int char_start
        int char_end
        text context
        text status
        text classification
        float confidence
        text reasoning
        uuid claim_id
        timestamptz lease_until
        int attempts
    }
```

| Key | Lifetime | Protection |
|---|---|---|
| `document_id` | Business identity across reruns | Concurrent submissions cannot create two documents with the same ID |
| `run_id` | One complete pass over a source | Late work from a replaced run is rejected |
| `token_id` and unique `(run_id, seq)` | One occurrence in one pass | Repeated mentions remain distinct and a position cannot be published twice |
| `claim_id` | One local worker attempt | A timed-out worker cannot save after another worker takes ownership |

The composite foreign key `(document_id, run_id)` points at the current manifest. Ready-work and expiration indexes cover eligible rows only. Index `(run_id, status)` supports progress checks. Indexes on classification with document and sequence, and on document with page and sequence, support the required searches. Revisit them with real query plans before adding write overhead.

**Known limit:** the POC is made for small and medium documents. Finding the next token gets slower when one document has many thousands of tokens. The fix is described in [Large documents](docs/SCALE_OUT_DESIGN.md#5-large-documents).

### Component contracts

| Boundary | Inputs | Output and invariant |
|---|---|---|
| API → store | Document ID and validated source, or a conditional rerun command | A committed run reference that the client can immediately query |
| Extractor | Original Unicode text | Ordered spans with raw text, NLP type, page, sentence, offsets and context |
| Classifier | Token ID, mention, bounded sentence and hint | Same token ID, one category, finite confidence in [0,1] and optional brief evidence |
| Worker → store | Run ID, item ID, claim ID and validated outcome | Applied or stale. A stale result cannot change counts or mark a later attempt failed. |

Pages and sentences count from 1, and a form feed starts a new page. Positions are Python character offsets in the original text, so `text[char_start:char_end]` is always the token. When matches overlap, the longest one wins. A bad model answer is a failure and never becomes `UNKNOWN`.

The default extractor uses patterns for business names, dates, people, addresses and places. The default classifier combines the hint with context. A real NLP library or model can replace either one behind the same interface. Every answer is checked with Pydantic before it is saved.

### States, counters and time

```mermaid
stateDiagram-v2
    [*] --> QUEUED
    QUEUED --> EXTRACTING: claim
    EXTRACTING --> QUEUED: temporary failure
    EXTRACTING --> CLASSIFYING: publish tokens
    EXTRACTING --> COMPLETED: zero tokens
    EXTRACTING --> FAILED: unrecoverable
    CLASSIFYING --> COMPLETED: every occurrence saved
    CLASSIFYING --> FAILED: terminal errors remain
    FAILED --> QUEUED: partial extraction repair
    FAILED --> CLASSIFYING: partial classification repair
```

A full rerun is possible from any state. A token goes `PENDING → PROCESSING → CLASSIFIED`. After a temporary error it goes back to `PENDING` with a delay. When its attempts are used up it becomes `FAILED`. The document ends only when no token is left to try.

Progress is counted from the token rows each time you ask. There is no separate counter that could be wrong. `total_tokens` is `null` until extraction ends, and then the four counts always add up to it.

| Measure | Start | End |
|---|---|---|
| Extraction | First document claim | Successful atomic publication or terminal failure |
| Classification | First token claim | Last terminal token update and document finalization |

Duration is end minus start, in seconds. Example: extraction 10:00:00 to 10:00:05 is 5 seconds, and classification 10:00:06 to 10:00:51 is 45 seconds, with any number of workers. It is `null` until the stage ends. It includes retries and time when the system was down. A document without entities is completed at once, with 0 seconds of classification.

## Recovery

**A token is finished when its answer is saved.** PostgreSQL is the only source of truth. Each answer is saved once, but a model call can happen twice: if a worker dies after the answer and before the save, the call must be repeated.

### Local worker protocol

1. Lock one eligible document using `FOR UPDATE SKIP LOCKED`. For classification choose the least recently served eligible document, then lock one due or expired token. Always acquire the document lock first.
2. Increment the attempt count and issue a fresh claim with a database-clock deadline. Commit and release the connection. Use short locks even when processing different tokens from one document.
3. Do the expensive work outside the transaction. Keep the provider deadline below the lease with time left for persistence.
4. Reacquire the manifest lock. Check the run, the state and the current claim for both success and failure. A stale update affects zero rows. An expired lease alone does not block a save, because a takeover always changes the claim ID.
5. After any terminal token update, check for remaining work in a new statement under that lock. Verify row count against the manifest. Commit the result and final status together. The final two writers serialize briefly, so the second sees the first commit.

A stall during the last allowed attempt must still be handled. The scanner includes expired attempts at the budget and marks them failed, allowing finalization. Workers never reset all leases at startup.

### The 30-of-100 test

Suppose 30 results are committed, 3 calls are in flight and 67 tokens are queued. Restarted workers can take the 67 free tokens immediately. The 3 abandoned claims become eligible at their deadlines. The original 30 rows retain their IDs, labels and timestamps even if they finished out of order. The mock writes a journal of its calls. Scenario 3 of `demo.py` uses it to prove that the model was not asked again about saved tokens.

### Partial and full reruns

- **After a crash** the workers continue by themselves in the same run. Each token is checked on its own, so the order in which tokens finished does not matter.
- **Partial rerun** keeps the run and retries only failed work. Saved answers do not change. On running or completed documents it does nothing.
- **Full rerun** deletes the old tokens and sets a new `run_id` in one commit. Nothing old can remain, and a late worker from the old run cannot save. Until the new run has results, the token list is empty.

### Failure analysis

| Failure | What happens | What it costs |
|---|---|---|
| Classifier dies after the answer, before the save | The lease ends and another worker takes the token | One repeated model call |
| Extractor dies while it saves tokens | PostgreSQL removes the partial work. The document is extracted again | The extraction is repeated |
| Database is not available | The API answers 503. Workers wait and try again. An answer in hand is saved when the database returns | Waiting time |
| Timeout, 5xx or a bad answer | The token is tried again later, up to 3 times in total | A short random delay |
| Rate limit (429) | The token waits at least 30 seconds, and so does that worker | Slower progress |
| Wrong key or model | The token fails with a clear code and the worker ends with exit code 2 | Fix the settings, start again, run a partial rerun |
| Two full reruns at the same time | The first wins, the second gets 409 | None |

## Design decisions

The main question was where to keep the progress. A saved answer already tells us that a token is done, so the queue and the results live in the same row.

| Decision | Alternatives | Why, and what we give up |
|---|---|---|
| Python, FastAPI and Pydantic | Flask or a synchronous script | Typed contracts, OpenAPI and quick local testing. Model calls belong in separate workers. |
| PostgreSQL with explicit psycopg transactions | MongoDB, DynamoDB, SQLite | Relational constraints and atomic multi-row publication fit the manifest and tokens. MongoDB supports atomic single-item claims. Multi-document publication needs more coordination. SQLite restricts concurrent writes. |
| Local development: PostgreSQL installed by pip, and a mock model | Docker containers, cloud emulators, a fake database in memory | One `poetry install`, no Docker and no account. Development and tests use the same real database, so locks and transactions behave the same. It depends on a package that has ready files for your system. If not, set `DATABASE_URL`. |
| SQL scheduling locally | Kafka, SQS, Temporal | The row being saved is also the next job. The cost is custom leases, retries, polling and contention. |
| Separate processes in one repository | In-process background jobs or independent repositories | Independent scale and crash testing while sharing contracts. The launcher owns several process lifecycles. |
| One occurrence per request | Whole document or batches | A small retry boundary and precise progress at the cost of request overhead. Test small batches against actual costs later. |
| Poll status | SSE, WebSocket, webhook | A simple recoverable client contract. Polls add read traffic. SSE or signed callbacks can reduce polling for production clients. |
| Direct conditional result writes | Separate result topic and bulk writer | A saved result immediately affects progress. Introduce a writer service only after measuring database saturation and designing durable acknowledgement. |
| Fixed two-stage workflow | Flink or LangGraph | Flink becomes attractive for continuous joins across streams. LangGraph fits branching model-assisted investigation. Neither capability is needed for this fixed dependency. |

## Production design

The local POC is what is built. The proposal for production (requirements, scale, entities, APIs, architecture and trade-offs) is in [docs/PRODUCTION_DESIGN.md](docs/PRODUCTION_DESIGN.md). A later step with Kafka and Temporal is in [docs/SCALE_OUT_DESIGN.md](docs/SCALE_OUT_DESIGN.md). **None of it is built.**

### Engineering references

- [PostgreSQL row locking and SKIP LOCKED](https://www.postgresql.org/docs/16/sql-select.html#SQL-FOR-UPDATE-SHARE)
- [Amazon S3 presigned URL behavior](https://docs.aws.amazon.com/AmazonS3/latest/userguide/using-presigned-url.html)
- [Transactional outbox pattern](https://docs.aws.amazon.com/prescriptive-guidance/latest/cloud-design-patterns/transactional-outbox.html)
- [Kafka delivery semantics](https://kafka.apache.org/documentation/#semantics)
- [Temporal task queues](https://docs.temporal.io/task-queue) and [Python workflow development](https://docs.temporal.io/develop/python)

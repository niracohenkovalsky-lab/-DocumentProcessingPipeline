# Scale-out design: Kafka and Temporal

**A later step, not the first production version.** Start with the [production design](PRODUCTION_DESIGN.md). It says which triggers justify this one.

**Not built.** This is a design for a later stage. The working system is described in the [README](../README.md).

**Proposed deployment** — Direct presigned uploads to versioned S3, Kafka for durable document events, Temporal for workflow execution and PostgreSQL for business state. This is a production design to validate under an agreed workload. The local POC exercises the processing semantics. It does not exercise cloud permissions, event delivery, workflow replay, failover or production capacity.

```mermaid
flowchart TB
    C[Client] -->|1. Request upload| API[Authenticated API]
    API -->|2. Short-lived presigned PUT| C
    C -->|3. Direct upload| S3[(Versioned S3)]
    C -->|4. Confirm upload| API
    R[Upload reconciler] -->|Recover missing confirmations| V[Verify object version and integrity]
    API --> V
    V -->|HEAD and validate| S3
    V -->|5. Manifest and outbox transaction| DB[(Application PostgreSQL)]
    DB --> O[Outbox relay]
    O -->|6. DocumentReady| K[Kafka documents.ready.v1]
    K --> S[Workflow starter group]
    K --> AU[Independent audit group]
    S -->|7. Stable workflow ID| T[Temporal]
    T -->|8. Extract activity| E[NLP worker pool]
    E -->|Read exact version| S3
    E -->|9. Publish token set| DB
    T -->|10. After extraction succeeds| L[Classification worker pool]
    L <-->|Bounded requests| P[LLM provider]
    L -->|11. Persist per occurrence| DB
    T --> F[Finalize activity]
    F -->|12. Verify and commit terminal state| DB
    API <-->|Status and queries| DB
```

## 1. Separate upload success from processing acceptance

1. `POST /uploads` authenticates the principal, authorizes the tenant and reserves a unique upload ID, document ID, business run ID and opaque object key. Record expected size, content type, checksum and expiry. Return 201 with a short-lived presigned PUT URL and required headers. The document is `UPLOADING`.
2. The client uploads directly. A successful S3 PUT confirms storage only. Enforce an upload-specific key, signed checksum and create-only condition where supported. Use a new key for each replacement. Keep bucket versioning enabled and pin the accepted version.
3. The client sends `POST /uploads/{upload_id}/complete`. Resolve the key from server-side metadata. Verify the stored version, byte count, checksum and allowed format. Treat ETags as opaque. Scan untrusted files in isolation before releasing them. Start with text only. PDFs or OCR require a separate parser and resource limits.
4. One PostgreSQL transaction promotes the verified upload to `QUEUED` and inserts the ready-event outbox record. Return 202 after commit. Repeating confirmation of the same accepted upload returns its original run. A mismatched object or stale replacement conflicts.
5. If the client disconnects after PUT, a periodic reconciler inspects unfinished uploads and calls the same guarded verification path. An S3 event can wake this check sooner. Verify eligibility before accepting an object, expire abandoned reservations and apply a cleanup policy to orphaned objects. The design requires no direct S3-to-Kafka integration.

For a replacement, reserve the upload separately and keep the previous run visible until the replacement has been verified. At promotion, lock the manifest, check the expected current run and atomically switch to the replacement. Remove old queryable token data. Apply the agreed retention and erasure policy to previous S3 versions, audit records and backups.

## 2. Publish one ready event per processing request

Production schema additions, with tenant identity included in foreign keys, uniqueness checks and authorization:

| Record | Essential fields and constraints |
|---|---|
| Upload | `upload_id UUID`, tenant, document, reserved run, expected old run, bucket, unique key, pinned version, size, checksum, lifecycle and expiry |
| Manifest | Replace inline text with an immutable source reference. Add `generation integer`, `executor` and saved model/prompt revisions. |
| Outbox | `event_id UUID PRIMARY KEY`, run, generation, event type, schema version, JSON payload, created/published times, attempts, next retry. Unique per run, generation and event type. |
| Start receipt | Unique `event_id`, workflow ID, accepted time and disposition. Guard against late replay beyond Temporal retention. |

Sample Kafka value on `documents.ready.v1`, keyed by tenant and document for order within a partition:

```json
{
  "schema_version": 1,
  "event_id": "75d99b42-b61c-4b56-8c5d-17e81301889e",
  "event_type": "DocumentReady",
  "tenant_id": "tenant-7",
  "document_id": "doc-123",
  "run_id": "400de40b-3db6-4ac9-bcca-932fb8a59ee8",
  "generation": 1,
  "source_ref": "upload-789"
}
```

The relay publishes with durable acknowledgements and marks delivery after broker acknowledgement. A crash in between can duplicate an event. Configure producer idempotence, an appropriate replication factor and minimum in-sync replicas. Preserve event IDs across retries. Never put raw text, presigned URLs or provider keys in Kafka.

Use separate consumer groups for independent work such as workflow initiation and audit. Two consumers reading the same upload event cannot establish extraction-before-classification ordering. Only the workflow starter initiates processing. There is no Kafka topic per token in this design.

## 3. Cross from Kafka into Temporal safely

- Verify the event schema, authorized source reference, current run, generation and execution owner. Acknowledge known stale or completed work with an audit disposition. Quarantine invalid events durably before moving past them.
- Start `DocumentWorkflow` using a deterministic ID such as `doc/{tenant}/{run_id}/{generation}`. The business run UUID is distinct from Temporal's internal execution Run ID. Configure conflict and reuse policies to reject duplicate starts, including for closed workflows within retention.
- If an acknowledgement is lost, retry with the same ID and verify the matching execution. Check the durable receipt and application state before interpreting an already-started response. An existing failed execution needs recovery, not a new anonymous start.
- Write the receipt after confirming that Temporal accepted the workflow. Commit the Kafka offset only after this durable disposition. Process starts serially per partition initially. With concurrent starts, commit only the next offset after the contiguous acknowledged prefix. The consumer need not wait for inference.
- Monitor pending outbox age, start lag and manifests with no execution. Reconcile ambiguous cases using Temporal history, receipts and the current database state. After history expiry, investigate ambiguous starts before replay. Never rely on Kafka offsets to prove which individual tokens finished.

## 4. Enforce stage order with a workflow

```mermaid
sequenceDiagram
    participant K as Kafka starter
    participant W as DocumentWorkflow
    participant E as Extraction activity
    participant P as PostgreSQL
    participant L as Classification activities
    K->>W: Start with run and generation
    W->>E: Load immutable source reference
    E->>P: Commit tokens and extraction end
    E-->>W: Publication confirmed
    Note over W,L: No model task is scheduled before this acknowledgement
    loop Bounded window until no pending rows
        W->>P: List IDs through a control activity
        W->>L: Schedule limited concurrent calls
        L->>P: Check and conditionally save each outcome
        L-->>W: Return compact outcomes
    end
    W->>P: Finalize through a control activity
```

Use a workflow worker for deterministic control flow, an `extract` activity queue for NLP and a `classify` activity queue for model calls. Separate pools let compute-heavy extraction and network-bound classification scale independently. Database access, external I/O and wall-clock side effects belong in activities. Pass references and compact outcomes through workflow history.

1. **Extract and publish.** An activity checks whether a complete extraction already exists. If so, return the saved count. Otherwise read the exact S3 version. Recheck ownership under lock before atomically publishing. For oversized inputs, stage chunks under a private publication ID, validate coverage and expose them by one manifest switch. Reap abandoned staging rows.
2. **Schedule bounded work.** Wait for the extraction activity to return. A control activity loads a bounded window of unfinished occurrence IDs in stable order. Keep a per-run window and a fleet-wide provider quota. Keep token bodies out of history. Handle empty extraction immediately.
3. **Classify idempotently.** Each activity verifies the current run and generation, skips committed tokens and reserves a fresh attempt ID. Check ownership before every write. Overlapping retries may repeat a model call, but an older attempt cannot overwrite a newer claim. For long work, use heartbeat timeouts and cancellation checks. A takeover must replace abandoned ownership explicitly.
4. **Bound retries.** Temporal owns scheduling, timeouts and backoff in production. Disable SQL queue scanning for Temporal-owned runs and disable independent SDK retries. Retry transient failures with a budget, respect provider throttling and classify permanent errors explicitly. Once retries exhaust, a guarded control activity records the failure if no success committed. Continue other work and finalize from database truth.
5. **Bound history.** Inspect history growth under the actual fan-out. Continue-As-New between completed windows with compact state or split large workloads into child workflows. Keep the business identity stable. Run replay tests before deploying changes to workflow code.
6. **Finalize.** Under the current run and generation, verify totals and absence of nonterminal rows. Persist status and timings idempotently. Send optional signed webhooks through a separate retryable activity using a stable notification ID. Track notification delivery separately. A failed callback must never trigger another classification.

Automatic recovery stays in the same generation. A manual partial repair of a failed run increments the generation, retains success rows and emits a fresh ready event in the same transaction. Compare expected generation as well as expected run on production rerun requests. A full replacement creates a new business run and resets generation to one. Cancel obsolete executions best-effort. Database checks remain authoritative even when cancellation arrives late.

## 5. Large documents

The POC is made for small and medium documents. Its samples have 8 to 143 tokens, and the API accepts at most 1 MiB of text. A document with 50,000 tokens would still finish correctly, but each step has to change before it is fast enough.

| Step | POC today | Problem with a large document | Change |
|---|---|---|---|
| Receive the text | In the request body, stored in PostgreSQL | Fills API memory and the database | Direct upload to S3 (section 1) |
| Save the tokens | All in one transaction | A long transaction. A crash repeats all of it | Save private chunks, then show them with one switch (section 4, step 1) |
| **Find the next token** | Reads open tokens and sorts them by position | Every claim reads many rows while it holds the document lock, so more classifiers do not help | A partial index, and a window of IDs per read (below) |
| Close the document | Looks for one open token after each save, and counts all rows only at the end | None | Keep it |
| Show progress | Counts the token rows on each status request | Each request reads the whole index range of the run | Cache the counts for a second, or keep counters per window |

**Find the next token.** No POC index holds only the open tokens in document order. PostgreSQL therefore sorts all waiting tokens or walks past all finished ones. This index fixes it:

```sql
CREATE INDEX tokens_open ON tokens (run_id, seq)
    WHERE status IN ('PENDING', 'PROCESSING');
```

The query must repeat the condition `status IN ('PENDING', 'PROCESSING')`, or PostgreSQL cannot use the index. On a laptop with one document of 50,000 tokens, a full POC claim took 8 to 34 ms. With this index, the lookup itself took less than 0.1 ms. The control activity that lists unfinished IDs (section 4, step 2) needs the same index.

The index alone removes the slow read. The window removes the waiting: one read returns many IDs, so classifiers no longer queue for the document lock to get one token each.

**Why it is not in the POC:** every extra index makes each token insert and update slower, and with about 100 tokens per document the gain is too small to notice. Add it when documents pass a few thousand tokens, and confirm the plan with `EXPLAIN (ANALYZE, BUFFERS)`.

## Capacity and scaling

The assignment gives no throughput or latency target. The following numbers illustrate sizing assumptions for discussion. Replace them with measurements before provisioning.

| Input or derived metric | Example |
|---|---:|
| Documents per day | 100,000 |
| Mean occurrences per document | 100 |
| Mean / assumed peak arrival | 1.16 / 11.6 documents per second |
| Mean / peak classification demand | 116 / 1,160 occurrences per second |
| Mean call duration, one mention per call | 2 seconds |
| Approximate in-flight calls at mean / sustained peak | 232 / 2,320 |
| Original data at 500 KB per document | 50 GB per day |
| Token payloads at 1 KB per occurrence | 10 GB per day before indexes, replication and backups |

Required concurrency is approximately arrival rate times mean service time at steady state. These figures assume sufficient provider capacity and exclude retries. A quota of 100 calls per second against 116 incoming occurrences per second adds about 960 queued occurrences each minute. Adding workers cannot clear that deficit. Negotiate quota, batch carefully, reduce demand or apply admission control.

| Component | Scale or alert on | Guardrail |
|---|---|---|
| API | Request latency, errors, upload confirmations | Bound input sizes, tenant rate and aggregate database connections |
| Outbox and Kafka starter | Oldest unpublished event and consumer lag | Add partitions only after checking key skew and ordering requirements |
| NLP | Extraction schedule-to-start latency, CPU and memory | Bound file complexity and concurrent downloads |
| Classification | Queue delay, model latency, quota use and 429s | Share request and token budgets across replicas. Slow down under throttling. |
| PostgreSQL | Lock waits, write latency, IOPS, autovacuum and pool wait | Keep transactions short. Move stale-tolerant reads to replicas. Preserve read-after-write for status. |
| Temporal | Queue backlog, task failures and history size | Cap outstanding activities and plan compatible worker rollouts |

## Security, resilience and release gates

- Authenticate and authorize every document, upload and result request. Scope database keys, object paths, Kafka ACLs and service identities by tenant. Test cross-tenant access denial. Keep S3 private, require encryption and TLS, use short-lived credentials and rotate secrets.
- Enforce retention and deletion across source versions, derived text, traces and backups. Classify data before sending it to an external model. Verify regional processing and retention terms. Log IDs and timings only. Never log credentials, document contents, prompts containing sensitive text or signed URLs.
- Use managed or highly available PostgreSQL with point-in-time recovery, replicated Kafka and a supported Temporal deployment. Give Temporal dedicated persistence or use a managed service. Define recovery time and data loss objectives with the service owner. Rehearse restoring correlated state after a failure.
- Correlate requests using tenant, document, run, generation, event and workflow IDs. Alert on stalled runs, publish lag, repeated invalid output, duplicate starts, unusual model spend and saturated dependencies. On a stall, inspect the last durable boundary before replaying anything.
- Agree on peak traffic, acceptable queue age, completion latency percentiles, availability and cost per document. Load-test normal and burst traffic. Inject an unavailable broker, Temporal outage, database failover, duplicate upload, stale completion and provider throttling. A local mock benchmark cannot establish these targets.
- Roll out by environment or tenant. Pin `executor=sql` or `executor=temporal` for the life of each run. Stop SQL scanners from touching Temporal-owned work. Drain existing SQL runs before removing the old path. Roll back routing for new submissions and let started work finish under its original owner.

## Production decisions

| Decision | Alternatives considered | Rationale and cost |
|---|---|---|
| Presigned S3 upload in production | Proxy uploads or send files through Kafka | Removes large payloads from the API and stream. Requires secure upload authorization and recovery for abandoned uploads. |
| Kafka for verified document events | SQS, RabbitMQ, direct Temporal start | Replay and independent subscribers for processing, audit and future indexing. For a single work consumer, SQS or a reliable direct start would be simpler. Kafka brings partition, lag and retention management. |
| Temporal for production execution | Kafka-only stages, DBOS, custom SQL scheduling | Workflow history, durable timers, independent activity queues and operator visibility. Adds a runtime, deterministic workflow constraints and history limits. |

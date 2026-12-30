# Production design

**This is a proposal. It is not built.** The working POC, with its recovery and duration rules, is described in the [README](README.md).

**In short:** the client uploads a file straight to S3. S3 sends an event to a queue. An extractor finds the entities, saves them in PostgreSQL, and sends small messages to a second queue. Classifiers process them. PostgreSQL is the source of truth. The queues only say "there is work".

The assignment gives no traffic, cloud or customer details. Values marked *assumed* must be confirmed with the business. The examples use AWS (*assumed*).

## 1. Functional requirements

| The system must | In the POC |
|---|---|
| Accept a text document and return an ID at once | Yes |
| Extract entities with text, type, page, sentence and position | Yes, with rules |
| Classify each entity in its context, with confidence and a reason | Yes, with a mock model |
| Show progress (150 of 500) and the time of each stage | Yes |
| Continue after a crash, and reprocess a document from scratch, also when its text changed | Yes |
| Search tokens by document, classification, page, type and status | Yes |
| Upload files directly to S3 | **New** |
| Repeat a request safely after a network error | **New** |
| Keep each customer's data separate (*assumed*: several customers) | **New** |

**Not in the first version:** PDF and OCR, a user interface, reports over all documents, fuzzy name search.

## 2. Non-functional requirements

| Quality | Target (*assumed*) | How |
|---|---|---|
| Availability | API 99.9% per month | At least two API copies in different zones, and a standby database |
| Speed | 95% of API requests under 300 ms. 95% of 100-token documents done in 60 seconds at normal load | The API never touches files or calls a model |
| Reliability | No uploaded document is lost if one server or zone fails | File in S3, state in PostgreSQL, unfinished messages come back |
| Consistency | One final answer per token in each run | A save works only while the token is still open |
| Scalability | API, extraction and classification scale separately | Separate services with queues between them |
| Security | No access without a login, or to another customer's data | The gateway checks who you are, the API checks what you own |

**One promise we cannot make:** calling the model exactly once. If a classifier dies after the answer and before the save, the call is repeated. We promise that the *saved result* is written once.

## 3. Scale assumptions (request volumes, document sizes)

| Input (*assumed*) | Value |
|---|---:|
| Documents per day | 100,000 |
| Document size, average / maximum | 500 KB / 10 MB of text |
| Tokens per document, average / maximum | 100 / 50,000 |
| Time of one model call | 2 seconds |
| Status reads and searches per document | 20 |

| Result | Average | Peak (10x) |
|---|---:|---:|
| Documents per second | 1.2 | 12 |
| Tokens to classify per second | 116 | 1,160 |
| Classify messages per second (10 tokens each) | 12 | 116 |
| Model calls running at the same time | 232 | 2,320 |
| Token rows written per second (one insert, one update) | 232 | 2,320 |
| Read requests per second | 23 | 230 |
| New data per day | 50 GB in S3, 10 million token rows | |

**What this tells us:**

1. **The model is the main limit.** The peak is about 70,000 calls per minute. More workers cannot fix a low quota.
2. **Message traffic is small** for SQS, Kafka and Kinesis. So we choose by features, not by speed.
3. **Token rows grow fast.** We split the table by week (partitions) and drop old weeks after 90 days (*assumed*). Section 4 shows what this changes in the keys.

## 4. Core entities

```mermaid
erDiagram
    DOCUMENT ||--o{ PROCESSING_RUN : "is processed by"
    PROCESSING_RUN ||--o{ TOKEN : produces
    IDEMPOTENCY_KEY }o--|| PROCESSING_RUN : "points to"
    DOCUMENT {
        uuid tenant_id PK
        text document_id PK
        uuid latest_run_id
        uuid visible_run_id
    }
    PROCESSING_RUN {
        uuid run_id PK
        uuid tenant_id FK
        text document_id FK
        timestamptz created_at
        text source_key "file in S3"
        text source_sha256
        text status
        int total_tokens
        text model_and_prompt_version
        timestamptz extraction_started_at
        timestamptz extraction_ended_at
        timestamptz classification_started_at
        timestamptz classification_ended_at
    }
    TOKEN {
        uuid token_id PK
        timestamptz created_at PK "copied from the run"
        uuid tenant_id
        uuid run_id FK
        int seq "unique in a run"
        text token_text
        text entity_type
        int page
        int sentence
        int char_start
        int char_end
        text status "PENDING, CLASSIFIED, FAILED"
        text classification
        float confidence
        text reasoning
    }
    IDEMPOTENCY_KEY {
        uuid tenant_id PK
        text key PK
        text request_hash
        uuid run_id
    }
```

- **Processing run** is new. The POC keeps one row per document. With a run, clients see the old results until a full rerun is complete, and then all results switch in one commit.
- **Token** is also the checkpoint. The rows show exactly what is done, so progress is a count of rows by status.
- Every table has `tenant_id`, and every query filters by it.
- **Token keys and partitions.** PostgreSQL needs the partition column in every primary key and unique rule. So the primary key is `(token_id, created_at)`, and the position rule is `UNIQUE (run_id, seq, created_at)`. All tokens of a run copy `created_at` from the run. This keeps `seq` really unique in a run, and keeps the whole run in one partition. Queries for one run also filter by `created_at`, so PostgreSQL reads only that week.

## 5. APIs

| Route | What it does | Main answers |
|---|---|---|
| `POST /documents` | Register a document and get an upload URL | 201 new, 200 same again, 409 other text (use a full rerun), 422 key reused for another request |
| `PUT` to the S3 URL | Upload the file. It does not pass through our API | 200 from S3 |
| `GET /documents/{id}/status` | Progress, times and errors | 200, 404 |
| `GET /documents/{id}/tokens` | Tokens of one document, with filters | 200, 404 |
| `GET /tokens` | Tokens of all documents of this customer, with filters | 200 |
| `POST /documents/{id}/rerun` | Partial or full rerun. A full rerun can bring a new text | 202, 200 nothing to do, 404, 409 stale run, 422 key reused for another request |

```http
POST /documents
Authorization: Bearer <login token>
Idempotency-Key: 7c1f4a52-0b1e-4d7a-9a55-2f8f0f6f3f10

{"document_id": "doc-123", "size_bytes": 512000, "sha256": "n4bQgYhM..."}

201 Created
{"document_id": "doc-123", "run_id": "400d...", "status": "SUBMITTED",
 "upload_url": "https://...", "status_url": "/documents/doc-123/status"}
```

**When the text changed,** the client asks for a full rerun and sends the size and checksum of the new file. The answer has a new upload URL:

```http
POST /documents/doc-123/rerun
Authorization: Bearer <login token>
Idempotency-Key: 2b9d6c1e-5a43-4f0e-8d27-61c0e9a7b354

{"mode": "full", "expected_run_id": "400d...", "size_bytes": 498000, "sha256": "Xk2pLw9c..."}

202 Accepted
{"document_id": "doc-123", "run_id": "9e1b...", "status": "SUBMITTED",
 "upload_url": "https://...", "status_url": "/documents/doc-123/status"}
```

1. The API creates a new run. Each run has its own file name in S3, so the new file never overwrites the old one.
2. The client uploads the file, and the S3 event starts the work, as for a new document.
3. Clients see the old results until the new run is complete. If the file does not arrive in one hour, the new run becomes `FAILED` and the old results stay.

**A rerun without a new file has no S3 event.** The API saves the change first and then sends the message itself, to the queue of the stage that must run again. If the API dies in between, the maintenance job sends the message.

All routes can answer 401 (no login), 422 (bad input) and 429 (too many requests). The POC keeps `POST /process` with the text in the body, because the assignment asks for it.

**Message to the classifiers:** `{"run_id": "...", "token_ids": ["...", "..."]}`. It holds IDs only, never document text.

## 6. Complete architecture diagram

```mermaid
flowchart TB
    Client([Client])
    DNS[DNS<br/>finds the address of our API and of S3]

    subgraph Edge[Edge]
        GW[WAF and API Gateway<br/>login check, rate limit]
        LB[Load balancer<br/>health checks, spreads requests]
    end

    API[API x 2 or more<br/>ownership, idempotency key, queries]
    S3[(S3<br/>original files)]
    PG[(PostgreSQL<br/>source of truth<br/>primary and standby)]

    subgraph Stage1[Stage 1: extraction]
        Q1[[SQS extract]]
        EX[Extractors x N]
        D1[[Extract DLQ]]
    end

    subgraph Stage2[Stage 2: classification]
        Q2[[SQS classify]]
        CL[Classifiers x N]
        D2[[Classify DLQ]]
    end

    LLM[LLM provider]
    MT[Maintenance job<br/>closes failed work, resends lost work]
    OBS[Metrics and alerts]

    Client -.->|address lookup| DNS
    Client -->|1. register document, get upload URL| GW --> LB --> API
    API -->|2. save run and key| PG
    Client -->|3. upload to S3's own address<br/>with the signed URL| S3
    S3 -->|4. file created event| Q1 --> EX
    EX -->|5. read file| S3
    EX -->|6. save all tokens in one commit| PG
    EX -->|7. token IDs| Q2 --> CL
    CL <-->|8. classify| LLM
    CL -->|9. save answers| PG
    API -.->|full rerun, same text| Q1
    API -.->|partial rerun| Q2
    Q1 -.->|after 5 tries| D1 -.-> MT
    Q2 -.->|after 5 tries| D2 -.-> MT
    MT -.-> PG
    MT -.-> Q1
    MT -.-> Q2
    MT -.-> OBS
```

**The client makes two separate calls.** The first goes through the gateway: login, rate limit and ownership are checked there, and the client gets a signed URL. The second goes straight to S3, which checks the signature. DNS only gives the client an address, and no traffic passes through it.

Each service scales alone: the API by traffic, and the workers by the age of the oldest message in their queue. Workers need no load balancer, because they take messages when they are free.

## 7. Deep dive

### 7.1 The chosen approach

**S3 events start the work, SQS moves it between the stages, and PostgreSQL knows the truth.**

Files go straight to S3, so something must tell us that a file arrived. S3 can send this event directly to SQS. Once we use one queue, a second one for classification costs little. SQS also gives us retries, time limits and a queue for failed messages, which the POC had to write itself.

Three rules make it safe:

1. **Save first, send next, delete the own message last.**
2. **Every step can run twice.** The second time changes nothing.
3. **If a queue and the database disagree, the database is right.**

**Example: the extractor saves 100 tokens and dies before it sends the messages.** It did not delete its own message, so SQS delivers it again. The next extractor sees that the tokens exist, skips the extraction, sends the IDs of all open tokens, and deletes the message.

### 7.2 Pros and cons

| Pros | Cons | How we handle the con |
|---|---|---|
| Large files never pass through our API | The API does not know at once if the upload worked | After one hour without a file, the run becomes `FAILED` |
| Retries and failed-message queues are built in | Messages can arrive twice | A save works only on open tokens |
| Each stage scales by its queue length | State lives in a queue and a database | The database decides, and lost work is sent again |
| One slow message does not block the others | More parts to run than in the POC | AWS runs the queues, and we add alerts |
| One database gives transactions and flexible search | One main server takes all writes | A larger server first, then a split by customer |

### 7.3 Why not other technologies

| Technology | Good at | Why not now | When yes |
|---|---|---|---|
| PostgreSQL as queue (POC) | One commit for data and work, easy to run locally | Our own retry code, and one large document is slow | It is right for the POC |
| **Kinesis** | Replay, many readers. Since November 2026 also queues with a DLQ | S3 cannot send to it directly. The queue feature is very new | **Second choice:** several systems need the events |
| Kafka | Replay, many readers, any cloud | A cluster to run. S3 cannot send to it directly | The company already runs Kafka |
| Temporal | Remembers every step, retries, long waits | One more platform for only two fixed stages | A third stage or human approval |
| Flink | Live calculations over streams | Our work is slow model calls | Live alerts across documents |
| DynamoDB | Very high write rate | Most filters need their own index. At most 100 actions in one transaction | **Second choice:** writes outgrow PostgreSQL |
| MongoDB | Flexible JSON | Our data has a fixed shape, so we gain little | Very different document types |
| Cassandra | Very high write rate, several regions | Usually one table per search type | A much larger scale |
| Redshift | Reports over billions of rows | Not for many small updates or quick lookups | Reports, from a copy of the data |

**"Why not Kafka, and simply not move the offset?"** It is the same idea as our rule "delete the message last", and it would work. But a classic Kafka offset is one number per partition:

```text
Partition:  m1 done | m2 slow model call | m3 done | m4 done

Kafka:  the offset must stay before m2. After a crash, m2, m3 and m4 all come again.
SQS:    m1, m3 and m4 are already deleted. Only m2 comes again.
```

Our calls are slow and fail one by one, so confirming each message fits better. New Kafka versions (share groups, from 4.2) can do this too, but we would still have a cluster to run.

**"Why not Temporal?"** It is the strongest alternative. It would replace the second queue and the resend job, because it remembers the next step. But we would still need token rows for search and progress, and a crash between the model's answer and the save would still repeat the call.

**"Why not NoSQL?"** We have about 116 tokens per second on average, and every token has the same fields. SQL makes three things easy: saving all tokens of a document together, closing a document exactly once, and searching by any mix of filters.

**"The system writes more than it reads. Why not a write database, and Redshift for the reads?"** It is true that we write about 10 times more rows than we serve read requests. But two facts matter:

- **The writes are small and grouped.** One commit saves up to 10 answers, or all tokens of a document. At the peak that is about 130 commits per second. A small laptop test of the POC saved about 2,000 tokens per second with two commits for each, so one PostgreSQL server should be enough. A load test must confirm it.
- **Our reads are not reports.** They are quick questions like "what is the status of doc-123?" Redshift is built for large scans, not for many small lookups. It would also be a few seconds behind, so the progress could be wrong.

Splitting reads from writes is a good idea when we need it, in this order: first a PostgreSQL read replica for searches. Then Redshift for reports, because AWS can copy the data from RDS PostgreSQL without our own code (zero-ETL). If the writes themselves become too many: DynamoDB for writes, and OpenSearch as the copy for searches.

### 7.4 Six points that are critical in production and not in the POC

**1. Direct upload to S3.** The POC sends the text through the API and stores it in PostgreSQL. In production that is 50 GB per day. The file does not go through the gateway, because the gateway accepts at most 10 MB and our API would only pass the bytes on. It is still protected: the bucket is private, only a logged-in client gets a URL, and the URL is valid for 15 minutes, for one file name, one size and one checksum. Whoever holds the URL can use it, so we never write it to the logs.

**2. A dead-letter queue (DLQ), with someone who reads it.** After 5 failed tries, SQS moves a message to the DLQ. That alone is not enough, because the document would stay `CLASSIFYING` forever. The maintenance job reads the DLQ, marks the open tokens as `FAILED`, closes the document and sends an alert. After the fix, a partial rerun repeats only the failed tokens.

**3. Idempotency, which means that a repeat is safe.** There are three kinds of repeats:

| What repeats | Protection |
|---|---|
| The client sends a request again | `Idempotency-Key`, saved in the same commit as the run. Same key: same run. Same key with another request: 422 |
| S3 or SQS delivers a message twice | Check the status of the run and its tokens first |
| Two workers answer the same token | `UPDATE tokens ... WHERE status = 'PENDING'`. The first answer wins, the second changes nothing |

**4. Login, rate limit and separate customers.** The POC is open to anyone who can reach it. In production, the gateway checks the login and limits requests per client. The API takes the customer from the login token, never from the request, and answers 404 for another customer's document.

**5. A real model with limits.** One request can bring thousands of model calls, so the gateway limit does not protect the model. Each classifier gets a fixed share of the model quota. When the provider is down, classifiers **stop taking messages**, so an outage does not use up the 5 tries. In the POC, three quick errors make a token `FAILED`. Near the peak, we put 10 tokens in one call to need 10x fewer calls. Before each change of model, prompt or batch size, we run an **eval**: a small set of examples with known answers, to see if the quality went down.

**6. Monitoring and alerts.** The POC only writes logs. We need alerts for: any message in a DLQ, the oldest message over 5 minutes, failed tokens over 1%, "too many requests" answers from the model, and model cost per document.

### 7.5 An index for the open tokens

Three steps ask "which tokens of this run are still open?": the extractor when its message comes again, the maintenance job, and the check that closes a document. In a document with 50,000 tokens, this must not read all the finished rows. A partial index holds only the open ones:

```sql
CREATE INDEX tokens_open ON tokens (run_id, seq) WHERE status = 'PENDING';
```

The query must repeat `status = 'PENDING'`, or PostgreSQL cannot use the index.

**Measured on a laptop with the POC, one document of 50,000 tokens:** a full claim without this kind of index took 8 to 34 ms. With it, the lookup took less than 0.1 ms. The first number is the whole claim and the second is only the lookup, so this is not an exact speedup. The POC also has a `PROCESSING` status, so its index covered both open statuses.

**The cost:** one more index makes each insert and update a little slower. It is not in the POC, because with about 100 tokens per document the gain is too small to notice.

### 7.6 Protecting customer data

| Topic | What we do |
|---|---|
| **Backups** | A standby database is not a backup, because a wrong `DELETE` is copied to it too. We keep daily backups and the change log for 14 days (*assumed*), so we can restore the database to a chosen moment (point-in-time recovery). S3 keeps old file versions for the same time |
| **Restore targets** | Lose at most 5 minutes of database changes, and be back in 1 hour (*assumed*). We practice a restore before the launch and then regularly. After a restore, the maintenance job sends open work again |
| **Deletion** | When a customer asks, we delete the S3 file with all its versions, the runs, the tokens and the idempotency keys. Backups still hold the data until they expire after 14 days. We keep a list of deleted IDs outside this database, and repeat the deletions after a restore |
| **External LLM** | Before the first model call, the classifier checks a setting of the customer: may we send their data to this provider? If not, the run becomes `FAILED` with a clear code, and no text is sent |

We turn that setting on only after we check three things: the customer agreed, the provider works in an allowed region, and the contract says how long the provider keeps the text and that it does not train on it. We send only the token and its sentence, never the whole document. Logs hold IDs and times, never text.

### 7.7 Rollout plan

| Step | What we do | We continue when |
|---|---|---|
| 1. Load test | Run the peak of section 3 (12 documents per second) with a mock model that waits 2 seconds. Also stop a worker, switch to the standby database, and block the model | The targets of section 2 are met, and no document is lost |
| 2. Real model | Test documents only, to check the quota, the cost and the eval | The eval result and the cost per document are accepted |
| 3. Real customers | One small customer, then about 5%, 25% and 100% of the customers | One quiet week at each step (*assumed*), without the alerts of section 7.4 |

**The way back:** a setting per customer chooses the old or the new version for *new* runs. If something goes wrong, we switch it back. A run that already started finishes on the version that started it, so two versions never work on the same run. Database changes only add tables and columns until the rollout is complete, so the old version keeps working.

---

**Sources:** [PostgreSQL partitioning limits](https://www.postgresql.org/docs/16/ddl-partitioning.html) ·
[RDS point-in-time recovery](https://docs.aws.amazon.com/AmazonRDS/latest/UserGuide/USER_PIT.html) ·
[S3 events](https://docs.aws.amazon.com/AmazonS3/latest/userguide/EventNotifications.html) ·
[SQS visibility timeout](https://docs.aws.amazon.com/AWSSimpleQueueService/latest/SQSDeveloperGuide/sqs-visibility-timeout.html) ·
[SQS dead-letter queues](https://docs.aws.amazon.com/AWSSimpleQueueService/latest/SQSDeveloperGuide/sqs-dead-letter-queues.html) ·
[Kinesis queues](https://docs.aws.amazon.com/streams/latest/dev/queues-quotas.html) ·
[Kafka share groups](https://cwiki.apache.org/confluence/display/KAFKA/KIP-932%3A+Queues+for+Kafka) ·
[Presigned URLs](https://docs.aws.amazon.com/AmazonS3/latest/userguide/using-presigned-url.html) ·
[API Gateway limits](https://docs.aws.amazon.com/apigateway/latest/developerguide/api-gateway-execution-service-limits-table.html) ·
[RDS zero-ETL to Redshift](https://docs.aws.amazon.com/AmazonRDS/latest/UserGuide/zero-etl.html) ·
[DynamoDB transactions](https://docs.aws.amazon.com/amazondynamodb/latest/developerguide/transaction-apis.html) ·
[Idempotency-Key draft](https://datatracker.ietf.org/doc/draft-ietf-httpapi-idempotency-key-header/). 

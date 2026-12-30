# Prompts used with the AI agent

Tool: Claude Code. User prompts are quoted as written, spelling included.
Long pasted material is summarised in [brackets].

## Design

| # | Prompt | What came out of it |
|---|---|---|
| 1 | "i want to implamentation on python" [assignment PDF] | The agent checked the PC first: Python 3.14, no Docker. It asked before designing. |
| 2 | "why do you think that need to use SQL? on the clasification, and why rabbitQ? why not use kafka, redis or langgraph or anything? i whant to know the tredoffs" | Comparison of queue options. Decision: no Docker, mock model by default, live key in `.env`. |
| 3 | "why not use temporal or other sate workflow to the retries? explain me the tredoff" [interview rules, now `CLAUDE.md`] | Temporal compared with token rows as the checkpoint. |
| 4 | "i want that you write all the options pons, cons, and tredoffs to the archtucture i want to think about that so write all the options on the plan.md" | Eight options with pros and cons. |
| 5 | "think also about all this" [review feedback about agents, RAG, evals and frameworks] | Kept: output validation, rate limits, evals, simple tracing. Rejected: RAG, CAG, agent framework. |
| 6 | "plan this to implementiotion" [`plan.md`, the build specification] | The first agent plan was rejected and replaced by this specification. |
| 7 | "implementation" | Build started, step by step. |
| 8 | "import : use python 3.14 /superpowers:writing-plans" [the plan and both specifications] | Python 3.14 became the target version. The agent read the existing code and wrote a plan for the remaining work: `docs/superpowers/plans/2026-12-30-document-pipeline.md`. |
| 9 | "where is Extraction and where Classification on the code? also i want that the readme write the arctucture to the projcet to the POC and how to running the test and the code, also add poetry to the venv libary and .gitignore file" [assignment PDF] | Neither stage existed yet, only the store. The agent built both, the workers, the API and the launcher. Poetry and a new README were added. |
| 10 | "i want that the classes every class on diffrent file, and olso orginazetions the folder" | One class per file, in folders by responsibility. Tests are split into `unit` and `integration`. |
| 11 | "i dont need @requirements-dev.txt @requirements.txt @poetry.toml together, i need only poetry file" | The `requirements` files were removed. Poetry is the only place for dependencies. |
| 12 | "dont change the code, i want to only write a production design with all requerments, pons, cons, and all options ways recommands and way i did the POc and i write a file that what i do on the arctucture and the code to this system bo on production" [advice from another AI chat, assignment PDF] | First version of the production design. |
| 13 | "i think maybe missing apigatway to auth, rate limit and load balancer" | API Gateway, firewall and load balancer added to the design. |
| 14 | "maybe i can use flink, casandra , redshift, mongodb or other tecnolegics" | Each one compared with the needs of this system. PostgreSQL stayed the main database. |
| 15 | "so what about the prod design now?" [a list of seven sections for the document] | The agent added sections that were not on the list. |
| 16 | "I asked you for the document to be written in the form:" [the same seven sections] | The document was rewritten with exactly these seven sections. |
| 17 | "I think the user should upload the file to S3 using a presigned URL. We would then have Kafka/SQS receive an event indicating that a new file has arrived. An extraction process would consume this event, perform the necessary processing, and save the data to a database (which specific database—perhaps a NoSQL one?). Finally, it would push events into Kafka, from which the classification component would consume them." | This became the production flow. The agent asked about the open decisions first. |
| 18 | "1. use sqs but dont porget DLQ 3. why not use temporal to manage it or kafka and not move the offset? 4. add idempontency request key6. dont change the POC code, i want to write only a file about PROD. maybe we can use kinesis instead of sqs." | SQS with a DLQ, and an idempotency key. Kafka, Kinesis and Temporal are compared in the design. |
| 19 | "Please include only 3–6 key points that are critical for production but were not present in the POC." | The document was cut to about half, with six points. |
| 20 | "But what about the part where the client uploads directly to S3? Doesn't it need to go through DNS and API Gateway first? Why not ingest the data into a database designed for high write volumes, and then add a layer—such as Redshift—to handle subsequent read operations? After all, the current pipeline is write-heavy. Take another look to see that I met all the requirements of the exercise." | Both questions checked. The audit found two missing tests: a crash in the middle, and several documents together. |
| 21 | "yes, also change start.py to main.py" | `demo.py` and `test_scenarios.py` cover the gaps. The launcher was renamed. |
| 22 | "what about evals?" | Not built: the mock model follows fixed rules, so an eval would only measure those rules. The production design says when an eval is needed. |
| 23 | "/code-review", then: "about 7 look at what need to do on the assimengt . about 9 : on the POC i do only little -medium size files. on the @docs/SCALE_OUT_DESIGN.md i wirte about prodaction and lage file- please check that i write about this case on @docs/SCALE_OUT_DESIGN.md . fix all the issues" [11 review findings, assignment PDF] | Ten findings fixed in the code. Number 9 (slow claim on a very large document) stays a known limit of the POC. The scale-out design did not cover it, so a "Large documents" section was added. |

## Changes to the specification, approved before coding

Found by reading `plan.md` line by line:

1. When every eligible document is locked, wait for the lock instead of reporting "no work".
2. A wrong token count marks the document `FAILED` instead of raising an error forever.
3. A save checks `claim_id` only, so a late but still owned answer is kept.
4. After HTTP 429, wait at least 30 seconds and pause the worker.
5. Python 3.14 is the target version, not 3.12.
6. Windows shutdown uses `CTRL_BREAK_EVENT`, because Windows has no `SIGTERM`.

## Verification log

| Step | Evidence |
|---|---|
| 1. Database and settings | 15 tests passed on Windows 11, Python 3.14 |
| 2. Store | 50 tests passed. Review found that `\ud800` in the text passed validation. A failing test was written first, then the fix. |
| 3. Extraction | 23 tests. Checking the output by eye found "New GDPR" marked as a person. A failing assertion was added first, then the fix. |
| 4. Classification, workers, API, launcher | 166 tests passed on Windows 11, Python 3.14. The assignment's `curl` commands ran on port 8080. One classifier was killed and the other continued. |
| 5. Poetry | Clean copy, new environment, `poetry install`: all tests passed. |
| 6. Scenarios and rename | `demo.py`: all six scenarios passed in 36 seconds. Every process was killed at 30 of 100. After the restart the 30 did not change, and only the one lost answer was asked twice. All 172 tests passed. |
| 7. Code review fixes | Failing tests were written first for seven findings. All 181 tests and `demo.py` passed. The entities of the four sample documents did not change, only wrong sentence numbers in `large.txt`. With 50,000 tokens in one document, a save takes about 1 ms, and the old count query alone took about 9 ms. |

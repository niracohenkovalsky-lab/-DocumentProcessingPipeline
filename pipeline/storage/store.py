"""All SQL. Every public method is one short transaction.

Lock order is always: the document row first, then its tokens. One order means no deadlocks.
No transaction is ever open while a model is running.
"""

import logging
from contextlib import contextmanager
from uuid import UUID, uuid4

from psycopg_pool import ConnectionPool

from pipeline.domain.occurrence import Occurrence
from pipeline.domain.prediction import Prediction
from pipeline.domain.token_input import TokenInput
from pipeline.storage.document_claim import DocumentClaim
from pipeline.storage.document_not_found import DocumentNotFound
from pipeline.storage.run_conflict import RunConflict
from pipeline.storage.run_info import RunInfo
from pipeline.storage.token_claim import TokenClaim

log = logging.getLogger(__name__)


class Store:
    def __init__(self, pool: ConnectionPool, lease_seconds: float = 60, max_attempts: int = 3):
        self._pool = pool
        self.lease_seconds = lease_seconds
        self._max_attempts = max_attempts

    @contextmanager
    def _transaction(self):
        """Commit at the end of the block. Roll back if it raises."""
        with self._pool.connection() as conn, conn.cursor() as cur:
            yield cur

    # --- API commands ---

    def submit(self, document_id: str, text: str) -> RunInfo:
        with self._transaction() as cur:
            row = cur.execute(
                """INSERT INTO documents (document_id, run_id, source_text) VALUES (%s, %s, %s)
                   ON CONFLICT (document_id) DO NOTHING RETURNING run_id, status""",
                (document_id, uuid4(), text),
            ).fetchone()
            if row:
                return RunInfo(document_id, row["run_id"], row["status"], changed=True)
            row = self._lock_document(cur, document_id)
            if row["source_text"] != text:
                raise RunConflict("SOURCE_CHANGED", row["run_id"])
            return RunInfo(document_id, row["run_id"], row["status"], changed=False)

    def rerun(self, document_id: str, expected_run_id: UUID, mode: str,
              text: str | None = None) -> RunInfo:
        with self._transaction() as cur:
            doc = self._lock_document(cur, document_id)
            if doc["run_id"] != expected_run_id:
                raise RunConflict("STALE_RUN", doc["run_id"])
            if mode == "full":
                return self._replace_run(cur, document_id, text)
            return self._repair_run(cur, doc)

    def _replace_run(self, cur, document_id: str, text: str | None) -> RunInfo:
        """Old tokens and the new run ID change in one commit, so nothing stale can remain."""
        run_id = uuid4()
        cur.execute("DELETE FROM tokens WHERE document_id = %s", (document_id,))
        cur.execute(
            """UPDATE documents SET run_id = %s, source_text = COALESCE(%s, source_text),
                   status = 'QUEUED', total_tokens = NULL, extraction_attempts = 0,
                   available_at = now(), run_created_at = now(), last_claim_at = NULL,
                   claim_id = NULL, lease_until = NULL, failure_stage = NULL, error_code = NULL,
                   extraction_started_at = NULL, extraction_ended_at = NULL,
                   classification_started_at = NULL, classification_ended_at = NULL
               WHERE document_id = %s""",
            (run_id, text, document_id),
        )
        return RunInfo(document_id, run_id, "QUEUED", changed=True)

    def _repair_run(self, cur, doc: dict) -> RunInfo:
        """Retry only what failed. Saved classifications are not touched."""
        document_id, run_id = doc["document_id"], doc["run_id"]
        if doc["status"] != "FAILED":
            return RunInfo(document_id, run_id, doc["status"], changed=False)
        if doc["failure_stage"] == "extraction":
            cur.execute(
                """UPDATE documents SET status = 'QUEUED', extraction_attempts = 0,
                       available_at = now(), failure_stage = NULL, error_code = NULL,
                       extraction_ended_at = NULL
                   WHERE document_id = %s""",
                (document_id,),
            )
            return RunInfo(document_id, run_id, "QUEUED", changed=True)
        cur.execute(
            """UPDATE tokens SET status = 'PENDING', attempts = 0, available_at = now(),
                   error_code = NULL
               WHERE run_id = %s AND status = 'FAILED'""",
            (run_id,),
        )
        cur.execute(
            """UPDATE documents SET status = 'CLASSIFYING', failure_stage = NULL,
                   error_code = NULL, classification_ended_at = NULL
               WHERE document_id = %s""",
            (document_id,),
        )
        self._finalize_if_done(cur, document_id, run_id)
        status = self._lock_document(cur, document_id)["status"]
        return RunInfo(document_id, run_id, status, changed=True)

    @staticmethod
    def _lock_document(cur, document_id: str) -> dict:
        row = cur.execute(
            """SELECT document_id, run_id, status, failure_stage, source_text
               FROM documents WHERE document_id = %s FOR UPDATE""",
            (document_id,),
        ).fetchone()
        if row is None:
            raise DocumentNotFound(document_id)
        return row

    # --- Extraction ---

    def claim_document(self) -> DocumentClaim | None:
        while True:
            with self._transaction() as cur:
                doc = cur.execute(
                    """SELECT document_id, run_id, source_text, extraction_attempts
                       FROM documents
                       WHERE (status = 'QUEUED' AND available_at <= now())
                          OR (status = 'EXTRACTING' AND lease_until <= now())
                       ORDER BY available_at, document_id
                       LIMIT 1 FOR UPDATE SKIP LOCKED"""
                ).fetchone()
                if doc is None:
                    return None
                if doc["extraction_attempts"] >= self._max_attempts:
                    self._mark_extraction_failed(cur, doc["document_id"], "ATTEMPTS_EXHAUSTED")
                    continue  # that worker died on its last attempt; look for other work
                claim = DocumentClaim(doc["document_id"], doc["run_id"], uuid4(),
                                      doc["extraction_attempts"] + 1, doc["source_text"])
                cur.execute(
                    """UPDATE documents SET status = 'EXTRACTING', extraction_attempts = %s,
                           claim_id = %s,
                           lease_until = clock_timestamp() + make_interval(secs => %s),
                           extraction_started_at =
                               COALESCE(extraction_started_at, clock_timestamp())
                       WHERE document_id = %s""",
                    (claim.attempts, claim.claim_id, self.lease_seconds, claim.document_id),
                )
                return claim

    def publish_extraction(self, claim: DocumentClaim, occurrences: list[Occurrence]) -> bool:
        """Save all tokens and move to the next stage, or nothing. False means a stale claim."""
        with self._transaction() as cur:
            if not self._owns_document(cur, claim):
                return False
            cur.executemany(
                """INSERT INTO tokens (token_id, document_id, run_id, seq, token_text, entity_type,
                       page, sentence, char_start, char_end, context)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                [(uuid4(), claim.document_id, claim.run_id, seq, o.text, o.entity_type, o.page,
                  o.sentence, o.char_start, o.char_end, o.context)
                 for seq, o in enumerate(occurrences)],
            )
            # With no tokens there is nothing to classify, so the document is already done.
            cur.execute(
                """UPDATE documents SET total_tokens = %(total)s,
                       status = CASE WHEN %(total)s = 0 THEN 'COMPLETED' ELSE 'CLASSIFYING' END,
                       extraction_ended_at = now(),
                       classification_started_at = CASE WHEN %(total)s = 0 THEN now() END,
                       classification_ended_at = CASE WHEN %(total)s = 0 THEN now() END,
                       claim_id = NULL, lease_until = NULL, error_code = NULL
                   WHERE document_id = %(document_id)s""",
                {"total": len(occurrences), "document_id": claim.document_id},
            )
            return True

    def fail_document(self, claim: DocumentClaim, code: str, retry_in: float | None) -> bool:
        """Retry after `retry_in` seconds. None, or no attempts left, means FAILED."""
        with self._transaction() as cur:
            if not self._owns_document(cur, claim):
                return False
            if retry_in is None or claim.attempts >= self._max_attempts:
                self._mark_extraction_failed(cur, claim.document_id, code)
            else:
                cur.execute(
                    """UPDATE documents SET status = 'QUEUED', error_code = %s,
                           claim_id = NULL, lease_until = NULL,
                           available_at = clock_timestamp() + make_interval(secs => %s)
                       WHERE document_id = %s""",
                    (code, retry_in, claim.document_id),
                )
            return True

    @staticmethod
    def _owns_document(cur, claim: DocumentClaim) -> bool:
        return cur.execute(
            """SELECT 1 FROM documents
               WHERE document_id = %s AND run_id = %s AND claim_id = %s FOR UPDATE""",
            (claim.document_id, claim.run_id, claim.claim_id),
        ).fetchone() is not None

    @staticmethod
    def _mark_extraction_failed(cur, document_id: str, code: str) -> None:
        cur.execute(
            """UPDATE documents SET status = 'FAILED', failure_stage = 'extraction',
                   error_code = %s, extraction_ended_at = clock_timestamp(),
                   claim_id = NULL, lease_until = NULL
               WHERE document_id = %s""",
            (code, document_id),
        )

    # --- Classification ---

    def claim_token(self) -> TokenClaim | None:
        while True:
            with self._transaction() as cur:
                # SKIP LOCKED spreads workers over documents. If every document with work is
                # locked for a moment, wait for one instead of reporting "no work".
                doc = self._pick_document(cur, "SKIP LOCKED") or self._pick_document(cur, "")
                if doc is None:
                    return None
                # shortcut: reads many rows of a very large document, add a partial index on
                # (run_id, seq) for open tokens then. See "Large documents" in SCALE_OUT_DESIGN.md.
                token = cur.execute(
                    """SELECT token_id, attempts, token_text AS text, entity_type, page, sentence,
                              char_start, char_end, context
                       FROM tokens
                       WHERE run_id = %s
                         AND ((status = 'PENDING' AND available_at <= now())
                           OR (status = 'PROCESSING' AND lease_until <= now()))
                       ORDER BY seq LIMIT 1 FOR UPDATE""",
                    (doc["run_id"],),
                ).fetchone()
                if token is None:
                    continue  # another worker took the last one while we waited
                attempts = token.pop("attempts")
                if attempts >= self._max_attempts:
                    self._mark_token_failed(cur, token["token_id"], "ATTEMPTS_EXHAUSTED")
                    self._finalize_if_done(cur, doc["document_id"], doc["run_id"])
                    continue
                claim = TokenClaim(doc["document_id"], doc["run_id"], uuid4(), attempts + 1,
                                   TokenInput(**token))
                cur.execute(
                    """UPDATE tokens SET status = 'PROCESSING', attempts = %s, claim_id = %s,
                           lease_until = clock_timestamp() + make_interval(secs => %s)
                       WHERE token_id = %s""",
                    (claim.attempts, claim.claim_id, self.lease_seconds, token["token_id"]),
                )
                cur.execute(
                    """UPDATE documents SET last_claim_at = clock_timestamp(),
                           classification_started_at =
                               COALESCE(classification_started_at, clock_timestamp())
                       WHERE document_id = %s""",
                    (claim.document_id,),
                )
                return claim

    @staticmethod
    def _pick_document(cur, lock_option: str) -> dict | None:
        """The document that waited longest for a turn, so a large one cannot block the rest."""
        return cur.execute(
            f"""SELECT d.document_id, d.run_id FROM documents d
                WHERE d.status = 'CLASSIFYING' AND EXISTS (
                    SELECT 1 FROM tokens t WHERE t.run_id = d.run_id
                      AND ((t.status = 'PENDING' AND t.available_at <= now())
                        OR (t.status = 'PROCESSING' AND t.lease_until <= now())))
                ORDER BY d.last_claim_at NULLS FIRST, d.run_created_at, d.document_id
                LIMIT 1 FOR UPDATE OF d {lock_option}"""
        ).fetchone()

    def save_prediction(self, claim: TokenClaim, prediction: Prediction, model: str) -> bool:
        """False means the claim is stale: another worker or another run owns the token now."""
        if prediction.token_id != claim.token.token_id:
            raise ValueError("prediction is for another token")
        with self._transaction() as cur:
            if not self._lock_active_run(cur, claim):
                return False
            cur.execute(
                """UPDATE tokens SET status = 'CLASSIFIED', classification = %s, confidence = %s,
                       reasoning = %s, model = %s, classified_at = clock_timestamp(),
                       claim_id = NULL, lease_until = NULL, error_code = NULL
                   WHERE token_id = %s AND claim_id = %s""",
                (prediction.category, prediction.confidence, prediction.reasoning, model,
                 claim.token.token_id, claim.claim_id),
            )
            if cur.rowcount == 0:
                return False
            self._finalize_if_done(cur, claim.document_id, claim.run_id)
            return True

    def fail_token(self, claim: TokenClaim, code: str, retry_in: float | None) -> bool:
        """Retry after `retry_in` seconds. None, or no attempts left, means FAILED."""
        with self._transaction() as cur:
            if not self._lock_active_run(cur, claim):
                return False
            owned = cur.execute(
                "SELECT 1 FROM tokens WHERE token_id = %s AND claim_id = %s FOR UPDATE",
                (claim.token.token_id, claim.claim_id),
            ).fetchone()
            if owned is None:
                return False
            if retry_in is None or claim.attempts >= self._max_attempts:
                self._mark_token_failed(cur, claim.token.token_id, code)
                self._finalize_if_done(cur, claim.document_id, claim.run_id)
            else:
                cur.execute(
                    """UPDATE tokens SET status = 'PENDING', error_code = %s,
                           claim_id = NULL, lease_until = NULL,
                           available_at = clock_timestamp() + make_interval(secs => %s)
                       WHERE token_id = %s""",
                    (code, retry_in, claim.token.token_id),
                )
            return True

    @staticmethod
    def _lock_active_run(cur, claim: TokenClaim) -> bool:
        return cur.execute(
            """SELECT 1 FROM documents
               WHERE document_id = %s AND run_id = %s AND status = 'CLASSIFYING' FOR UPDATE""",
            (claim.document_id, claim.run_id),
        ).fetchone() is not None

    @staticmethod
    def _mark_token_failed(cur, token_id: UUID, code: str) -> None:
        cur.execute(
            """UPDATE tokens SET status = 'FAILED', error_code = %s,
                   claim_id = NULL, lease_until = NULL
               WHERE token_id = %s""",
            (code, token_id),
        )

    @staticmethod
    def _finalize_if_done(cur, document_id: str, run_id: UUID) -> None:
        """Close the document after its last token. The caller must hold the document lock.

        The lock makes the last two workers take turns, so the second one sees the first
        one's result and at least one of them closes the document.
        """
        # Runs after every token, so it must be cheap. The full count runs only once, at the end.
        if cur.execute(
            """SELECT 1 FROM tokens
               WHERE run_id = %s AND status IN ('PENDING', 'PROCESSING') LIMIT 1""",
            (run_id,),
        ).fetchone():
            return
        row = cur.execute(
            """SELECT d.total_tokens, count(t.token_id) AS rows,
                      count(*) FILTER (WHERE t.status = 'FAILED') AS failed
               FROM documents d LEFT JOIN tokens t ON t.run_id = d.run_id
               WHERE d.run_id = %s GROUP BY d.total_tokens""",
            (run_id,),
        ).fetchone()
        error = None
        if row["rows"] != row["total_tokens"]:
            error = "TOKEN_COUNT_MISMATCH"  # should be impossible; stop instead of looping
            log.error("token_count_mismatch document_id=%s run_id=%s", document_id, run_id)
        elif row["failed"]:
            error = "TOKENS_FAILED"
        cur.execute(
            """UPDATE documents SET status = %s, failure_stage = %s, error_code = %s,
                   classification_ended_at = clock_timestamp()
               WHERE document_id = %s""",
            ("FAILED" if error else "COMPLETED", "classification" if error else None, error,
             document_id),
        )

    # --- Queries ---

    def get_status(self, document_id: str) -> dict:
        """The manifest and the live counts, read in one statement so they always agree."""
        with self._transaction() as cur:
            row = cur.execute(
                """SELECT d.document_id, d.run_id, d.status, d.total_tokens, d.failure_stage,
                       d.error_code, d.created_at, d.extraction_started_at, d.extraction_ended_at,
                       d.classification_started_at, d.classification_ended_at,
                       EXTRACT(EPOCH FROM d.extraction_ended_at - d.extraction_started_at)::float
                           AS extraction_seconds,
                       EXTRACT(EPOCH FROM
                           d.classification_ended_at - d.classification_started_at)::float
                           AS classification_seconds,
                       c.*
                   FROM documents d CROSS JOIN LATERAL (
                       SELECT count(*) FILTER (WHERE status = 'CLASSIFIED') AS processed_count,
                              count(*) FILTER (WHERE status = 'PENDING') AS pending_count,
                              count(*) FILTER (WHERE status = 'PROCESSING') AS processing_count,
                              count(*) FILTER (WHERE status = 'FAILED') AS failed_count
                       FROM tokens WHERE run_id = d.run_id) c
                   WHERE d.document_id = %s""",
                (document_id,),
            ).fetchone()
        if row is None:
            raise DocumentNotFound(document_id)
        return row

    def list_tokens(self, *, limit: int, document_id: str | None = None,
                    classification: str | None = None, entity_type: str | None = None,
                    page: int | None = None, status: str | None = None,
                    after: tuple[str, int] | None = None,
                    expected_run_id: UUID | None = None) -> list[dict]:
        """Tokens ordered by (document_id, seq), starting after the given position.

        `expected_run_id` is the run of the document at that position. Only that document can be
        half read, so it is the only one where a rerun would mix two runs.
        """
        filters = {"document_id": document_id, "classification": classification,
                   "entity_type": entity_type, "page": page, "status": status}
        # Column names come from the fixed dict above. Values are always bound parameters.
        conditions = [f"{column} = %({column})s"
                      for column, value in filters.items() if value is not None]
        params = {**filters, "limit": limit}
        if after:
            conditions.append("(document_id, seq) > (%(after_document)s, %(after_seq)s)")
            params |= {"after_document": after[0], "after_seq": after[1]}
        where = "WHERE " + " AND ".join(conditions) if conditions else ""
        with self._transaction() as cur:
            # Both statements must see the same run, even if a rerun commits in between.
            cur.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
            if expected_run_id is not None:
                current = cur.execute("SELECT run_id FROM documents WHERE document_id = %s",
                                      (after[0],)).fetchone()
                if current is None:
                    raise DocumentNotFound(after[0])
                if current["run_id"] != expected_run_id:
                    raise RunConflict("STALE_RUN", current["run_id"])
            return cur.execute(
                f"""SELECT token_id, document_id, run_id, seq, token_text AS text, entity_type,
                           page, sentence, char_start, char_end, status, classification,
                           confidence, reasoning, model, error_code, classified_at
                    FROM tokens {where} ORDER BY document_id, seq LIMIT %(limit)s""",
                params,
            ).fetchall()

    def is_ready(self) -> bool:
        with self._transaction() as cur:
            row = cur.execute("SELECT to_regclass('tokens') IS NOT NULL AS ready").fetchone()
        return row["ready"]

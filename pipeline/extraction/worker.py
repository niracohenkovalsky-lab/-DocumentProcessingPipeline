"""Extraction process: claim a document, extract, publish all its tokens in one commit."""

import logging
import sys
import time

import psycopg

from pipeline.extraction.extractor import Extractor
from pipeline.extraction.rule_based_extractor import RuleBasedExtractor
from pipeline.storage.store import Store
from pipeline.workers.backoff import backoff_seconds
from pipeline.workers.loop import retry_database, run_worker

log = logging.getLogger(__name__)


def extract_once(store: Store, extractor: Extractor) -> bool:
    """Process one document. False means there was no work."""
    claim = store.claim_document()
    if claim is None:
        return False
    ids = f"document_id={claim.document_id} run_id={claim.run_id} attempt={claim.attempts}"
    started = time.monotonic()
    try:
        occurrences = extractor.extract(claim.source_text)
        for o in occurrences:
            if claim.source_text[o.char_start:o.char_end] != o.text:
                raise ValueError("a span does not match the text")
        saved = retry_database(lambda: store.publish_extraction(claim, occurrences),
                               store.lease_seconds)
    except psycopg.OperationalError:
        raise  # the database is away: the lease will end and the document is tried again
    except Exception as error:  # only the type: the message may hold document text
        log.error("extraction_failed %s error=%s", ids, type(error).__name__)
        retry_database(lambda: store.fail_document(claim, "EXTRACTION_ERROR",
                                                   backoff_seconds(claim.attempts)),
                       store.lease_seconds)
        return True
    log.info("%s %s tokens=%s ms=%.0f", "extracted" if saved else "stale_result", ids,
             len(occurrences), (time.monotonic() - started) * 1000)
    return True


def main() -> int:
    extractor = RuleBasedExtractor()
    return run_worker("extractor", lambda settings, store: lambda: extract_once(store, extractor))


if __name__ == "__main__":
    sys.exit(main())

"""Classification process: claim one token, ask the model, save the answer."""

import logging
import sys
import time

import psycopg

from pipeline.classification.classifier import Classifier
from pipeline.classification.factory import create_classifier
from pipeline.classification.provider_error import ProviderError
from pipeline.classification.retry import retry_delay
from pipeline.config import Settings
from pipeline.storage.store import Store
from pipeline.workers.loop import retry_database, run_worker
from pipeline.workers.worker_pause import WorkerPause
from pipeline.workers.worker_stop import WorkerStop

log = logging.getLogger(__name__)


def classify_once(store: Store, classifier: Classifier) -> bool:
    """Process one token. False means there was no work."""
    claim = store.claim_token()  # committed: no transaction is open during the model call
    if claim is None:
        return False
    ids = (f"document_id={claim.document_id} run_id={claim.run_id} "
           f"token_id={claim.token.token_id} attempt={claim.attempts}")
    started = time.monotonic()
    try:
        prediction = classifier.classify(claim.token)
        saved = retry_database(
            lambda: store.save_prediction(claim, prediction, classifier.model_name),
            store.lease_seconds)
    except psycopg.OperationalError:
        raise  # the database is away: the lease will end and the token is tried again
    except ProviderError as error:
        failure = error
    except Exception as error:  # only the type: the message may hold document text
        log.error("unexpected_error %s error=%s", ids, type(error).__name__)
        failure = ProviderError("INTERNAL_ERROR", retryable=True)
    else:
        log.info("%s %s model=%s ms=%.0f", "classified" if saved else "stale_result", ids,
                 classifier.model_name, (time.monotonic() - started) * 1000)
        return True

    delay = retry_delay(failure, claim.attempts)
    log.warning("classification_failed %s code=%s retry_in=%s", ids, failure.code, delay)
    retry_database(lambda: store.fail_token(claim, failure.code, delay), store.lease_seconds)
    if failure.stop_worker:
        raise WorkerStop(failure.code)
    if failure.code == "RATE_LIMITED":
        raise WorkerPause(delay)
    return True


def make_step(settings: Settings, store: Store):
    classifier = create_classifier(settings)
    return lambda: classify_once(store, classifier)


def main() -> int:
    return run_worker("classifier", make_step)


if __name__ == "__main__":
    sys.exit(main())

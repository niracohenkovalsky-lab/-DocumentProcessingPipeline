"""How long to wait before the next try. The wait is stored in the database as available_at."""

import math
import time
from email.utils import parsedate_to_datetime

from pipeline.classification.provider_error import ProviderError
from pipeline.workers.backoff import backoff_seconds

RATE_LIMIT_SECONDS = 30
MAX_RETRY_AFTER_SECONDS = 86_400


def retry_delay(error: ProviderError, attempts: int) -> float | None:
    """Seconds to wait. None means: do not try again."""
    if not error.retryable:
        return None
    # A rate limit needs a long wait. A short one would use up all attempts in a few seconds.
    shortest = RATE_LIMIT_SECONDS if error.code == "RATE_LIMITED" else 0
    return max(shortest, error.retry_after or 0, backoff_seconds(attempts))


def parse_retry_after(value: str | None) -> float | None:
    """The HTTP Retry-After header: seconds or a date. Nonsense counts as missing."""
    if not value:
        return None
    try:
        seconds = float(value)
    except ValueError:
        try:
            seconds = parsedate_to_datetime(value).timestamp() - time.time()
        except ValueError:
            return None
    if not math.isfinite(seconds):
        return None
    return min(max(seconds, 0), MAX_RETRY_AFTER_SECONDS)

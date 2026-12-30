from datetime import UTC, datetime, timedelta
from email.utils import format_datetime

import pytest

from pipeline.classification.provider_error import ProviderError
from pipeline.classification.retry import parse_retry_after, retry_delay
from pipeline.workers.backoff import backoff_seconds


def test_backoff_grows_and_has_a_limit():
    assert all(0 <= backoff_seconds(1) <= 1 for _ in range(100))
    assert all(0 <= backoff_seconds(3) <= 4 for _ in range(100))
    assert all(0 <= backoff_seconds(5000) <= 30 for _ in range(100))


def test_rate_limit_waits_at_least_30_seconds():
    assert retry_delay(ProviderError("RATE_LIMITED", retryable=True), 1) >= 30
    assert retry_delay(ProviderError("RATE_LIMITED", retryable=True, retry_after=5), 1) >= 30
    assert retry_delay(ProviderError("RATE_LIMITED", retryable=True, retry_after=90), 1) >= 90


def test_other_errors_use_backoff_or_the_provider_time():
    assert 0 <= retry_delay(ProviderError("TIMEOUT", retryable=True), 2) <= 2
    busy = ProviderError("PROVIDER_UNAVAILABLE", retryable=True, retry_after=7)
    assert retry_delay(busy, 1) >= 7


def test_permanent_error_is_not_retried():
    assert retry_delay(ProviderError("AUTH_REJECTED", retryable=False), 1) is None


@pytest.mark.parametrize("value, expected", [
    (None, None), ("5", 5), ("-3", 0), ("nan", None), ("inf", None), ("soon", None), ("", None),
    ("999999", 86400)])
def test_parse_retry_after_seconds(value, expected):
    assert parse_retry_after(value) == expected


def test_parse_retry_after_date():
    future = datetime.now(UTC) + timedelta(seconds=60)
    assert 50 < parse_retry_after(format_datetime(future, usegmt=True)) < 61
    assert parse_retry_after("Wed, 21 Oct 2015 07:28:00 GMT") == 0

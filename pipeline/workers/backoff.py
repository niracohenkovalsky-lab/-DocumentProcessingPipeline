import random

MAX_BACKOFF_SECONDS = 30


def backoff_seconds(attempts: int) -> float:
    """0-1 s, 0-2 s, 0-4 s ... Random, so that many workers do not come back together."""
    return random.uniform(0, min(MAX_BACKOFF_SECONDS, 2 ** (attempts - 1)))

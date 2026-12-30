class ProviderError(Exception):
    """The only error a classifier raises on purpose. The worker decides what to do with it."""

    def __init__(self, code: str, *, retryable: bool, retry_after: float | None = None,
                 stop_worker: bool = False):
        super().__init__(code)
        self.code = code
        self.retryable = retryable
        self.retry_after = retry_after  # seconds the provider asked us to wait
        self.stop_worker = stop_worker  # wrong key or model: every other call would fail too

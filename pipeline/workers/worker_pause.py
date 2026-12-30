class WorkerPause(Exception):
    """The provider is busy. Take no new work for this many seconds."""

    def __init__(self, seconds: float):
        super().__init__(seconds)
        self.seconds = seconds

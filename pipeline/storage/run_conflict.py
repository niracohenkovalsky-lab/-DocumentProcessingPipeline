from uuid import UUID


class RunConflict(Exception):
    """The request does not match the current run. Carries the current run ID."""

    def __init__(self, code: str, current_run_id: UUID):
        super().__init__(code)
        self.code = code
        self.current_run_id = current_run_id

class FakeClassifier:
    """Raises the given exception, or calls the given function to get the answer."""

    model_name = "fake"

    def __init__(self, action):
        self.action = action

    def classify(self, token):
        if isinstance(self.action, Exception):
            raise self.action
        return self.action(token)

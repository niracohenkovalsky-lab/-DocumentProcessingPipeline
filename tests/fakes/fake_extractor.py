class FakeExtractor:
    def __init__(self, action):
        self.action = action

    def extract(self, text):
        if isinstance(self.action, Exception):
            raise self.action
        return self.action

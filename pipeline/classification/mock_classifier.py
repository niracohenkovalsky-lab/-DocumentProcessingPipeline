import json
import re
import time

from pipeline.domain.prediction import Prediction
from pipeline.domain.token_input import TokenInput


class MockClassifier:
    """Same input, same answer, no network. The last two options exist for the crash tests."""

    model_name = "mock-v1"

    CATEGORY_BY_HINT = {"PERSON": "PERSON", "ORG": "COMPANY", "GPE": "LOCATION",
                        "ADDRESS": "ADDRESS", "DATE": "DATE"}
    HUMAN_VERBS = "signed|said|joined|left|wrote|agreed|approved|asked|called|met"

    def __init__(self, delay_ms: int = 0, journal_path: str = "", block_at_call: int = 0):
        self._delay = delay_ms / 1000
        self._journal_path = journal_path
        self._block_at_call = block_at_call
        self._calls = 0

    def classify(self, token: TokenInput) -> Prediction:
        self._calls += 1
        time.sleep(self._delay)
        prediction = self._decide(token)
        if self._journal_path:
            with open(self._journal_path, "a", encoding="utf-8") as journal:
                line = {"call": self._calls, "token_id": str(token.token_id)}
                journal.write(json.dumps(line) + "\n")
        while self._calls == self._block_at_call:
            time.sleep(1)  # from outside: the model answered, but the answer is never saved
        return prediction

    def _decide(self, token: TokenInput) -> Prediction:
        acts_like_a_person = re.search(rf"\b{re.escape(token.text)} (?:{self.HUMAN_VERBS})\b",
                                       token.context)
        if token.entity_type == "GPE" and acts_like_a_person:
            return self._answer(token, "PERSON", 0.81, "A place name that acts like a person.")
        category = self.CATEGORY_BY_HINT.get(token.entity_type)
        if category is None:
            return self._answer(token, "UNKNOWN", 0.40, "The context does not show what this is.")
        return self._answer(token, category, 0.95, f"The hint {token.entity_type} fits the context.")

    @staticmethod
    def _answer(token: TokenInput, category: str, confidence: float, reasoning: str) -> Prediction:
        return Prediction(token_id=token.token_id, category=category, confidence=confidence,
                          reasoning=reasoning)

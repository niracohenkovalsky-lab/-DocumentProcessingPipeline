from typing import Protocol

from pipeline.domain.prediction import Prediction
from pipeline.domain.token_input import TokenInput


class Classifier(Protocol):
    model_name: str

    def classify(self, token: TokenInput) -> Prediction: ...

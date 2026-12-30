"""Turns the text answer of a model into a checked Prediction."""

import json

from pydantic import ValidationError

from pipeline.classification.provider_error import ProviderError
from pipeline.domain.prediction import Prediction
from pipeline.domain.token_input import TokenInput

MAX_REASONING = 300


def parse_prediction(raw: str, token: TokenInput) -> Prediction:
    """Check a model's JSON answer. Anything unexpected is an error, never UNKNOWN."""
    # `from None` below: the original error repeats the model's text, and that must not be logged.
    invalid = ProviderError("INVALID_OUTPUT", retryable=True)
    try:
        answer = json.loads(raw)
    except (ValueError, RecursionError):
        raise invalid from None
    if not isinstance(answer, dict):
        raise invalid
    if isinstance(answer.get("reasoning"), str):
        # PostgreSQL cannot store NUL. A long reason is cut, because asking again costs money.
        answer["reasoning"] = answer["reasoning"].replace("\x00", "")[:MAX_REASONING]
    try:
        prediction = Prediction.model_validate(answer)
    except ValidationError:
        raise invalid from None
    if prediction.token_id != token.token_id:
        raise invalid
    return prediction

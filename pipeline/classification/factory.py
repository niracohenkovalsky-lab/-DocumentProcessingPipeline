from pipeline.classification.classifier import Classifier
from pipeline.classification.mock_classifier import MockClassifier
from pipeline.config import Settings


def create_classifier(settings: Settings) -> Classifier:
    if settings.llm_provider == "mock":
        return MockClassifier(settings.mock_delay_ms, settings.mock_journal_path,
                              settings.mock_block_at_call)
    raise ValueError(f"LLM_PROVIDER={settings.llm_provider} is not available yet")

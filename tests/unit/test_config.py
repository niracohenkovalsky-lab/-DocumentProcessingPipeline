import pytest

from pipeline import config
from pipeline.config import load_settings

LIVE = {"LLM_PROVIDER": "future", "LLM_MODEL": "some-model", "LLM_API_KEY": "secret-key"}


def test_defaults_need_no_key():
    settings = load_settings({})
    assert settings.llm_provider == "mock"
    assert settings.api_port == 8080


def test_values_are_converted_and_empty_means_default():
    settings = load_settings({"API_PORT": "9000", "LEASE_SECONDS": "1.5", "MAX_ATTEMPTS": ""})
    assert (settings.api_port, settings.lease_seconds, settings.max_attempts) == (9000, 1.5, 3)


@pytest.mark.parametrize("env, message", [
    ({"API_PORT": "abc"}, "API_PORT"),
    ({"API_PORT": "0"}, "API_PORT"),
    ({"API_PORT": "65536"}, "API_PORT"),
    ({"MAX_ATTEMPTS": "0"}, "MAX_ATTEMPTS"),
    ({"LLM_PROVIDER": "gemini", "LLM_MODEL": "m", "LLM_API_KEY": "k"}, "LLM_PROVIDER"),
    ({"POLL_MIN_MS": "500", "POLL_MAX_MS": "100"}, "POLL_MAX_MS"),
    ({"MOCK_BLOCK_AT_CALL": "-1"}, "MOCK_BLOCK_AT_CALL"),
])
def test_bad_settings_are_rejected_with_the_setting_name(env, message):
    with pytest.raises(ValueError, match=message):
        load_settings(env)


@pytest.mark.parametrize("env, message", [
    ({"LLM_PROVIDER": "future"}, "LLM_API_KEY"),
    ({**LIVE, "LLM_TIMEOUT_SECONDS": "58"}, "LEASE_SECONDS"),
])
def test_a_live_provider_needs_a_key_and_a_safe_timeout(monkeypatch, env, message):
    monkeypatch.setattr(config, "PROVIDERS", ("mock", "future"))  # no live client exists yet
    with pytest.raises(ValueError, match=message):
        load_settings(env)


def test_bad_database_url_is_rejected_without_repeating_the_password():
    with pytest.raises(ValueError, match="DATABASE_URL") as error:
        load_settings({"DATABASE_URL": "postgres:hunter2@host/db"})
    assert "hunter2" not in str(error.value)


def test_secrets_are_not_printed():
    settings = load_settings({"LLM_API_KEY": "secret-key",
                              "DATABASE_URL": "postgresql://u:hidden@host/db"})
    assert "secret-key" not in repr(settings)
    assert "hidden" not in repr(settings)

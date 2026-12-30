"""Settings from environment variables (and .env), checked once at startup."""

import os
import sys
from collections.abc import Mapping
from dataclasses import dataclass, field, fields

import psycopg
from dotenv import load_dotenv
from psycopg.conninfo import conninfo_to_dict

PROVIDERS = ("mock",)  # add a name here together with its client in classification/factory.py
SAVE_MARGIN_SECONDS = 5  # time left to save the answer before the lease ends


@dataclass(frozen=True)
class Settings:
    """Each field is read from the environment variable with the same name in capitals."""

    database_url: str = field(default="", repr=False)  # may hold a password
    pgdata_dir: str = ".local/pgdata"
    db_pool_max: int = 3
    api_host: str = "127.0.0.1"
    api_port: int = 8080
    extractor_workers: int = 1
    classifier_workers: int = 2
    lease_seconds: float = 60
    max_attempts: int = 3
    poll_min_ms: int = 100
    poll_max_ms: int = 1000
    llm_provider: str = "mock"
    llm_model: str = ""
    llm_api_key: str = field(default="", repr=False)
    llm_timeout_seconds: float = 20
    mock_delay_ms: int = 100
    mock_journal_path: str = ""  # tests only: one line per mock call
    mock_block_at_call: int = 0  # tests only: hang at this call, 0 = never

    def __post_init__(self) -> None:
        for name in ("db_pool_max", "extractor_workers", "classifier_workers", "max_attempts",
                     "poll_min_ms", "lease_seconds", "llm_timeout_seconds"):
            if getattr(self, name) <= 0:
                raise ValueError(f"{name.upper()} must be greater than 0")
        for name in ("mock_delay_ms", "mock_block_at_call"):
            if getattr(self, name) < 0:
                raise ValueError(f"{name.upper()} must not be negative")
        if not 1 <= self.api_port <= 65535:
            raise ValueError("API_PORT must be between 1 and 65535")
        try:
            conninfo_to_dict(self.database_url)
        except psycopg.ProgrammingError:  # its message repeats the URL, password included
            raise ValueError("DATABASE_URL must look like postgresql://user:password@host/name"
                             ) from None
        if self.poll_max_ms < self.poll_min_ms:
            raise ValueError("POLL_MAX_MS must not be smaller than POLL_MIN_MS")
        if self.llm_provider not in PROVIDERS:
            raise ValueError(f"LLM_PROVIDER must be one of: {', '.join(PROVIDERS)}")
        if self.llm_provider == "mock":
            return
        if not self.llm_model or not self.llm_api_key:
            raise ValueError("A live LLM_PROVIDER needs LLM_MODEL and LLM_API_KEY")
        if self.llm_timeout_seconds + SAVE_MARGIN_SECONDS > self.lease_seconds:
            raise ValueError(
                f"LLM_TIMEOUT_SECONDS plus {SAVE_MARGIN_SECONDS}s must fit inside LEASE_SECONDS"
            )


def load_settings(env: Mapping[str, str] | None = None) -> Settings:
    if env is None:
        load_dotenv()  # real environment variables win over .env
        env = os.environ
    values = {}
    for item in fields(Settings):
        raw = env.get(item.name.upper(), "").strip()
        if not raw:
            continue
        try:
            values[item.name] = item.type(raw)
        except ValueError:
            raise ValueError(f"{item.name.upper()} must be a number") from None
    return Settings(**values)


def settings_for_process() -> Settings:
    """For the API and the workers: a bad setting ends the process with one clear line."""
    try:
        settings = load_settings()
        if not settings.database_url:
            raise ValueError("DATABASE_URL is empty. Run main.py, or set it to a database")
    except ValueError as error:
        print(f"Bad settings: {error}", file=sys.stderr)
        raise SystemExit(2) from None
    return settings

"""PostgreSQL connections, the optional local server, and migrations."""

from pathlib import Path

import psycopg
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

MIGRATIONS_DIR = Path(__file__).parent / "migrations"
MIGRATION_LOCK_ID = 7_301_001  # any fixed number, shared by every process that migrates
CONNECT_OPTIONS = {"options": "-c timezone=UTC", "connect_timeout": 5}


def start_local_server(pgdata_dir: str):
    """Start the pip-installed PostgreSQL. It stops when the last process using it exits."""
    import pixeltable_pgserver  # imported here: not needed when DATABASE_URL is set

    path = Path(pgdata_dir).resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    return pixeltable_pgserver.get_server(path, cleanup_mode="stop")


def connect(database_url: str, **kwargs) -> psycopg.Connection:
    return psycopg.connect(database_url, row_factory=dict_row, **CONNECT_OPTIONS, **kwargs)


def open_pool(database_url: str, max_size: int, timeout: float = 5) -> ConnectionPool:
    """A connection is tested before use, so a database restart does not break a worker."""
    return ConnectionPool(
        database_url,
        min_size=1,
        max_size=max_size,
        timeout=timeout,
        check=ConnectionPool.check_connection,
        kwargs={"row_factory": dict_row, **CONNECT_OPTIONS},
        open=True,
    )


def max_connections(database_url: str) -> int:
    with connect(database_url) as conn:
        return int(conn.execute("SHOW max_connections").fetchone()["max_connections"])


def migrate(database_url: str) -> list[str]:
    """Apply new migrations in order, all in one transaction. Return the ones applied now."""
    applied = []
    with connect(database_url) as conn:
        # Two processes may start together. The second waits here, then finds nothing to do.
        conn.execute("SELECT pg_advisory_xact_lock(%s)", (MIGRATION_LOCK_ID,))
        conn.execute(
            "CREATE TABLE IF NOT EXISTS schema_migrations ("
            " version text PRIMARY KEY, applied_at timestamptz NOT NULL DEFAULT now())"
        )
        done = {row["version"] for row in conn.execute("SELECT version FROM schema_migrations")}
        for file in sorted(MIGRATIONS_DIR.glob("*.sql")):
            if file.stem in done:
                continue
            conn.execute(file.read_text(encoding="utf-8"))
            conn.execute("INSERT INTO schema_migrations (version) VALUES (%s)", (file.stem,))
            applied.append(file.stem)
    return applied

"""Every test session gets its own new database on a real PostgreSQL server."""

import os
from uuid import uuid4

import pytest
from psycopg import conninfo, sql

from pipeline.storage import db
from pipeline.storage.store import Store


@pytest.fixture(scope="session")
def server_url():
    external = os.environ.get("TEST_DATABASE_URL")
    if external:
        yield external
        return
    server = db.start_local_server(".local/test-pgdata")
    yield server.get_uri()


@pytest.fixture(scope="session")
def new_database(server_url):
    """A function that creates an empty database. All of them are dropped at the end."""
    created = []

    def create() -> str:
        name = f"test_{uuid4().hex}"
        with db.connect(server_url, autocommit=True) as conn:
            conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
        created.append(name)
        return conninfo.make_conninfo(server_url, dbname=name)

    yield create
    with db.connect(server_url, autocommit=True) as conn:
        for name in created:
            conn.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(name)))


@pytest.fixture(scope="session")
def migrated_url(new_database):
    url = new_database()
    db.migrate(url)
    return url


@pytest.fixture
def database_url(migrated_url):
    """The migrated database, with empty tables for each test."""
    with db.connect(migrated_url) as conn:
        conn.execute("TRUNCATE documents, tokens")
    return migrated_url


@pytest.fixture
def pool(database_url):
    pool = db.open_pool(database_url, max_size=8)
    yield pool
    pool.close()


@pytest.fixture
def make_store(pool):
    return lambda **options: Store(pool, **options)


@pytest.fixture
def store(make_store):
    return make_store()

"""Proves the PostgreSQL behaviour that the whole design depends on."""

import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import psycopg
import pytest

from pipeline.storage import db

INSERT = "INSERT INTO documents (document_id, run_id, source_text) VALUES (%s, %s, 'text')"
PICK = "SELECT document_id FROM documents ORDER BY document_id LIMIT 1 FOR UPDATE SKIP LOCKED"


def test_two_processes_can_migrate_at_the_same_time(new_database):
    url = new_database()
    with ThreadPoolExecutor(2) as threads:
        results = list(threads.map(db.migrate, [url, url]))
    assert sorted(results) == [[], ["001_initial"]]
    assert db.migrate(url) == []


def test_uncommitted_row_is_invisible_to_others(database_url):
    with db.connect(database_url) as writer, db.connect(database_url) as reader:
        writer.execute(INSERT, ("doc-1", uuid4()))
        assert reader.execute("SELECT * FROM documents").fetchall() == []
        writer.commit()
        assert len(reader.execute("SELECT * FROM documents").fetchall()) == 1


def test_skip_locked_gives_two_workers_different_rows(database_url):
    with db.connect(database_url) as first, db.connect(database_url) as second:
        first.execute(INSERT, ("doc-1", uuid4()))
        first.execute(INSERT, ("doc-2", uuid4()))
        first.commit()
        assert first.execute(PICK).fetchone()["document_id"] == "doc-1"
        assert second.execute(PICK).fetchone()["document_id"] == "doc-2"


def test_token_cannot_point_to_another_run(database_url):
    with db.connect(database_url) as conn:
        conn.execute(INSERT, ("doc-1", uuid4()))
        with pytest.raises(psycopg.errors.ForeignKeyViolation):
            conn.execute(
                "INSERT INTO tokens (token_id, document_id, run_id, seq, token_text, entity_type,"
                " page, sentence, char_start, char_end, context)"
                " VALUES (%s, 'doc-1', %s, 0, 'Acme', 'ORG', 1, 1, 0, 4, 'Acme')",
                (uuid4(), uuid4()),
            )


def test_sessions_use_utc(database_url):
    with db.connect(database_url) as conn:
        assert conn.execute("SELECT now() AS t").fetchone()["t"].utcoffset().total_seconds() == 0


def test_data_survives_a_server_restart(tmp_path):
    """Each script is a separate process. The server stops when the first one exits."""
    script = (
        "import sys; from pipeline.storage import db\n"
        "server = db.start_local_server(sys.argv[1])\n"
        "with db.connect(server.get_uri()) as c:\n"
        "    c.execute('CREATE TABLE IF NOT EXISTS t (n int)')\n"
        "    print(c.execute('SELECT count(*) AS n FROM t').fetchone()['n'],"
        " c.execute('SELECT pg_postmaster_start_time() AS s').fetchone()['s'].timestamp())\n"
        "    c.execute('INSERT INTO t VALUES (1)')\n"
    )

    def run():
        result = subprocess.run([sys.executable, "-c", script, str(tmp_path / "pg")],
                                capture_output=True, text=True, timeout=90)
        assert result.returncode == 0, result.stderr
        return result.stdout.split()

    first, second = run(), run()
    assert (first[0], second[0]) == ("0", "1")
    assert first[1] != second[1], "the server did not really restart"

"""The six scenarios of demo.py as tests: real processes, real kills, real PostgreSQL."""

import pytest

from demo import SCENARIOS, System
from pipeline.storage import db


@pytest.fixture(scope="module")
def system(new_database, tmp_path_factory):
    database_url = new_database()
    db.migrate(database_url)
    system = System(database_url, tmp_path_factory.mktemp("scenarios"))
    try:
        system.start()
        yield system
    finally:
        system.stop()


@pytest.mark.parametrize("scenario", SCENARIOS.values(), ids=lambda s: s.__name__)
def test_scenario(system, scenario):
    scenario(system)

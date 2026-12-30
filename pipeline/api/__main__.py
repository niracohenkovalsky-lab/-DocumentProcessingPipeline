"""Run the API: python -m pipeline.api"""

import logging
import sys

import uvicorn

from pipeline.api.app import create_app
from pipeline.config import settings_for_process
from pipeline.storage import db
from pipeline.storage.store import Store


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    settings = settings_for_process()
    pool = db.open_pool(settings.database_url, settings.db_pool_max)
    try:
        uvicorn.run(create_app(Store(pool)), host=settings.api_host, port=settings.api_port)
    finally:
        pool.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())

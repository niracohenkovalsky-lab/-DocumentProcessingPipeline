"""What both workers share: polling, pausing, stopping, and waiting for the database."""

import logging
import random
import signal
import threading
import time
from collections.abc import Callable

import psycopg

from pipeline.config import Settings, settings_for_process
from pipeline.storage import db
from pipeline.storage.store import Store
from pipeline.workers.worker_pause import WorkerPause
from pipeline.workers.worker_stop import WorkerStop

log = logging.getLogger(__name__)


def retry_database(operation: Callable[[], bool], timeout: float) -> bool:
    """Repeat a save while the database is away, so an answer we already have is not lost.

    Safe to repeat: a save works only while the claim is still ours.
    """
    deadline = time.monotonic() + timeout
    delay = 0.1
    while True:
        try:
            return operation()
        except psycopg.OperationalError:
            if time.monotonic() + delay > deadline:
                raise
        time.sleep(delay)
        delay = min(delay * 2, 2)


def run_loop(step: Callable[[], bool], stop: threading.Event,
             poll_min: float, poll_max: float) -> int:
    """Call `step` until `stop` is set. Return the exit code of the process."""
    idle = poll_min
    while not stop.is_set():
        try:
            if step():
                idle = poll_min
                continue
        except WorkerPause as pause:
            log.warning("worker_paused seconds=%.0f", pause.seconds)
            _wait(stop, pause.seconds)
            continue
        except WorkerStop as error:
            log.error("worker_stopped code=%s fix the settings and start again", error)
            return 2
        except Exception as error:  # only the type: the message may hold document text
            log.error("step_failed error=%s", type(error).__name__)
        _wait(stop, idle * random.uniform(0.5, 1))
        idle = min(idle * 2, poll_max)
    return 0


def _wait(stop: threading.Event, seconds: float) -> None:
    """Short slices, because Windows does not wake a long wait when a signal arrives."""
    deadline = time.monotonic() + seconds
    while not stop.is_set() and (left := deadline - time.monotonic()) > 0:
        stop.wait(min(left, 1))


def run_worker(name: str, make_step: Callable[[Settings, Store], Callable[[], bool]]) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    settings = settings_for_process()
    stop = threading.Event()
    for signal_name in ("SIGINT", "SIGTERM", "SIGBREAK"):  # SIGBREAK exists only on Windows
        if hasattr(signal, signal_name):
            signal.signal(getattr(signal, signal_name), lambda *_: stop.set())
    pool = db.open_pool(settings.database_url, settings.db_pool_max)
    try:
        step = make_step(settings, Store(pool, settings.lease_seconds, settings.max_attempts))
        log.info("worker_started name=%s", name)
        code = run_loop(step, stop, settings.poll_min_ms / 1000, settings.poll_max_ms / 1000)
        log.info("worker_ended name=%s code=%s", name, code)
        return code
    finally:
        pool.close()

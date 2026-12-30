"""Start everything: PostgreSQL (if needed), the API and the workers. Ctrl+C stops it all."""

import os
import signal
import socket
import sys
import threading

import httpx
import psycopg

from pipeline.config import Settings, load_settings
from pipeline.processes import WINDOWS, start_process, stop_processes
from pipeline.storage import db


def say(message: str) -> None:
    print(message, flush=True)


def main() -> int:
    try:
        settings = load_settings()
    except ValueError as error:
        say(f"Bad settings: {error}")
        return 2
    stop = threading.Event()
    for name in ("SIGINT", "SIGTERM", "SIGBREAK"):  # SIGBREAK exists only on Windows
        if hasattr(signal, name):
            signal.signal(getattr(signal, name), lambda *_: stop.set())
    if not port_is_free(settings.api_host, settings.api_port):
        say(f"Cannot start: port {settings.api_port} is in use. Stop that program or set API_PORT.")
        return 1

    database_url = settings.database_url
    if not database_url:
        say(f"Starting PostgreSQL in {settings.pgdata_dir} ...")
        # This process owns the server. The package stops it when we exit.
        server = db.start_local_server(settings.pgdata_dir)
        database_url = server.get_uri()
        say(f"PostgreSQL is at {database_url}")  # local, and it has no password
    try:
        check_connection_budget(settings, database_url)
        db.migrate(database_url)
    except (psycopg.OperationalError, ValueError) as error:
        reason = error if isinstance(error, ValueError) else "the database cannot be reached"
        say(f"Cannot start: {reason}")
        return 1
    return run_children(settings, database_url, stop)


def port_is_free(host: str, port: int) -> bool:
    """Checked first. Otherwise another program on this port could answer "ready" for us."""
    with socket.socket() as probe:
        if not WINDOWS:  # a port closed a moment ago is fine to use again
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            probe.bind((host, port))
        except OSError:
            return False
    return True


def check_connection_budget(settings: Settings, database_url: str) -> None:
    processes = 1 + settings.extractor_workers + settings.classifier_workers
    needed, allowed = processes * settings.db_pool_max, db.max_connections(database_url)
    if needed > allowed - 5:  # leave a few for the operator
        raise ValueError(f"the settings need {needed} connections, PostgreSQL allows {allowed}")


def run_children(settings: Settings, database_url: str, stop: threading.Event) -> int:
    modules = (["pipeline.api"]
               + ["pipeline.extraction.worker"] * settings.extractor_workers
               + ["pipeline.classification.worker"] * settings.classifier_workers)
    env = os.environ | {"DATABASE_URL": database_url}
    running = [(module, start_process(module, env)) for module in modules]
    everyone = [process for _, process in running]
    host = "127.0.0.1" if settings.api_host == "0.0.0.0" else settings.api_host
    api_url = f"http://{host}:{settings.api_port}"
    ready = False
    try:
        while not stop.is_set():
            for item in running[:]:
                module, process = item
                if process.poll() is not None:
                    running.remove(item)
                    say(f"{module} (pid {process.pid}) ended with code {process.returncode}.")
                    if not ready:
                        say("Cannot start: a process ended too early. See its message above.")
                        return 1
                    say("The others continue. Run main.py again to replace it.")
            if not running:
                return 1
            if not ready and is_ready(api_url):
                ready = True
                for module, process in running:
                    say(f"  {module:<32} pid {process.pid}")
                say(f"Ready: {api_url}  (documentation: {api_url}/docs). Ctrl+C stops everything.")
            stop.wait(1 if ready else 0.2)
        say("Stopping ...")
        return 0
    finally:
        stop_processes(everyone, timeout=settings.llm_timeout_seconds + 5)


def is_ready(api_url: str) -> bool:
    try:
        # trust_env=False: a proxy from the environment cannot reach this local API.
        return httpx.get(f"{api_url}/health/ready", timeout=2, trust_env=False).status_code == 200
    except httpx.TransportError:
        return False


if __name__ == "__main__":
    sys.exit(main())

"""Start and stop the other processes. Used by main.py, demo.py and the crash tests."""

import os
import signal
import socket
import subprocess
import sys
import time
from collections.abc import Callable
from dataclasses import fields
from pathlib import Path

from pipeline.config import Settings

ROOT = Path(__file__).parent.parent
WINDOWS = sys.platform == "win32"


def start_process(module: str, env: dict[str, str],
                  log_path: Path | None = None) -> subprocess.Popen:
    """Run `python -m module`. Its own group means our Ctrl+C does not reach it directly."""
    group = ({"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if WINDOWS
             else {"start_new_session": True})
    command = [sys.executable, "-m", module]
    if log_path is None:
        return subprocess.Popen(command, cwd=ROOT, env=env, **group)
    with open(log_path, "ab") as output:
        return subprocess.Popen(command, cwd=ROOT, env=env, stdout=output,
                                stderr=subprocess.STDOUT, **group)


def stop_processes(processes: list[subprocess.Popen], timeout: float) -> list[int]:
    """Ask all to finish their current work, then kill those that are too slow."""
    polite = signal.CTRL_BREAK_EVENT if WINDOWS else signal.SIGTERM  # no SIGTERM on Windows
    for process in processes:
        try:
            process.send_signal(polite)  # does nothing if the process has already ended
        except OSError:
            process.kill()
    deadline = time.monotonic() + timeout
    for process in processes:
        try:
            process.wait(max(0, deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            process.kill()  # safe: unfinished work is claimed again when its lease ends
            process.wait()
    return [process.returncode for process in processes]


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def wait_until[T](check: Callable[[], T], timeout: float, what: str) -> T:
    """Return the first true result of `check`."""
    deadline = time.monotonic() + timeout
    while not (result := check()):
        if time.monotonic() > deadline:
            raise TimeoutError(f"waited {timeout} s for {what}")
        time.sleep(0.05)
    return result


def mock_env(database_url: str, **overrides) -> dict[str, str]:
    """Default settings and the mock model, whatever the developer's .env says."""
    defaults = {field.name.upper(): "" for field in fields(Settings)}  # empty = default
    return (os.environ | defaults | {"LLM_PROVIDER": "mock", "DATABASE_URL": database_url}
            | {name: str(value) for name, value in overrides.items()})

"""Lifecycle management for the local, record-only AI_HITL review UI."""
from __future__ import annotations

from pathlib import Path
from typing import Any
from urllib.request import urlopen
import json
import os
import socket
import subprocess
import sys
import time
import webbrowser

from .models import ExperimentError, now_utc

SERVICE_NAME = "fmexp-review-ui"
SERVICE_MODE = "record-only"
SERVICE_VERSION = "supervised-v1"
HEALTH_CONTRACT = {"service": SERVICE_NAME, "mode": SERVICE_MODE, "version": SERVICE_VERSION}
DEFAULT_PORTS = (8765, 8766, 8767)


class ReviewServiceError(ExperimentError):
    """The local review UI could not be reached or started safely."""


def review_url(port: int) -> str:
    return f"http://127.0.0.1:{port}/"


def _health(url: str, timeout_seconds: float = 0.3) -> dict[str, Any] | None:
    try:
        with urlopen(url + "api/health", timeout=timeout_seconds) as response:
            value = json.loads(response.read().decode("utf-8"))
    except Exception:
        return None
    return value if value == HEALTH_CONTRACT else None


def _port_is_occupied(port: int) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.1):
            return True
    except OSError:
        return False


def _append_lifecycle_log(root: Path, event: str, **payload: Any) -> None:
    path = root / ".work" / "review-ui-supervisor.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    record = {"at": now_utc(), "event": event, **payload}
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, sort_keys=True) + "\n")


def open_review_browser(url: str) -> None:
    if sys.platform == "darwin":
        opened = subprocess.run(["open", url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False).returncode == 0
    else:
        opened = webbrowser.open(url)
    if not opened:
        webbrowser.open(url)


def ensure_review_ui(
    root: Path,
    *,
    caller: str,
    open_browser: bool = False,
    ports: tuple[int, ...] = DEFAULT_PORTS,
    startup_timeout_seconds: float = 3.0,
) -> dict[str, Any]:
    """Return a healthy review UI or start a current-version loopback instance.

    A listener with a different health contract is treated as occupied and is never
    reused. This prevents a supervisor from routing decisions to stale UI code.
    """
    root = root.resolve()
    for port in ports:
        url = review_url(port)
        if _health(url):
            return {"url": url, "port": port, "started": False, "health": HEALTH_CONTRACT}

    occupied_ports: list[int] = []
    failures: list[str] = []
    for port in ports:
        if _port_is_occupied(port):
            occupied_ports.append(port)
            continue
        url = review_url(port)
        env = os.environ.copy()
        source_path = str(root / "src")
        env["PYTHONPATH"] = source_path + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
        log_path = root / ".work" / "review-ui.log"
        log_path.parent.mkdir(parents=True, exist_ok=True)
        with log_path.open("ab") as log:
            process = subprocess.Popen(
                [sys.executable, "-m", "experiment.review_ui", "--root", str(root), "--port", str(port), "--no-browser"],
                cwd=root,
                env=env,
                stdout=log,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
        deadline = time.monotonic() + startup_timeout_seconds
        while time.monotonic() < deadline:
            if _health(url):
                result = {"url": url, "port": port, "pid": process.pid, "started": True, "health": HEALTH_CONTRACT}
                _append_lifecycle_log(root, "review_ui_started", caller=caller, **result)
                if open_browser:
                    open_review_browser(url)
                return result
            if process.poll() is not None:
                failures.append(f"port {port}: process exited with code {process.returncode}")
                break
            time.sleep(0.1)
        else:
            failures.append(f"port {port}: health contract did not become ready within {startup_timeout_seconds:.1f}s")
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=1)
            except subprocess.TimeoutExpired:
                process.kill()

    details = {"caller": caller, "occupied_ports": occupied_ports, "failures": failures}
    _append_lifecycle_log(root, "review_ui_unavailable", **details)
    raise ReviewServiceError(f"Could not start the current record-only review UI: {details}")

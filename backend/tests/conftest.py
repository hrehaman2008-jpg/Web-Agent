"""Shared fixtures for backend tests.

The integration fixture launches a real Uvicorn server with Playwright Chromium and the
deterministic DemoTestPlanner. It does NOT use a real AI provider.
"""
from __future__ import annotations

import os
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Iterator

import httpx
import pytest

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


@pytest.fixture(scope="session")
def server() -> Iterator[dict[str, Any]]:
    port = _free_port()
    base = f"http://127.0.0.1:{port}"
    ws_base = f"ws://127.0.0.1:{port}"
    log_path = Path(tempfile.gettempdir()) / f"web-agent-pytest-{port}.log"
    env = os.environ.copy()
    env.update(
        {
            "AI_PROVIDER": "test",
            "APP_HOST": "127.0.0.1",
            "APP_PORT": str(port),
            "CONTROLLED_ORIGINS": f"http://127.0.0.1:{port}/demo,http://localhost:{port}/demo",
            "FRONTEND_ORIGINS": "http://127.0.0.1:5173,http://localhost:5173",
            "FRAME_FPS_ACTIVE": "12",
            "FRAME_FPS_IDLE": "2",
            "PYTHONPATH": str(BACKEND_ROOT),
            "PYTHONUNBUFFERED": "1",
        }
    )
    log_file = log_path.open("wb")
    proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "app.main:app",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--log-level",
            "info",
        ],
        cwd=str(BACKEND_ROOT),
        env=env,
        stdout=log_file,
        stderr=subprocess.STDOUT,
    )
    ready = False
    deadline = time.monotonic() + 60.0
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            break
        try:
            response = httpx.get(base + "/api/health", timeout=1.0)
            if response.status_code == 200:
                ready = True
                break
        except httpx.HTTPError:
            pass
        time.sleep(0.25)
    if not ready:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
        log_file.close()
        log_text = log_path.read_text(encoding="utf-8", errors="replace")[-4000:]
        pytest.fail(f"Backend test server did not become ready.\nLog:\n{log_text}")
    try:
        yield {
            "base": base,
            "ws": ws_base,
            "port": port,
            "process": proc,
            "log_path": log_path,
        }
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)
        log_file.close()

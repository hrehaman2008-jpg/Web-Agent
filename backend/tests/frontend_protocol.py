"""Helper to execute the real frontend TypeScript protocol parser against backend events."""
from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

BACKEND_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = BACKEND_ROOT.parent
RUNNER = Path(__file__).resolve().parent / "frontend_protocol_runner.mjs"


def run_frontend_reducer(task_id: str, messages: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Return frontend parser/reducer statistics, or None if Node or the frontend branch is unavailable."""
    node = shutil.which("node")
    if not node:
        return None
    source = subprocess.run(
        ["git", "show", "origin/feature/live-observe-frontend:src/live-protocol.ts"],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=20,
    )
    if source.returncode != 0 or not source.stdout.strip():
        return None
    with tempfile.TemporaryDirectory(prefix="web-agent-protocol-") as temp_dir:
        protocol = Path(temp_dir) / "live-protocol.ts"
        protocol.write_text(source.stdout, encoding="utf-8")
        events = Path(temp_dir) / "events.json"
        events.write_text(json.dumps({"taskId": task_id, "messages": messages}), encoding="utf-8")
        completed = subprocess.run(
            [node, str(RUNNER), str(protocol), str(events)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,
        )
        if completed.returncode != 0:
            raise AssertionError(
                "Frontend live-protocol.ts rejected captured backend events "
                f"(exit {completed.returncode}).\nstdout: {completed.stdout}\nstderr: {completed.stderr}"
            )
        lines = [line for line in completed.stdout.splitlines() if line.strip()]
        return json.loads(lines[-1])

"""Helper to execute the real checkpoint frontend TypeScript protocol against backend events."""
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
FRONTEND_BRANCH = "origin/checkpoint/live-observe-redesign"


def run_frontend_reducer(task_id: str, messages: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Return frontend parser/reducer statistics, or None if Node or the frontend branch is unavailable."""
    node = shutil.which("node")
    if not node:
        return None
    sources: dict[str, str] = {}
    for name in ("live-protocol.ts", "browser-stream.ts"):
        result = subprocess.run(
            ["git", "show", f"{FRONTEND_BRANCH}:src/{name}"],
            cwd=str(REPO_ROOT), capture_output=True, text=True, encoding="utf-8", timeout=20,
        )
        if result.returncode != 0 or not result.stdout.strip():
            return None
        sources[name] = result.stdout
    with tempfile.TemporaryDirectory(prefix="web-agent-protocol-") as temp_dir:
        for name, source in sources.items():
            if name == "browser-stream.ts":
                source = source.replace("from './live-protocol'", "from './live-protocol.ts'")
            (Path(temp_dir) / name).write_text(source, encoding="utf-8")
        events = Path(temp_dir) / "events.json"
        events.write_text(json.dumps({"taskId": task_id, "messages": messages}), encoding="utf-8")
        completed = subprocess.run(
            [node, str(RUNNER), str(Path(temp_dir) / "live-protocol.ts"), str(Path(temp_dir) / "browser-stream.ts"), str(events)],
            capture_output=True, text=True, encoding="utf-8", timeout=30,
        )
        if completed.returncode != 0:
            raise AssertionError(
                "Frontend checkpoint live-protocol.ts/browser-stream.ts rejected captured backend events "
                f"(exit {completed.returncode}).\nstdout: {completed.stdout}\nstderr: {completed.stderr}"
            )
        lines = [line for line in completed.stdout.splitlines() if line.strip()]
        return json.loads(lines[-1])

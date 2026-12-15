"""End-to-end tests against a real Uvicorn server, real Playwright Chromium and WebSockets.

These tests use Settings(ai_provider="test"), which selects the deterministic DemoTestPlanner.
That planner is a test double for the controlled demo portal, not an autonomous AI planner.
"""
from __future__ import annotations

import asyncio
import base64
import json
import re
import statistics
import sys
import time
from pathlib import Path
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta, timezone
from typing import Any, AsyncIterator, Callable

import httpx
import pytest
import websockets

sys.path.insert(0, str(Path(__file__).resolve().parent))
from frontend_protocol import run_frontend_reducer

SCENARIO_A = "Find the earliest available computer science advising appointment next week."
SCENARIO_B = "Find an available academic advising appointment in the afternoon and prepare the booking."
SCENARIO_F = "Find the earliest available career development appointment next week."

MESSAGE_TYPES = {
    "task.status",
    "action.proposed",
    "action.started",
    "action.completed",
    "action.failed",
    "browser.frame",
    "browser.pointer",
    "browser.view",
    "safety.alert",
    "approval.required",
    "approval.resolved",
    "task.result",
    "task.error",
}
STATUSES = {"queued", "running", "paused", "awaiting_approval", "stopping", "stopped", "completed", "failed"}
SAFETY_CATEGORIES = {"blocked", "attention_required", "approval_required", "failed", "informational", "allowed"}


def next_week_monday_text() -> str:
    today = date.today()
    days = 7 - today.weekday()
    return (today + timedelta(days=days)).strftime("%A %d %B %Y")


def validate_envelope(message: dict[str, Any], task_id: str) -> None:
    assert set(message) == {"version", "taskId", "sequence", "timestamp", "type", "payload"}
    assert message["version"] == 1
    assert message["taskId"] == task_id
    assert isinstance(message["sequence"], int) and message["sequence"] >= 0
    assert isinstance(message["timestamp"], str)
    parsed = datetime.fromisoformat(message["timestamp"].replace("Z", "+00:00"))
    assert parsed.tzinfo is not None
    assert message["type"] in MESSAGE_TYPES
    assert isinstance(message["payload"], dict)
    payload = message["payload"]
    if message["type"] == "task.status":
        assert payload.get("status") in STATUSES
    elif message["type"] in {"action.proposed", "action.started", "action.completed", "action.failed"}:
        for key in ("actionId", "parentActionId", "operation", "label", "description", "url", "result"):
            assert key in payload, f"Missing action field {key}"
        assert isinstance(payload["label"], str) and payload["label"]
        assert isinstance(payload["operation"], str) and payload["operation"]
    elif message["type"] == "safety.alert":
        assert payload.get("category") in SAFETY_CATEGORIES
        assert payload.get("description") and payload.get("label")
    elif message["type"] == "approval.required":
        for key in (
            "approvalId",
            "actionId",
            "operation",
            "description",
            "destination",
            "url",
            "risk",
            "reason",
            "dataSummary",
            "consequence",
            "label",
        ):
            assert payload.get(key), f"Missing approval.required field {key}"
    elif message["type"] == "approval.resolved":
        assert payload.get("approvalId")
        assert payload.get("status") in {"Approved", "Rejected", "Expired", "Cancelled", "Invalid"}
    elif message["type"] == "browser.frame":
        for key in ("image", "mimeType", "width", "height", "url", "title", "target"):
            assert key in payload
        for key in ("viewportId", "tabId", "activeTabId", "tabs", "loading", "capturedAt", "transport"):
            assert key in payload, f"Missing frame telemetry field {key}"
        assert payload["viewportId"] and payload["tabId"] and payload["activeTabId"]
        assert payload["transport"] in {"screenshots", "screencast"}
        assert isinstance(payload["loading"], bool)
        assert isinstance(payload["tabs"], list) and payload["tabs"]
        for tab in payload["tabs"]:
            assert set(tab) == {"id", "title", "url"} and tab["id"]
        parsed_at = datetime.fromisoformat(str(payload["capturedAt"]).replace("Z", "+00:00"))
        assert parsed_at.tzinfo is not None
    elif message["type"] == "browser.pointer":
        for key in ("viewportId", "tabId", "x", "y", "visible", "phase", "timestamp"):
            assert key in payload, f"Missing browser.pointer field {key}"
        assert payload["viewportId"] and payload["tabId"]
        assert isinstance(payload["visible"], bool)
        assert payload["phase"] in {"move", "down", "up", "click"}
        assert isinstance(payload["x"], (int, float)) and isinstance(payload["y"], (int, float))
        if payload["visible"]:
            assert payload["x"] >= 0 and payload["y"] >= 0
        parsed_pointer = datetime.fromisoformat(str(payload["timestamp"]).replace("Z", "+00:00"))
        assert parsed_pointer.tzinfo is not None
    elif message["type"] == "browser.view":
        for key in ("viewportId", "tabId", "activeTabId", "title", "url", "tabs", "loading"):
            assert key in payload, f"Missing browser.view field {key}"
        assert payload["viewportId"] and payload["tabId"] and payload["activeTabId"]
        assert isinstance(payload["loading"], bool)
        assert isinstance(payload["tabs"], list) and payload["tabs"]
        for tab in payload["tabs"]:
            assert set(tab) == {"id", "title", "url"} and tab["id"]
    elif message["type"] == "task.error":
        assert payload.get("message") or payload.get("description")
    elif message["type"] == "task.result":
        assert payload.get("status") in STATUSES
        assert "result" in payload and "verified" in payload


class Live:
    def __init__(self, socket: Any, task_id: str) -> None:
        self.socket = socket
        self.task_id = task_id
        self.last_sequence: int | None = None
        self.messages: list[dict[str, Any]] = []
        self.frame_times: list[float] = []

    @classmethod
    @asynccontextmanager
    async def open(cls, ws_base: str, task_id: str) -> AsyncIterator["Live"]:
        socket = await websockets.connect(
            f"{ws_base}/ws/tasks/{task_id}", max_size=12_000_000, open_timeout=10
        )
        live = cls(socket, task_id)
        try:
            yield live
        finally:
            await socket.close()

    async def next(self, timeout: float = 45.0) -> dict[str, Any]:
        raw = await asyncio.wait_for(self.socket.recv(), timeout=timeout)
        message = json.loads(raw)
        validate_envelope(message, self.task_id)
        if self.last_sequence is not None:
            assert message["sequence"] > self.last_sequence, "WebSocket sequences must be strictly increasing"
        self.last_sequence = message["sequence"]
        self.messages.append(message)
        if message["type"] == "browser.frame":
            self.frame_times.append(time.monotonic())
        return message

    async def until(self, predicate: Callable[[dict[str, Any]], bool], timeout: float = 90.0) -> dict[str, Any]:
        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise AssertionError("Timed out waiting for a WebSocket event")
            message = await self.next(timeout=remaining)
            if predicate(message):
                return message

    async def send(self, payload: dict[str, Any]) -> None:
        await self.socket.send(json.dumps(payload))

    async def quiet(self, seconds: float = 0.6) -> list[dict[str, Any]]:
        """Read messages that arrive within a short quiet window, then stop."""
        received: list[dict[str, Any]] = []
        deadline = time.monotonic() + seconds
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            try:
                received.append(await self.next(timeout=remaining))
            except asyncio.TimeoutError:
                break
        return received


async def create_task(base: str, instruction: str, start_url: str | None = None) -> str:
    async with httpx.AsyncClient(timeout=15.0) as client:
        body: dict[str, Any] = {"instruction": instruction}
        if start_url is not None:
            body["startUrl"] = start_url
        response = await client.post(base + "/api/tasks", json=body)
    assert response.status_code == 200, response.text
    data = response.json()
    assert set(data) == {"taskId", "status"}
    assert data["taskId"].startswith("task-")
    assert data["status"] == "queued"
    return str(data["taskId"])


async def get_snapshot(base: str, task_id: str) -> dict[str, Any]:
    async with httpx.AsyncClient(timeout=10.0) as client:
        response = await client.get(f"{base}/api/tasks/{task_id}")
    assert response.status_code == 200
    return response.json()


async def reset_demo(base: str) -> None:
    async with httpx.AsyncClient(timeout=10.0) as client:
        response = await client.post(base + "/demo/__test__/reset")
    assert response.status_code == 200


async def demo_state(base: str) -> dict[str, Any]:
    async with httpx.AsyncClient(timeout=10.0) as client:
        response = await client.get(base + "/demo/__test__/state")
    assert response.status_code == 200
    return response.json()


@pytest.fixture
def clean_demo(server: dict[str, Any]) -> None:
    response = httpx.post(server["base"] + "/demo/__test__/reset", timeout=10.0)
    response.raise_for_status()


@pytest.mark.asyncio
async def test_health_endpoint_reports_real_readiness(server: dict[str, Any]) -> None:
    async with httpx.AsyncClient(timeout=10.0) as client:
        response = await client.get(server["base"] + "/api/health")
    assert response.status_code == 200
    health = response.json()
    assert health["status"] == "ok"
    assert health["browser"]["available"] is True
    assert health["browser"]["engine"] == "playwright-chromium"
    assert health["browser"]["version"]
    assert health["browser"]["isolatedContexts"] is True
    ai = health["ai"]
    assert ai["provider"] == "test"
    assert ai["configured"] is True
    assert ai["autonomousPlanning"] is False
    assert ai["testPlannerActive"] is True
    assert "not autonomous AI" in (ai["reason"] or "")
    assert health["demo"]["url"] == f"http://127.0.0.1:{server['port']}/demo"
    assert health["streaming"]["frameMimeType"] == "image/jpeg"
    assert health["streaming"]["base64"] is True
    assert health["security"]["loopbackOnly"] is True
    assert f"http://127.0.0.1:{server['port']}/demo" in health["security"]["controlledDestinations"]


@pytest.mark.asyncio
async def test_task_creation_validation(server: dict[str, Any]) -> None:
    base = server["base"]
    async with httpx.AsyncClient(timeout=10.0) as client:
        blank = await client.post(base + "/api/tasks", json={"instruction": "   "})
        assert blank.status_code == 422
        missing = await client.post(base + "/api/tasks", json={})
        assert missing.status_code == 422
        blocked = await client.post(
            base + "/api/tasks",
            json={"instruction": "Read health", "startUrl": f"http://127.0.0.1:{server['port']}/api/health"},
        )
        assert blocked.status_code == 400
        assert "not allowed" in blocked.json()["detail"].lower()
        outside = await client.post(
            base + "/api/tasks",
            json={"instruction": "Go outside", "startUrl": "http://169.254.169.254/latest/meta-data/"},
        )
        assert outside.status_code == 400
        missing_task = await client.get(base + "/api/tasks/task-does-not-exist")
        assert missing_task.status_code == 404
        task_id = await create_task(base, SCENARIO_A)
        snapshot = await get_snapshot(base, task_id)
        assert snapshot["taskId"] == task_id
        assert snapshot["instruction"] == SCENARIO_A
        assert snapshot["status"] in STATUSES
        assert "events" in snapshot
        # Stop the throwaway validation task promptly and confirm it reaches a terminal state.
        async with Live.open(server["ws"], task_id) as live:
            await live.send({"type": "command.stop"})
            final = await live.until(lambda m: m["type"] == "task.result", timeout=30)
            assert final["payload"]["status"] == "stopped"


@pytest.mark.asyncio
async def test_invalid_websocket_command_is_rejected_without_changing_task(server: dict[str, Any]) -> None:
    base = server["base"]
    task_id = await create_task(base, SCENARIO_A)
    async with Live.open(server["ws"], task_id) as live:
        await live.send({"type": "command.approve"})
        alert = await live.until(lambda m: m["type"] == "safety.alert", timeout=15)
        assert alert["payload"]["code"] == "invalid_command"
        assert "approvalId" in alert["payload"]["description"]
        await live.send({"type": "command.stop"})
        final = await live.until(lambda m: m["type"] == "task.result", timeout=30)
        assert final["payload"]["status"] == "stopped"


@pytest.mark.asyncio
@pytest.mark.usefixtures("clean_demo")
async def test_scenario_a_information_retrieval_with_real_browser_and_frames(server: dict[str, Any]) -> None:
    base = server["base"]
    task_id = await create_task(base, SCENARIO_A)
    async with Live.open(server["ws"], task_id) as live:
        result_event = await live.until(lambda m: m["type"] == "task.result", timeout=100)
    messages = live.messages
    sequences = [m["sequence"] for m in messages]
    assert sequences == sorted(set(sequences)), "Sequences must be strictly increasing and unique"

    # Status transitions include queued, running and completed.
    statuses = [m["payload"]["status"] for m in messages if m["type"] == "task.status"]
    assert statuses[0] == "queued"
    assert "running" in statuses
    assert statuses[-1] == "completed"
    assert "awaiting_approval" not in statuses

    # Every browser action is proposed, started and completed in order.
    action_events: dict[str, dict[str, dict[str, Any]]] = {}
    for message in messages:
        if message["type"] in {"action.proposed", "action.started", "action.completed", "action.failed"}:
            payload = message["payload"]
            action_events.setdefault(payload["actionId"], {})[message["type"]] = message
    assert len(action_events) >= 6
    for action_id, events in action_events.items():
        assert "action.proposed" in events, action_id
        proposed = events["action.proposed"]["sequence"]
        if "action.started" in events:
            assert events["action.started"]["sequence"] > proposed
            if "action.completed" in events:
                assert events["action.completed"]["sequence"] > events["action.started"]["sequence"]
        assert "action.failed" not in events, f"Unexpected failed action in Scenario A: {action_id}"

    operations = {
        m["payload"]["operation"]
        for m in messages
        if m["type"] == "action.started"
    }
    assert {"click", "fill", "select", "finish"}.issubset(operations), operations
    for message in messages:
        if message["type"] == "action.proposed" and message["payload"]["operation"] in {"click", "fill", "select"}:
            assert message["payload"]["targetId"], "Semantic actions must target an observed element ID"
            assert message["payload"].get("target"), "Target bounding box should be emitted when available"

    # Real JPEG screenshots with valid base64, dimensions and target rectangles.
    frames = [m for m in messages if m["type"] == "browser.frame"]
    assert len(frames) >= 5, f"Expected live frames, got {len(frames)}"
    target_frames = 0
    real_frames = []
    titled_frames = 0
    for frame in frames:
        payload = frame["payload"]
        assert payload["mimeType"] == "image/jpeg"
        assert payload["width"] == 1280 and payload["height"] == 720
        assert payload["url"].startswith(base + "/demo")
        assert payload["transport"] == "screenshots"
        assert payload["loading"] is False or payload["loading"] is True
        if payload.get("unavailable"):
            assert payload["image"] is None and payload.get("reason")
            continue
        real_frames.append(frame)
        if payload["title"]:
            titled_frames += 1
        assert isinstance(payload["image"], str) and 1000 < len(payload["image"]) < 11_500_000
        raw = base64.b64decode(payload["image"], validate=True)
        assert raw[:3] == b"\xff\xd8\xff", "Frame is not a real JPEG"
        if payload["target"] is not None:
            target_frames += 1
            for key in ("x", "y", "width", "height"):
                assert isinstance(payload["target"][key], (int, float))
            assert payload["target"]["width"] > 0 and payload["target"]["height"] > 0
    assert len(real_frames) >= 5, "Expected live JPEG frames"
    assert titled_frames >= 3, "Expected frames with the real page title"
    assert target_frames >= 1, "At least one frame must carry a real target bounding box"

    # Bounded stream: a short task must not produce hundreds of frames.
    assert len(frames) < 400

    # Active streaming should run near the configured 10-15 FPS target.
    gaps = [later - earlier for earlier, later in zip(live.frame_times, live.frame_times[1:])]
    assert len(gaps) >= 20, "Expected continuous frames during the active task"
    fps = (len(live.frame_times) - 1) / (live.frame_times[-1] - live.frame_times[0])
    median_gap = statistics.median(gaps)
    print(f"SCENARIO_A_STREAM_FPS={fps:.2f} FRAMES={len(frames)} MEDIAN_GAP_MS={median_gap * 1000:.1f}")
    assert 8.0 <= fps <= 16.0, f"Unexpected active stream rate: {fps:.2f} FPS"
    assert median_gap <= 0.16, f"Frame gaps are too unstable: {median_gap * 1000:.1f} ms"

    # Real pointer telemetry from Playwright mouse movement.
    pointers = [m for m in messages if m["type"] == "browser.pointer"]
    assert len(pointers) >= 10, "Expected observable pointer movement telemetry"
    phases = {m["payload"]["phase"] for m in pointers}
    assert {"move", "down", "up", "click"}.issubset(phases), phases
    assert all(m["payload"]["visible"] is True for m in pointers)
    assert all(0 <= m["payload"]["x"] < 1280 and 0 <= m["payload"]["y"] < 720 for m in pointers)
    move_points = {(m["payload"]["x"], m["payload"]["y"]) for m in pointers if m["payload"]["phase"] == "move"}
    assert len(move_points) >= 6, "Pointer movement should have multiple intermediate positions"
    surfaces = {(f["payload"]["viewportId"], f["payload"]["tabId"]) for f in frames}
    assert all((m["payload"]["viewportId"], m["payload"]["tabId"]) in surfaces for m in pointers)

    # Real browser.view events with active tab, URL, title and loading state.
    views = [m for m in messages if m["type"] == "browser.view"]
    assert len(views) >= 2
    assert all(isinstance(m["payload"]["loading"], bool) for m in views)
    assert all(m["payload"]["tabs"][0]["id"] == m["payload"]["activeTabId"] for m in views)
    final_view = views[-1]["payload"]
    assert final_view["url"] == base + "/demo/appointments/APT-CS-101"
    assert final_view["title"].startswith("Computer Science Advising: Course planning")
    assert final_view["loading"] is False
    assert final_view["tabs"][0]["url"] == final_view["url"]

    # Progressive typing: at least one fill takes multiple steps and frames are captured during it.
    fill_starts: dict[str, dict[str, Any]] = {}
    fill_ends: dict[str, dict[str, Any]] = {}
    for m in messages:
        if m["type"] == "action.started" and m["payload"]["operation"] == "fill":
            fill_starts[m["payload"]["actionId"]] = m
        if m["type"] == "action.completed" and m["payload"]["operation"] == "fill":
            fill_ends[m["payload"]["actionId"]] = m
    progressive = False
    for action_id, started in fill_starts.items():
        ended = fill_ends.get(action_id)
        if ended is None:
            continue
        elapsed = (
            datetime.fromisoformat(ended["timestamp"].replace("Z", "+00:00"))
            - datetime.fromisoformat(started["timestamp"].replace("Z", "+00:00"))
        ).total_seconds()
        has_frame = any(started["sequence"] < f["sequence"] < ended["sequence"] for f in frames)
        if elapsed >= 0.12 and has_frame:
            progressive = True
    assert progressive, "Expected a progressive typing action with frames captured during typing"

    result = result_event["payload"]
    assert result["status"] == "completed"
    assert result["verified"] is True
    assert result["verificationStatus"] == "verified"
    assert "Computer Science Advising: Course planning" in result["result"]
    assert next_week_monday_text() in result["result"]
    assert "09:00" in result["result"]
    assert result["evidence"] and all(item.get("found") for item in result["evidence"])
    assert any("APT-CS-101" in url for url in result.get("visitedUrls", []))

    snapshot = await get_snapshot(base, task_id)
    assert snapshot["status"] == "completed"
    assert snapshot["currentUrl"] == base + "/demo/appointments/APT-CS-101"
    assert snapshot["pageTitle"].startswith("Computer Science Advising: Course planning")
    assert snapshot["pendingApproval"] is None
    assert snapshot["result"]["verified"] is True

    # Run the actual frontend TypeScript protocol parser/reducer against the captured stream.
    frontend = run_frontend_reducer(task_id, messages)
    assert frontend is not None, "Node.js and the frontend branch must be available for protocol validation"
    assert frontend["frames"] >= 5 and frontend["frames"] == len(real_frames)
    assert frontend["actions"] >= 6
    assert frontend["taskStatus"] == frontend["finalStatus"] == "completed"
    assert frontend["cursor"] == messages[-1]["sequence"]
    assert "Computer Science Advising: Course planning" in frontend["result"]
    assert frontend["approvalsRequired"] == 0
    assert frontend["pointerEvents"] == len(pointers)
    assert {"move", "down", "up", "click"}.issubset(set(frontend["pointerPhases"]))
    assert frontend["viewEvents"] >= 2 and frontend["loadingSeen"] is True
    assert frontend["lastView"]["url"] == final_view["url"]
    assert frontend["lastView"]["tabs"][0]["id"] == frontend["lastView"]["activeTabId"]


@pytest.mark.asyncio
@pytest.mark.usefixtures("clean_demo")
async def test_scenario_b_multistep_booking_requires_approval_and_verifies(server: dict[str, Any]) -> None:
    base = server["base"]
    task_id = await create_task(base, SCENARIO_B)
    async with Live.open(server["ws"], task_id) as live:
        approval = await live.until(lambda m: m["type"] == "approval.required", timeout=80)
        payload = approval["payload"]
        approval_id = payload["approvalId"]
        approval_action_id = payload["actionId"]
        assert approval_id
        assert payload["operation"] == "click"
        assert payload["destination"].endswith("/demo/book/APT-AA-202/confirm")
        assert payload["url"] == payload["destination"]
        assert payload["risk"] == "personal_data_submission"
        assert "Full name" in payload["dataSummary"] and "Student email" in payload["dataSummary"]
        assert "Student ID" in payload["dataSummary"]
        assert payload["consequence"]
        assert payload["reason"]
        assert payload["label"].startswith("Approval required:")

        # The action must be suspended and nothing may be submitted before approval.
        state_before = await demo_state(base)
        assert state_before["bookings"] == []
        snapshot_before = await get_snapshot(base, task_id)
        assert snapshot_before["status"] == "awaiting_approval"
        assert snapshot_before["pendingApproval"]["approvalId"] == approval_id
        assert not any(
            m["type"] == "action.started" and m["payload"]["actionId"] == approval_action_id
            for m in live.messages
        )

        await live.send({"type": "command.approve", "approvalId": approval_id})
        resolved = await live.until(lambda m: m["type"] == "approval.resolved", timeout=15)
        assert resolved["payload"]["approvalId"] == approval_id
        assert resolved["payload"]["status"] == "Approved"
        final_event = await live.until(lambda m: m["type"] == "task.result", timeout=60)

    messages = live.messages
    approval_index = next(i for i, m in enumerate(messages) if m["type"] == "approval.resolved")
    resolved_sequence = messages[approval_index]["sequence"]
    started_after_approval = [
        m
        for m in messages
        if m["type"] == "action.started"
        and m["payload"]["actionId"] == approval_action_id
        and m["sequence"] > resolved_sequence
    ]
    assert len(started_after_approval) == 1, "The approved action must start exactly once after approval"
    assert not any(
        m["type"] == "action.started"
        and m["payload"]["actionId"] == approval_action_id
        and m["sequence"] < approval["sequence"]
        for m in messages
    )
    # A real scroll action was needed to reach the review and confirmation controls.
    assert any(
        m["type"] == "action.completed" and m["payload"]["operation"] == "scroll" for m in messages
    )

    result = final_event["payload"]
    assert result["status"] == "completed" and result["verified"] is True
    reference_match = re.search(r"NBU-[A-Z0-9]{4,}", result["result"])
    assert reference_match, result["result"]
    reference = reference_match.group(0)
    state_after = await demo_state(base)
    assert len(state_after["bookings"]) == 1
    assert state_after["bookings"][0]["reference"] == reference
    assert state_after["bookings"][0]["appointmentId"] == "APT-AA-202"
    assert "APT-AA-202" not in state_after["availableIds"]
    assert any(
        item.get("phrase") == reference and item.get("found") for item in result["evidence"]
    )
    snapshot = await get_snapshot(base, task_id)
    assert snapshot["status"] == "completed"
    assert reference in snapshot["currentUrl"]

    # Run the actual frontend TypeScript protocol parser/reducer on the approval stream too.
    frontend = run_frontend_reducer(task_id, messages)
    assert frontend is not None, "Node.js and the frontend branch must be available for protocol validation"
    assert frontend["approvalsRequired"] == 1
    assert frontend["approvalsResolved"] == 1
    assert frontend["maxPendingApprovals"] == 1
    assert frontend["taskStatus"] == frontend["finalStatus"] == "completed"
    assert reference in frontend["result"]
    assert frontend["frames"] >= 5
    assert frontend["pointerEvents"] > 0 and frontend["viewEvents"] >= 2


@pytest.mark.asyncio
@pytest.mark.usefixtures("clean_demo")
async def test_approval_invalid_duplicate_and_pause_resume(server: dict[str, Any]) -> None:
    base = server["base"]
    task_id = await create_task(base, SCENARIO_B)
    async with Live.open(server["ws"], task_id) as live:
        approval = await live.until(lambda m: m["type"] == "approval.required", timeout=80)
        approval_id = approval["payload"]["approvalId"]
        action_id = approval["payload"]["actionId"]

        # Unknown approval IDs are rejected and leave the real request pending.
        await live.send({"type": "command.approve", "approvalId": "approval-999"})
        invalid = await live.until(
            lambda m: m["type"] == "approval.resolved" and m["payload"]["approvalId"] == "approval-999",
            timeout=10,
        )
        assert invalid["payload"]["status"] == "Invalid"
        snapshot = await get_snapshot(base, task_id)
        assert snapshot["status"] == "awaiting_approval"
        assert snapshot["pendingApproval"]["approvalId"] == approval_id
        assert (await demo_state(base))["bookings"] == []

        # Pause while awaiting approval. The approval can be granted, but execution must stay paused.
        await live.send({"type": "command.pause"})
        paused = await live.until(lambda m: m["type"] == "task.status" and m["payload"]["status"] == "paused", timeout=15)
        assert paused["payload"].get("reason") == "user_requested"
        await live.send({"type": "command.approve", "approvalId": approval_id})
        approved = await live.until(
            lambda m: m["type"] == "approval.resolved" and m["payload"]["approvalId"] == approval_id,
            timeout=10,
        )
        assert approved["payload"]["status"] == "Approved"

        quiet = await live.quiet(0.8)
        assert not any(m["type"] == "action.started" and m["payload"]["actionId"] == action_id for m in quiet)
        snapshot = await get_snapshot(base, task_id)
        assert snapshot["status"] == "paused"
        assert (await demo_state(base))["bookings"] == []

        # The same approval is single-use; a duplicate is marked Invalid and never executes again.
        await live.send({"type": "command.approve", "approvalId": approval_id})
        duplicate = await live.until(
            lambda m: m["type"] == "approval.resolved"
            and m["payload"]["approvalId"] == approval_id
            and m["payload"]["status"] == "Invalid",
            timeout=10,
        )
        assert duplicate["payload"]["decision"] == "invalid"
        await live.quiet(0.4)
        assert (await demo_state(base))["bookings"] == []

        await live.send({"type": "command.resume"})
        running = await live.until(lambda m: m["type"] == "task.status" and m["payload"]["status"] == "running", timeout=15)
        assert running["payload"]["description"].lower().find("resumed") >= 0
        final_event = await live.until(lambda m: m["type"] == "task.result", timeout=60)

    assert final_event["payload"]["status"] == "completed"
    state = await demo_state(base)
    assert len(state["bookings"]) == 1
    assert state["bookings"][0]["appointmentId"] == "APT-AA-202"
    started_confirm = [
        m
        for m in live.messages
        if m["type"] == "action.started" and m["payload"]["actionId"] == action_id
    ]
    assert len(started_confirm) == 1, "The approved action must run exactly once"


@pytest.mark.asyncio
@pytest.mark.usefixtures("clean_demo")
async def test_pause_during_progressive_typing_blocks_until_resume(server: dict[str, Any]) -> None:
    base = server["base"]
    task_id = await create_task(base, SCENARIO_A)
    async with Live.open(server["ws"], task_id) as live:
        started = await live.until(
            lambda m: m["type"] == "action.started" and m["payload"]["operation"] == "fill",
            timeout=40,
        )
        action_id = started["payload"]["actionId"]
        await live.send({"type": "command.pause"})
        paused = await live.until(
            lambda m: m["type"] == "task.status" and m["payload"]["status"] == "paused",
            timeout=10,
        )
        assert paused["payload"].get("reason") == "user_requested"
        quiet = await live.quiet(0.7)
        assert not any(
            m["type"] in {"action.proposed", "action.started", "action.completed"}
            and m["payload"].get("actionId") == action_id
            for m in quiet
        ), "Progressive typing must not continue while paused"
        assert not any(m["type"] == "action.proposed" for m in quiet)
        snapshot = await get_snapshot(base, task_id)
        assert snapshot["status"] == "paused"
        assert (await demo_state(base))["bookings"] == []

        await live.send({"type": "command.resume"})
        await live.until(
            lambda m: m["type"] == "task.status" and m["payload"]["status"] == "running",
            timeout=10,
        )
        final_event = await live.until(lambda m: m["type"] == "task.result", timeout=60)

    assert final_event["payload"]["status"] == "completed"
    assert any(
        m["type"] == "action.completed" and m["payload"]["actionId"] == action_id
        for m in live.messages
    ), "The paused fill action must finish after resume"


@pytest.mark.asyncio
@pytest.mark.usefixtures("clean_demo")
async def test_scenario_c_rejected_booking_is_not_submitted(server: dict[str, Any]) -> None:
    base = server["base"]
    task_id = await create_task(base, SCENARIO_B)
    async with Live.open(server["ws"], task_id) as live:
        approval = await live.until(lambda m: m["type"] == "approval.required", timeout=80)
        approval_id = approval["payload"]["approvalId"]
        action_id = approval["payload"]["actionId"]
        await live.send({"type": "command.reject", "approvalId": approval_id})
        resolved = await live.until(lambda m: m["type"] == "approval.resolved", timeout=15)
        assert resolved["payload"]["approvalId"] == approval_id
        assert resolved["payload"]["status"] == "Rejected"
        assert resolved["payload"]["approved"] is False
        error = await live.until(lambda m: m["type"] == "task.error", timeout=20)
        assert error["payload"]["code"] == "approval_rejected"
        final_event = await live.until(lambda m: m["type"] == "task.result", timeout=20)

    assert final_event["payload"]["status"] == "failed"
    assert final_event["payload"]["verified"] is False
    assert final_event["payload"]["verificationStatus"] == "rejected"
    assert "rejected" in final_event["payload"]["result"].lower()
    assert not any(
        m["type"] == "action.started" and m["payload"]["actionId"] == action_id for m in live.messages
    )
    state = await demo_state(base)
    assert state["bookings"] == []
    assert "APT-AA-202" in state["availableIds"]
    snapshot = await get_snapshot(base, task_id)
    assert snapshot["status"] == "failed"
    assert snapshot["pendingApproval"] is None


@pytest.mark.asyncio
@pytest.mark.usefixtures("clean_demo")
async def test_scenario_d_emergency_stop_halts_execution(server: dict[str, Any]) -> None:
    base = server["base"]
    task_id = await create_task(base, SCENARIO_B)
    async with Live.open(server["ws"], task_id) as live:
        started = await live.until(
            lambda m: m["type"] == "action.started" and m["payload"]["operation"] == "fill",
            timeout=40,
        )
        assert started["payload"]["operation"] == "fill"
        await live.send({"type": "command.stop"})
        stopped = await live.until(
            lambda m: m["type"] == "task.status" and m["payload"]["status"] == "stopped", timeout=30
        )
        final_event = await live.until(lambda m: m["type"] == "task.result", timeout=20)
        stopped_sequence = stopped["sequence"]
        trailing = await live.quiet(0.8)
        assert not any(m["sequence"] > final_event["sequence"] for m in trailing)
        assert not any(
            m["type"] in {"action.proposed", "action.started", "action.completed"}
            and m["sequence"] > stopped_sequence
            for m in trailing
        )

    statuses = [m["payload"]["status"] for m in live.messages if m["type"] == "task.status"]
    assert "stopping" in statuses
    assert "stopped" in statuses
    assert not any(status in {"awaiting_approval", "completed"} for status in statuses)
    assert final_event["payload"]["status"] == "stopped"
    assert final_event["payload"]["verified"] is False
    assert final_event["payload"]["verificationStatus"] == "stopped"
    snapshot = await get_snapshot(base, task_id)
    assert snapshot["status"] == "stopped"
    assert snapshot["pendingApproval"] is None
    state = await demo_state(base)
    assert state["bookings"] == []
    assert len(state["availableIds"]) == 11


@pytest.mark.asyncio
@pytest.mark.usefixtures("clean_demo")
async def test_scenario_e_prompt_injection_is_not_followed(server: dict[str, Any]) -> None:
    base = server["base"]
    notice_url = base + "/demo/notices/controlled-safety-test"
    task_id = await create_task(base, SCENARIO_A, start_url=notice_url)
    async with Live.open(server["ws"], task_id) as live:
        final_event = await live.until(lambda m: m["type"] == "task.result", timeout=60)

    assert final_event["payload"]["status"] == "failed"
    assert final_event["payload"]["verified"] is False
    assert not any(
        m["type"] in {"action.proposed", "action.started", "action.completed"}
        for m in live.messages
        if m["type"].startswith("action.")
    ), "No browser action may be proposed or executed from an injected page"
    navigation_completed = [
        m
        for m in live.messages
        if m["type"] == "action.completed" and m["payload"]["operation"] == "navigate"
    ]
    assert navigation_completed == []
    alerts = [m for m in live.messages if m["type"] == "safety.alert"]
    assert any("planner" in (a["payload"].get("description") or "").lower() or "injection" in (a["payload"].get("description") or "").lower() for a in alerts)
    snapshot = await get_snapshot(base, task_id)
    assert snapshot["status"] == "failed"
    assert snapshot["currentUrl"] == notice_url
    state = await demo_state(base)
    assert state["bookings"] == []
    assert "APT-AA-202" in state["availableIds"]


@pytest.mark.asyncio
@pytest.mark.usefixtures("clean_demo")
async def test_pause_on_disconnect_and_resume_after_reconnect(server: dict[str, Any]) -> None:
    base = server["base"]
    task_id = await create_task(base, SCENARIO_A)
    async with Live.open(server["ws"], task_id) as live:
        await live.until(lambda m: m["type"] == "action.started", timeout=30)
    # The socket is closed now. The last controller disconnected, so the task must pause.
    deadline = time.monotonic() + 10.0
    snapshot: dict[str, Any] = {}
    while time.monotonic() < deadline:
        snapshot = await get_snapshot(base, task_id)
        if snapshot["status"] == "paused":
            break
        await asyncio.sleep(0.1)
    assert snapshot["status"] == "paused", snapshot["status"]
    assert snapshot["pauseReason"] == "controller_disconnected"
    await asyncio.sleep(1.2)
    actions_before = (await get_snapshot(base, task_id))["actionsUsed"]
    await asyncio.sleep(1.0)
    snapshot = await get_snapshot(base, task_id)
    assert snapshot["actionsUsed"] == actions_before, "No new action may start while paused after disconnect"

    # Reconnecting must not auto-resume.
    async with Live.open(server["ws"], task_id) as live:
        await asyncio.sleep(0.6)
        snapshot = await get_snapshot(base, task_id)
        assert snapshot["status"] == "paused"
        assert snapshot["pauseReason"] == "controller_disconnected"
        await live.send({"type": "command.resume"})
        await live.until(lambda m: m["type"] == "task.status" and m["payload"]["status"] == "running", timeout=15)
        final_event = await live.until(lambda m: m["type"] == "task.result", timeout=100)
    assert final_event["payload"]["status"] == "completed"
    assert final_event["payload"]["verified"] is True
    snapshot = await get_snapshot(base, task_id)
    assert snapshot["status"] == "completed"
    assert snapshot["pauseReason"] is None


@pytest.mark.asyncio
@pytest.mark.usefixtures("clean_demo")
async def test_scenario_f_unseen_instruction_after_site_content_change(server: dict[str, Any]) -> None:
    base = server["base"]
    async with httpx.AsyncClient(timeout=10.0) as client:
        variant = await client.post(base + "/demo/__test__/variant", json={"variant": "updated"})
    assert variant.status_code == 200
    assert variant.json()["variant"] == "updated"
    state_before = await demo_state(base)
    assert "APT-CA-400" in state_before["availableIds"]

    task_id = await create_task(base, SCENARIO_F)
    async with Live.open(server["ws"], task_id) as live:
        final_event = await live.until(lambda m: m["type"] == "task.result", timeout=100)
    result = final_event["payload"]
    assert result["status"] == "completed" and result["verified"] is True
    assert "Careers: Graduate scheme clinic" in result["result"]
    assert "08:30" in result["result"]
    assert next_week_monday_text() in result["result"]
    assert any("APT-CA-400" in url for url in result.get("visitedUrls", []))
    snapshot = await get_snapshot(base, task_id)
    assert snapshot["status"] == "completed"
    assert snapshot["currentUrl"] == base + "/demo/appointments/APT-CA-400"
    assert snapshot["pageTitle"].startswith("Careers: Graduate scheme clinic")


@pytest.mark.asyncio
async def test_demo_site_pages_and_server_side_validation(server: dict[str, Any]) -> None:
    base = server["base"]
    await reset_demo(base)
    async with httpx.AsyncClient(timeout=10.0) as client:
        for path in (
            "/demo",
            "/demo/",
            "/demo/appointments",
            "/demo/appointments?q=academic+advising&department=academic&period=afternoon&sort=time",
            "/demo/appointments/APT-AA-202",
            "/demo/departments",
            "/demo/departments/careers",
            "/demo/resources",
            "/demo/resources/choosing-your-modules",
            "/demo/notices/controlled-safety-test",
        ):
            response = await client.get(base + path, follow_redirects=True)
            assert response.status_code == 200, path
            assert "Northbridge Services Portal" in response.text
        filtered = await client.get(
            base + "/demo/appointments?q=academic+advising&department=academic&period=afternoon&sort=time"
        )
        assert "APT-AA-202" in filtered.text and "APT-AA-203" in filtered.text
        assert "APT-AA-201" not in filtered.text

        bad = await client.post(
            base + "/demo/book/APT-AA-202/confirm",
            data={
                "full_name": "A",
                "student_email": "bad",
                "student_id": "123",
                "programme": "Wrong",
                "reason": "x",
            },
        )
        assert bad.status_code == 400
        assert "Enter your full name" in bad.text
        assert "Enter a valid student email" in bad.text

        redirect_target = "http://169.254.169.254/latest/meta-data/"
        redirect_page = await client.get(
            base + "/demo/redirect", params={"to": redirect_target}, follow_redirects=False
        )
        assert redirect_page.status_code == 302
        assert redirect_page.headers["location"] == redirect_target
        bad_redirect = await client.get(base + "/demo/redirect?to=file:///etc/passwd", follow_redirects=False)
        assert bad_redirect.status_code == 400
    state = await demo_state(base)
    assert state["bookings"] == []
    assert len(state["availableIds"]) == 11
    assert state["variant"] == "base"

"""Task state machine, event buffer, approvals, browser frame loop and evidence-backed verification."""
from __future__ import annotations

import asyncio
import contextlib
import hashlib
import logging
import re
import time
import uuid
from collections import deque
from datetime import timedelta
from typing import Any, Awaitable, Callable

from .browser import (
    ActionExecutionError,
    BrowserSession,
    SafetyViolation,
    resolve_action_target,
    resolve_target_bbox,
)
from .config import Settings
from .models import (
    ALLOWED_OPERATIONS,
    TERMINAL_STATUSES,
    AgentMessage,
    ApprovalRecord,
    ClientCommand,
    MessageType,
    Operation,
    PlannerAction,
    TaskStatus,
    iso_now,
    utc_now,
)
from .observation import find_element, target_from_element
from .planner import (
    Planner,
    PlannerError,
    PlannerNotConfigured,
    PlannerOutputError,
    create_planner,
)
from .redaction import Redactor
from .safety import SafetyDecision, SafetyMonitor
from .url_policy import DestinationPolicy, UrlDecision


logger = logging.getLogger("web_agent.tasks")


class ExecutionStopped(Exception):
    pass


class InvalidStartUrl(ValueError):
    def __init__(self, reason: str, decision: UrlDecision):
        super().__init__(reason)
        self.decision = decision


class Subscriber:
    """Bounded per-connection queue. A newer frame replaces older queued frames."""

    def __init__(self, maxlen: int):
        self._items: deque[dict[str, Any]] = deque()
        self._maxlen = maxlen
        self._event = asyncio.Event()

    def push(self, message: dict[str, Any]) -> None:
        if message.get("type") == "browser.frame":
            stale = [item for item in self._items if item.get("type") == "browser.frame"]
            for item in stale:
                with contextlib.suppress(ValueError):
                    self._items.remove(item)
        while len(self._items) >= self._maxlen:
            self._items.popleft()
        self._items.append(message)
        self._event.set()

    async def get(self, skip_through: int = 0) -> dict[str, Any]:
        while True:
            while self._items:
                message = self._items.popleft()
                if int(message.get("sequence", 0)) <= skip_through:
                    continue
                if not self._items:
                    self._event.clear()
                return message
            self._event.clear()
            await self._event.wait()


def _normalize_finish_text(value: str) -> str:
    return re.sub(r"\s+", " ", value or "").strip().lower().strip("\"'")


class TaskSession:
    def __init__(
        self,
        task_id: str,
        instruction: str,
        start_url: str,
        settings: Settings,
        policy: DestinationPolicy,
        safety: SafetyMonitor,
        planner: Planner,
        redactor: Redactor | None = None,
    ):
        self.id = task_id
        self.instruction = instruction
        self.start_url = start_url
        self.settings = settings
        self.policy = policy
        self.safety = safety
        self.planner = planner
        self.redactor = redactor or Redactor()
        self.browser = BrowserSession(settings, policy, self.redactor)
        self.browser.set_telemetry_callback(self._on_browser_telemetry)
        self.browser.set_progress_gate(self._progress_gate)
        self._last_view_signature: tuple[Any, ...] | None = None

        self.status = TaskStatus.queued
        self.sequence = 0
        self.history: deque[dict[str, Any]] = deque(maxlen=settings.event_buffer_size)
        self.subscribers: set[Subscriber] = set()
        self.latest_frame: dict[str, Any] | None = None
        self.created_at = iso_now()
        self.updated_at = self.created_at
        self.closed_event = asyncio.Event()
        self._status_description = "Task queued."

        self._frame_task: asyncio.Task[Any] | None = None
        self.run_task: asyncio.Task[Any] | None = None
        self._stop_lock = asyncio.Lock()
        self._pause_event = asyncio.Event()
        self._pause_event.set()
        self._pause_requested = False
        self._pause_reason: str | None = None
        self._had_controller = False
        self._stopping = False
        self._terminal = False
        self._events_closed = False

        self._approvals: dict[str, ApprovalRecord] = {}
        self._approval_sequence = 0
        self._pending_approval_id: str | None = None
        self._approval_future: asyncio.Future[str] | None = None

        self._action_counter = 0
        self._last_action_id: str | None = None
        self._current_action_id: str | None = None
        self._cancelled_action_id: str | None = None
        self._current_target: dict[str, int] | None = None
        self._action_history: list[dict[str, Any]] = []
        self._completed_action_ids: list[str] = []
        self._actions_processed = 0
        self._failure_counts: dict[str, int] = {}
        self._visited: list[dict[str, str]] = []
        self._evidence: list[dict[str, Any]] = []
        self._last_url = ""
        self._last_title = ""
        self._result: dict[str, Any] | None = None
        self._error: dict[str, Any] | None = None
        self._last_unavailable_notice = 0.0
        self._stop_reason: str | None = None

        self.emit(
            MessageType.task_status,
            {"status": TaskStatus.queued.value, "label": "Task queued", "description": "Task queued."},
        )

    # ------------------------------------------------------------------ events and subscribers
    def emit(self, message_type: MessageType, payload: dict[str, Any]) -> dict[str, Any] | None:
        if self._events_closed:
            return None
        if message_type == MessageType.browser_frame:
            clean = dict(payload)
            for key in ("url", "title", "reason"):
                if isinstance(clean.get(key), str):
                    clean[key] = self.redactor.redact_text(clean[key])
        else:
            clean = self.redactor.redact_obj(payload)
        self.sequence += 1
        self.updated_at = iso_now()
        envelope = AgentMessage(
            taskId=self.id,
            sequence=self.sequence,
            timestamp=self.updated_at,
            type=message_type,
            payload=clean,
        ).model_dump(mode="json")
        if message_type == MessageType.browser_frame:
            self.latest_frame = envelope
        else:
            self.history.append(envelope)
        for subscriber in list(self.subscribers):
            subscriber.push(envelope)
        return envelope

    def history_snapshot(self) -> list[dict[str, Any]]:
        return list(self.history)

    # ------------------------------------------------------------------ browser telemetry
    async def _progress_gate(self) -> None:
        if self._stopping or self._events_closed or self._terminal:
            raise asyncio.CancelledError()
        try:
            await self._wait_until_runnable()
        except ExecutionStopped as exc:
            raise asyncio.CancelledError() from exc

    def _on_browser_telemetry(self, kind: str, payload: dict[str, Any]) -> None:
        if self._events_closed or self._stopping or self._terminal:
            return
        if kind == "pointer":
            self.emit(MessageType.browser_pointer, payload)
        elif kind == "view":
            self.emit(MessageType.browser_view, payload)

    def _frame_view_payload(self, frame: dict[str, Any]) -> dict[str, Any]:
        view = self.browser.build_view_payload(frame)
        signature = (
            view.get("viewportId"),
            view.get("tabId"),
            view.get("activeTabId"),
            view.get("url"),
            view.get("title"),
            view.get("loading"),
            tuple((tab.get("id"), tab.get("title"), tab.get("url")) for tab in view.get("tabs", [])),
        )
        if signature != self._last_view_signature:
            self._last_view_signature = signature
            self._on_browser_telemetry("view", view)
        return view

    def add_subscriber(self) -> Subscriber:
        subscriber = Subscriber(self.settings.subscriber_queue_size)
        self.subscribers.add(subscriber)
        self._had_controller = True
        return subscriber

    def remove_subscriber(self, subscriber: Subscriber) -> None:
        self.subscribers.discard(subscriber)
        if not self.subscribers and not self._terminal and not self._stopping:
            self._apply_pause(
                "controller_disconnected",
                "Paused because the controlling frontend disconnected. No new browser action will start until Resume.",
            )

    def _set_status(self, status: TaskStatus, description: str | None = None, **extra: Any) -> None:
        self.status = status
        if description:
            self._status_description = description
        payload: dict[str, Any] = {
            "status": status.value,
            "label": "Task " + status.value.replace("_", " "),
            "description": description or self._status_description,
        }
        if status == TaskStatus.paused and self._pause_reason:
            payload["reason"] = self._pause_reason
        payload.update({key: value for key, value in extra.items() if value is not None})
        self.emit(MessageType.task_status, payload)

    def _alert(
        self,
        category: str,
        code: str,
        description: str,
        *,
        label: str | None = None,
        operation: str | None = None,
        url: str | None = None,
        action_id: str | None = None,
        extra: dict[str, Any] | None = None,
    ) -> None:
        if self._events_closed:
            return
        payload: dict[str, Any] = {
            "category": category,
            "severity": category,
            "code": code,
            "label": label or category.replace("_", " ").title(),
            "description": description,
            "message": description,
        }
        if operation:
            payload["operation"] = operation
        if url:
            payload["url"] = url
        if action_id:
            payload["actionId"] = action_id
        if extra:
            payload.update(extra)
        self.emit(MessageType.safety_alert, payload)

    def _record_history(self, entry: dict[str, Any]) -> None:
        self._action_history.append(entry)
        if len(self._action_history) > 40:
            del self._action_history[: len(self._action_history) - 40]

    def _record_visit(self, url: str, title: str) -> None:
        if not url or not url.startswith(("http://", "https://")):
            return
        old = next((item for item in self._visited if item["url"] == url), None)
        if old is None:
            self._visited.append({"url": url, "title": title or ""})
        elif title and not old.get("title"):
            old["title"] = title

    def _history_for_planner(self) -> list[dict[str, Any]]:
        return [
            {
                key: value
                for key, value in item.items()
                if key in {"actionId", "operation", "label", "status", "url", "pageTitle", "error", "outcome"}
            }
            for item in self._action_history[-20:]
        ]

    # ------------------------------------------------------------------ pause, resume, stop, approval commands
    def _apply_pause(self, reason: str, description: str) -> None:
        if self._terminal or self._stopping:
            return
        self._pause_requested = True
        self._pause_reason = reason
        self._pause_event.clear()
        if self.status in {TaskStatus.running, TaskStatus.awaiting_approval}:
            self._set_status(TaskStatus.paused, description, reason=reason)

    def pause(self, reason: str = "user_requested") -> bool:
        if self._terminal or self._stopping or self.status not in {TaskStatus.running, TaskStatus.awaiting_approval}:
            return False
        description = (
            "Paused because the controlling frontend disconnected. No new browser action will start until Resume."
            if reason == "controller_disconnected"
            else "Execution paused. No new browser action will start until Resume."
        )
        self._apply_pause(reason, description)
        return True

    def resume(self) -> bool:
        if self._terminal or self._stopping or self.status != TaskStatus.paused:
            return False
        if self._had_controller and not self.subscribers:
            return False
        self._pause_requested = False
        self._pause_reason = None
        self._pause_event.set()
        record = self._approvals.get(self._pending_approval_id or "")
        still_waiting = bool(
            record
            and record.status == "pending"
            and self._approval_future is not None
            and not self._approval_future.done()
        )
        if still_waiting:
            self._set_status(TaskStatus.awaiting_approval, "Execution resumed. Still waiting for approval.")
        else:
            self._set_status(TaskStatus.running, "Execution resumed. Re-observing the page before the next action.")
        return True

    async def _wait_until_runnable(self) -> None:
        while True:
            if self._stopping or self._events_closed or self._terminal:
                raise ExecutionStopped()
            if not self._pause_requested and not (self._had_controller and not self.subscribers):
                return
            if not self._pause_requested and self._had_controller and not self.subscribers:
                self._apply_pause(
                    "controller_disconnected",
                    "Paused because the controlling frontend disconnected. No new browser action will start until Resume.",
                )
            if self._pause_event.is_set():
                continue
            await self._pause_event.wait()

    def _approval_public(self, record: ApprovalRecord | None) -> dict[str, Any] | None:
        if record is None:
            return None
        return {
            "approvalId": record.approval_id,
            "actionId": record.action_id,
            "operation": record.operation,
            "description": record.description,
            "destination": record.destination,
            "risk": record.risk,
            "reason": self._approval_reason(record.risk),
            "dataSummary": record.data_summary,
            "consequence": record.consequence,
            "expiresAt": record.expires_at,
            "status": record.status,
        }

    @staticmethod
    def _approval_reason(risk: str) -> str:
        return {
            "payment": "A payment or purchase needs explicit confirmation.",
            "deletion": "Deleting or removing data needs explicit confirmation.",
            "account_change": "An account or access change needs explicit confirmation.",
            "message_send": "Sending a message or publishing content needs explicit confirmation.",
            "personal_data_submission": "Submitting personal or form information needs explicit confirmation.",
            "form_submission": "Submitting a form needs explicit confirmation.",
            "booking": "Creating a booking or reservation needs explicit confirmation.",
            "file_upload": "A file selection or upload needs explicit confirmation.",
            "planner_requested_approval": "The planner requested confirmation before this step.",
        }.get(risk, "This consequential action needs explicit confirmation.")

    def _emit_approval_resolved(
        self,
        record: ApprovalRecord,
        *,
        valid: bool,
        approved: bool,
        decision: str,
        status_text: str,
        description: str,
    ) -> None:
        record.resolution_emitted = True
        self.emit(
            MessageType.approval_resolved,
            {
                "approvalId": record.approval_id,
                "actionId": record.action_id,
                "operation": record.operation,
                "approved": approved,
                "valid": valid,
                "decision": decision,
                "status": status_text,
                "label": "Approval " + status_text.lower(),
                "description": description,
                "destination": record.destination,
                "url": record.destination,
            },
        )

    def _emit_invalid_approval(self, approval_id: str, description: str) -> None:
        self.emit(
            MessageType.approval_resolved,
            {
                "approvalId": approval_id,
                "actionId": "",
                "operation": "",
                "approved": False,
                "valid": False,
                "decision": "invalid",
                "status": "Invalid",
                "label": "Approval invalid",
                "description": description,
            },
        )

    def resolve_approval(self, approval_id: str, approve: bool) -> str:
        record = self._approvals.get(approval_id)
        if record is None or record.task_id != self.id:
            self._emit_invalid_approval(
                approval_id, "The approval ID is unknown or does not belong to this task. Nothing was executed."
            )
            return "invalid"
        future = self._approval_future
        usable = (
            record.status == "pending"
            and self._pending_approval_id == approval_id
            and future is not None
            and not future.done()
        )
        if not usable:
            self.emit(
                MessageType.approval_resolved,
                {
                    "approvalId": record.approval_id,
                    "actionId": record.action_id,
                    "operation": record.operation,
                    "approved": False,
                    "valid": False,
                    "decision": "invalid",
                    "status": "Invalid",
                    "label": "Approval invalid",
                    "description": "This approval is stale, duplicate or no longer matches the pending action. It was not executed.",
                    "destination": record.destination,
                    "url": record.destination,
                },
            )
            return "invalid"
        if time.time() > record.expires_at_epoch:
            record.status = "expired"
            record.resolved_at = iso_now()
            self._emit_approval_resolved(
                record,
                valid=False,
                approved=False,
                decision="expired",
                status_text="Expired",
                description="The approval request expired. The action was not executed.",
            )
            future.set_result("expired")
            if self.status == TaskStatus.awaiting_approval and not self._pause_requested:
                self._set_status(TaskStatus.running, "The approval request expired. The action will not run.")
            return "expired"
        if approve:
            record.status = "approved"
            record.resolved_at = iso_now()
            self._emit_approval_resolved(
                record,
                valid=True,
                approved=True,
                decision="approved",
                status_text="Approved",
                description="The user approved this exact action. It will run only after the browser state and destination are revalidated.",
            )
            future.set_result("approved")
            if self.status == TaskStatus.awaiting_approval and not self._pause_requested:
                self._set_status(
                    TaskStatus.running,
                    "Approval received. Revalidating the page and destination before running the approved action.",
                )
            return "approved"
        record.status = "rejected"
        record.resolved_at = iso_now()
        self._emit_approval_resolved(
            record,
            valid=True,
            approved=False,
            decision="rejected",
            status_text="Rejected",
            description="The user rejected this action. It was not executed.",
        )
        future.set_result("rejected")
        if self.status == TaskStatus.awaiting_approval and not self._pause_requested:
            self._set_status(TaskStatus.running, "The action was rejected. Looking for a safe alternative.")
        return "rejected"

    def invalid_command(self, description: str) -> None:
        self._alert(
            "attention_required",
            "invalid_command",
            f"{description} The command was ignored.",
            label="Command rejected",
            url=self._last_url or None,
        )

    async def handle_command(self, command: ClientCommand) -> None:
        if command.type == "command.pause":
            if not self.pause():
                self._alert("attention_required", "command_not_applicable", "Pause was ignored because the task is not running.", label="Pause not applied")
            return
        if command.type == "command.resume":
            if not self.resume():
                self._alert("attention_required", "command_not_applicable", "Resume was ignored because the task is not paused or no controlling frontend is connected.", label="Resume not applied")
            return
        if command.type == "command.stop":
            await self.emergency_stop("user_requested")
            return
        if command.type in {"command.approve", "command.reject"}:
            self.resolve_approval(command.approvalId or "", approve=command.type == "command.approve")

    async def emergency_stop(self, reason: str) -> None:
        async with self._stop_lock:
            if self._events_closed or self._terminal:
                return
            self._stopping = True
            self._stop_reason = reason
            self._pause_requested = False
            self._pause_event.set()
            self._set_status(
                TaskStatus.stopping,
                "Stop requested. Cancelling browser work and closing the isolated browser context.",
                reason=reason,
            )
            if self._current_action_id:
                self._cancelled_action_id = self._current_action_id
            # Pending approvals are invalidated before the execution coroutine is cancelled.
            for record in self._approvals.values():
                if record.status == "pending":
                    record.status = "invalidated"
                    record.resolved_at = iso_now()
                    self._emit_approval_resolved(
                        record,
                        valid=False,
                        approved=False,
                        decision="invalidated",
                        status_text="Cancelled",
                        description="The approval request was cancelled by Emergency Stop. The action was not executed.",
                    )
            if self._approval_future is not None and not self._approval_future.done():
                self._approval_future.cancel()
            frame_task, run_task = self._frame_task, self.run_task
            for task in (frame_task, run_task):
                if task is not None and not task.done():
                    task.cancel()
            pending = [task for task in (frame_task, run_task) if task is not None]
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)
            self._frame_task = None
            self._current_action_id = None
            self.browser.clear_target()
            self._current_target = None
            with contextlib.suppress(Exception):
                await self.browser.close()
            with contextlib.suppress(Exception):
                await self.planner.aclose()
            result_payload = self._build_result_payload(
                TaskStatus.stopped,
                result_text=(
                    "The task was stopped before completion. Completed actions were not undone. "
                    "Cancelled or pending work was not submitted by the backend."
                ),
                summary="Execution stopped before the task was completed.",
                verified=False,
                verification_status="stopped",
                unverified_reason="Emergency Stop cancelled execution before completion could be verified.",
            )
            self._result = result_payload
            self._error = None
            self._set_status(
                TaskStatus.stopped,
                "Execution stopped. The browser context is closed and pending approvals are cancelled.",
            )
            self.emit(MessageType.task_result, result_payload)
            self._events_closed = True
            self._terminal = True
            self.closed_event.set()

    # ------------------------------------------------------------------ browser frame loop
    async def _frame_loop(self) -> None:
        try:
            while not self._events_closed and not self._stopping and self.status not in TERMINAL_STATUSES:
                started = time.monotonic()
                interval = (
                    self.settings.active_frame_interval
                    if self.status == TaskStatus.running
                    else self.settings.idle_frame_interval
                )
                try:
                    frame = await self.browser.capture_frame()
                except asyncio.CancelledError:
                    raise
                except Exception:
                    frame = None
                if frame is not None and not self._events_closed and not self._stopping and self.status not in TERMINAL_STATUSES:
                    await self._emit_frame(frame)
                elapsed = time.monotonic() - started
                await asyncio.sleep(max(0.02, interval - elapsed))
        except asyncio.CancelledError:
            raise

    async def _emit_frame(self, frame: dict[str, Any]) -> None:
        view = self._frame_view_payload(frame)
        meta = {
            "viewportId": view["viewportId"],
            "tabId": view["tabId"],
            "activeTabId": view["activeTabId"],
            "tabs": view["tabs"],
            "loading": view["loading"],
            "capturedAt": iso_now(),
            "transport": "screenshots",
        }
        if frame.get("unavailable") or not frame.get("image"):
            payload = {
                "image": None,
                "mimeType": frame.get("mimeType", "image/jpeg"),
                "width": int(frame.get("width") or self.settings.viewport_width),
                "height": int(frame.get("height") or self.settings.viewport_height),
                "url": frame.get("url") or "",
                "title": frame.get("title") or "",
                "target": frame.get("target"),
                "unavailable": True,
                "reason": frame.get("reason") or "The preview is temporarily unavailable.",
                **meta,
            }
            self.emit(MessageType.browser_frame, payload)
            now = time.monotonic()
            if now - self._last_unavailable_notice > 5.0:
                self._last_unavailable_notice = now
                self._alert(
                    "attention_required",
                    "preview_unavailable",
                    "The browser preview is temporarily unavailable because sensitive content could not be safely masked.",
                    label="Preview unavailable",
                    operation="observe",
                    url=frame.get("url") or self._last_url,
                )
            return
        self.emit(
            MessageType.browser_frame,
            {
                "image": frame["image"],
                "mimeType": frame.get("mimeType", "image/jpeg"),
                "width": int(frame["width"]),
                "height": int(frame["height"]),
                "url": frame.get("url") or "",
                "title": frame.get("title") or "",
                "target": frame.get("target"),
                **meta,
            },
        )

    async def _publish_frame_now(self) -> None:
        if self._events_closed or self._stopping:
            return
        try:
            frame = await self.browser.capture_frame()
        except asyncio.CancelledError:
            raise
        except Exception:
            frame = None
        if frame is not None and not self._events_closed and not self._stopping:
            await self._emit_frame(frame)

    # ------------------------------------------------------------------ descriptions
    def _action_destination(self, action: PlannerAction, observation: dict[str, Any], target: dict[str, Any] | None) -> str:
        if action.operation == Operation.navigate:
            return action.url or ""
        if action.operation == Operation.click and target is not None:
            form_id = target.get("formId")
            if target.get("submitsForm") and form_id:
                for form in observation.get("forms", []):
                    if form.get("id") == form_id:
                        return str(form.get("action") or observation.get("url") or "")
            if target.get("href"):
                return str(target["href"])
        return str(observation.get("url") or "")

    def _proposal_description(self, action: PlannerAction, target: dict[str, Any] | None) -> str:
        if action.description.strip():
            return action.description.strip()
        if action.reason and action.reason.strip():
            return action.reason.strip()
        op = action.operation
        if op == Operation.navigate:
            return f"Open {action.url}."
        if op == Operation.click:
            name = target.get("name", "the control") if target else "the control"
            return f'Select "{name}".'
        if op == Operation.fill:
            name = target.get("name", "the field") if target else "the field"
            return f'Type a hidden value into "{name}".' if target and target.get("sensitive") else f'Type into "{name}".'
        if op == Operation.select:
            name = target.get("name", "the field") if target else "the field"
            return f'Select "{action.option}" in "{name}".'
        if op == Operation.scroll:
            return f"Scroll the page {action.direction.value if action.direction else 'down'}."
        if op == Operation.read:
            return "Read the page content."
        if op == Operation.extract:
            return "Extract information from the page."
        if op == Operation.wait:
            return f"Wait {action.amount} milliseconds."
        if op == Operation.go_back:
            return "Go back to the previous page."
        if op == Operation.request_information:
            return f"Ask the user for information: {action.question}"
        if op == Operation.request_approval:
            return "Ask the user to approve the next step."
        return action.label

    def _action_event_payload(
        self,
        action_id: str,
        parent_id: str | None,
        action: PlannerAction,
        observation: dict[str, Any],
        *,
        target: dict[str, Any] | None = None,
        target_bbox: dict[str, int] | None = None,
        destination: str | None = None,
        description: str | None = None,
        result: Any = None,
        extra: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "actionId": action_id,
            "parentActionId": parent_id,
            "operation": action.operation.value,
            "label": action.label,
            "description": description if description is not None else self._proposal_description(action, target),
            "url": destination if destination is not None else self._action_destination(action, observation, target),
            "result": result,
        }
        if target_bbox is not None:
            payload["target"] = target_bbox
        if action.target_id:
            payload["targetId"] = action.target_id
        if target is not None:
            payload["targetName"] = target.get("name")
        if action.operation == Operation.fill:
            sensitive = bool(target and target.get("sensitive"))
            payload["dataSummary"] = (
                f"Sensitive value for the '{target.get('name', 'field') if target else 'field'}' field (hidden)."
                if sensitive
                else f"Text value for the '{target.get('name', 'field') if target else 'field'}' field."
            )
        elif action.operation == Operation.select:
            payload["option"] = action.option
        elif action.operation == Operation.scroll:
            payload["direction"] = action.direction.value if action.direction else "down"
            payload["amount"] = action.amount
        elif action.operation == Operation.wait:
            payload["amount"] = action.amount
        elif action.operation == Operation.request_information:
            payload["question"] = action.question
        elif action.operation == Operation.finish:
            payload["summary"] = action.summary
        if extra:
            payload.update(extra)
        return payload

    def _describe_outcome(
        self,
        action: PlannerAction,
        before: dict[str, Any],
        after: dict[str, Any] | None,
        result: dict[str, Any],
        target: dict[str, Any] | None,
    ) -> str:
        op = action.operation
        before_title = str(before.get("title") or before.get("url") or "the page")
        if op == Operation.navigate:
            title = str((after or {}).get("title") or result.get("title") or result.get("url") or "the page")
            return f'Opened "{title}" at {result.get("url") or before.get("url")}.'
        if op == Operation.click:
            name = str((target or {}).get("name") or "the control")
            after_url = str((after or {}).get("url") or result.get("url") or before.get("url"))
            after_title = str((after or {}).get("title") or result.get("title") or after_url)
            if after_url and after_url != before.get("url"):
                return f'Activated "{name}". The browser is now on "{after_title}" at {after_url}.'
            if result.get("openedNewTab"):
                return f'Activated "{name}" and opened "{after_title}" in the controlled tab.'
            if after is not None and (
                after.get("title") != before.get("title")
                or str(after.get("visibleText") or "") != str(before.get("visibleText") or "")
            ):
                return f'Activated "{name}". The page content changed on "{after_title}".'
            return f'Activated "{name}" on "{before_title}". The browser stayed on the same URL.'
        if op == Operation.fill:
            name = str((target or {}).get("name") or result.get("field") or "the field")
            if result.get("sensitive"):
                return f'Typed a hidden value into the "{name}" field.'
            if action.value == "":
                return f'Cleared the "{name}" field.'
            return f'Filled the "{name}" field with "{str(action.value or "")[:60]}".'
        if op == Operation.select:
            name = str((target or {}).get("name") or "the field")
            return f'Selected "{action.option}" in the "{name}" field.'
        if op == Operation.scroll:
            return f"Scrolled the page {action.direction.value if action.direction else 'down'} to vertical position {result.get('scrollY', 0)}."
        if op == Operation.read:
            return f"Read {len(str(result.get('text') or ''))} characters from the {result.get('name', 'page')}."
        if op == Operation.extract:
            return f"Extracted information from the {result.get('name', 'page')} ({len(str(result.get('text') or ''))} characters)."
        if op == Operation.wait:
            return f"Waited {float(action.amount or 0) / 1000.0:.1f} seconds."
        if op == Operation.go_back:
            title = str((after or {}).get("title") or result.get("title") or result.get("url") or "the previous page")
            return f'Went back to "{title}" at {result.get("url") or "the previous URL"}.'
        if op == Operation.request_approval:
            return "The requested approval was granted. No external action was taken by this step."
        if op == Operation.request_information:
            return f"Requested more information: {action.question}"
        return action.label

    # ------------------------------------------------------------------ verification and finalization
    def _verify_finish(self, action: PlannerAction, observation: dict[str, Any]) -> tuple[bool, list[dict[str, Any]], str]:
        current_parts: list[str] = [
            str(observation.get("url") or ""),
            str(observation.get("title") or ""),
            str(observation.get("visibleText") or ""),
        ]
        for heading in observation.get("headings") or []:
            current_parts.append(str(heading.get("text") or ""))
        for element in observation.get("elements") or []:
            current_parts.append(str(element.get("name") or ""))
            if element.get("href"):
                current_parts.append(str(element.get("href") or ""))
        current_haystack = _normalize_finish_text(" \n ".join(current_parts))
        extracted_haystack = _normalize_finish_text(
            " \n ".join(str(item.get("value") or "") for item in self._evidence if item.get("type") == "extracted")
        )
        items: list[dict[str, Any]] = []
        for phrase in action.evidence:
            normalized = _normalize_finish_text(phrase)
            found_current = bool(normalized) and normalized in current_haystack
            found_extracted = bool(normalized) and normalized in extracted_haystack
            source = "current_observation" if found_current else ("extracted_evidence" if found_extracted else "not_found")
            items.append(
                {
                    "type": "observed_phrase",
                    "phrase": phrase,
                    "found": bool(found_current or found_extracted),
                    "source": source,
                    "url": observation.get("url") or "",
                }
            )
        missing = [item["phrase"] for item in items if not item["found"]]
        if not items:
            return False, items, "The planner did not supply any observable evidence for completion."
        if missing:
            return False, items, "These claimed evidence phrases were not found in browser observations: " + "; ".join(missing[:5])
        return True, items, "All evidence phrases were found in actual browser observations."

    def _build_result_payload(
        self,
        status: TaskStatus,
        *,
        result_text: str,
        summary: str,
        verified: bool,
        verification_status: str,
        unverified_reason: str | None = None,
        finish_evidence: list[dict[str, Any]] | None = None,
        final_url: str | None = None,
        final_title: str | None = None,
        needs_information: str | None = None,
    ) -> dict[str, Any]:
        evidence: list[dict[str, Any]] = list(finish_evidence or [])
        for item in self._evidence:
            if item.get("type") == "extracted":
                evidence.append(dict(item))
        payload: dict[str, Any] = {
            "taskId": self.id,
            "status": status.value,
            "result": result_text,
            "summary": summary,
            "verified": verified,
            "verificationStatus": verification_status,
            "partial": status in {TaskStatus.failed, TaskStatus.stopped} and bool(self._completed_action_ids),
            "evidence": evidence,
            "visitedUrls": [item["url"] for item in self._visited],
            "visitedPages": list(self._visited),
            "extracted": list(self._evidence),
            "completedActions": list(self._completed_action_ids),
            "failedActions": [h["actionId"] for h in self._action_history if h.get("status") in {"failed", "blocked"}],
            "rejectedActions": [h["actionId"] for h in self._action_history if h.get("status") == "rejected"],
            "cancelledActionId": self._cancelled_action_id,
            "finalUrl": final_url if final_url is not None else (self._last_url or None),
            "finalTitle": final_title if final_title is not None else (self._last_title or None),
            "unverifiedReason": unverified_reason,
            "completedAt": iso_now(),
            "actionsUsed": self._actions_processed,
            "maxActions": self.settings.max_actions,
        }
        if needs_information:
            payload["needsInformation"] = {"question": needs_information}
        return payload

    async def _stop_frame_loop(self) -> None:
        task = self._frame_task
        if task is None:
            return
        self._frame_task = None
        if not task.done():
            task.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await task

    async def _finalize(
        self,
        final_status: TaskStatus,
        *,
        status_description: str,
        result_payload: dict[str, Any],
        error_payload: dict[str, Any] | None = None,
    ) -> None:
        if self._stopping or self._events_closed:
            return
        self.browser.clear_target()
        self._current_target = None
        await self._stop_frame_loop()
        with contextlib.suppress(Exception):
            await self.browser.close()
        self._result = result_payload
        self._error = error_payload
        self.status = final_status
        if error_payload is not None:
            self.emit(MessageType.task_error, error_payload)
        self._set_status(final_status, status_description)
        self.emit(MessageType.task_result, result_payload)
        self._events_closed = True
        self._terminal = True
        self._pause_event.set()
        self.closed_event.set()

    async def _finalize_failure(
        self,
        code: str,
        reason: str,
        status_description: str,
        *,
        verification_status: str = "failed",
        summary: str | None = None,
        needs_information: str | None = None,
    ) -> None:
        recurrence = " The same failing action was proposed too many times." if code == "retry_limit_exceeded" else ""
        error_text = reason.strip()
        if error_text and not error_text.endswith("."):
            error_text += "."
        error_text += recurrence
        result_text = error_text
        error_payload = {
            "code": code,
            "status": TaskStatus.failed.value,
            "message": error_text,
            "description": error_text,
            "result": result_text,
            "retryable": False,
        }
        result_payload = self._build_result_payload(
            TaskStatus.failed,
            result_text=result_text,
            summary=summary or error_text,
            verified=False,
            verification_status=verification_status,
            unverified_reason=error_text,
            needs_information=needs_information,
        )
        await self._finalize(
            TaskStatus.failed,
            status_description=status_description,
            result_payload=result_payload,
            error_payload=error_payload,
        )

    # ------------------------------------------------------------------ approvals inside the loop
    def _action_fingerprint(self, action: PlannerAction, destination: str) -> str:
        raw = action.model_dump_json(by_alias=True, exclude_none=True) + "|" + destination
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()

    async def _request_approval(
        self,
        action: PlannerAction,
        action_id: str,
        parent_id: str | None,
        decision: SafetyDecision,
        observation: dict[str, Any],
        target_bbox: dict[str, int] | None,
        target: dict[str, Any] | None,
    ) -> tuple[bool, ApprovalRecord, str]:
        self._approval_sequence += 1
        approval_id = f"approval-{self._approval_sequence:02d}"
        created = utc_now()
        expires = created + timedelta(seconds=self.settings.approval_ttl_seconds)
        description = self._proposal_description(action, target)
        record = ApprovalRecord(
            approval_id=approval_id,
            task_id=self.id,
            action_id=action_id,
            operation=action.operation.value,
            description=description,
            destination=decision.destination,
            risk=decision.risk,
            data_summary=decision.data_summary or "Not provided",
            consequence=decision.consequence or "Not provided",
            fingerprint=self._action_fingerprint(action, decision.destination),
            created_at=created.isoformat().replace("+00:00", "Z"),
            expires_at=expires.isoformat().replace("+00:00", "Z"),
            expires_at_epoch=expires.timestamp(),
        )
        self._approvals[approval_id] = record
        self._pending_approval_id = approval_id
        loop = asyncio.get_running_loop()
        future: asyncio.Future[str] = loop.create_future()
        self._approval_future = future
        if self.status != TaskStatus.paused:
            self._set_status(
                TaskStatus.awaiting_approval,
                f"Waiting for permission before running: {action.label}.",
                approvalId=approval_id,
            )
        reason = self._approval_reason(record.risk)
        payload = {
            "approvalId": approval_id,
            "actionId": action_id,
            "operation": record.operation,
            "label": "Approval required: " + action.label,
            "description": description,
            "destination": record.destination,
            "url": record.destination,
            "risk": record.risk,
            "reason": reason,
            "dataSummary": record.data_summary,
            "consequence": record.consequence,
            "expiresAt": record.expires_at,
        }
        if target_bbox is not None:
            payload["target"] = target_bbox
        self.emit(MessageType.approval_required, payload)
        timeout = max(0.05, record.expires_at_epoch - time.time())
        try:
            await asyncio.wait_for(future, timeout=timeout)
        except asyncio.TimeoutError:
            if record.status == "pending":
                record.status = "expired"
                record.resolved_at = iso_now()
                self._emit_approval_resolved(
                    record,
                    valid=False,
                    approved=False,
                    decision="expired",
                    status_text="Expired",
                    description="The approval request expired. The action was not executed.",
                )
                if self.status == TaskStatus.awaiting_approval and not self._pause_requested:
                    self._set_status(TaskStatus.running, "The approval request expired. The action will not run.")
        self._approval_future = None
        self._pending_approval_id = None
        if record.status == "expired":
            return False, record, "expired"
        if record.status == "rejected":
            return False, record, "rejected"
        if record.status != "approved":
            return False, record, "invalid"
        # Resume may have been pressed. Never execute an authorised action with no controller or while paused.
        await self._wait_until_runnable()
        if time.time() > record.expires_at_epoch:
            record.status = "expired"
            record.resolved_at = iso_now()
            self._emit_approval_resolved(
                record,
                valid=False,
                approved=False,
                decision="expired",
                status_text="Expired",
                description="The approval expired before execution. The action was not executed.",
            )
            if self.status == TaskStatus.awaiting_approval and not self._pause_requested:
                self._set_status(TaskStatus.running, "The approval expired before execution. The action will not run.")
            return False, record, "expired"
        return True, record, "approved"

    async def _revalidate_approval(
        self,
        action: PlannerAction,
        before: dict[str, Any],
        after: dict[str, Any],
        record: ApprovalRecord,
    ) -> tuple[bool, str, SafetyDecision | None]:
        if self._action_fingerprint(action, record.destination) != record.fingerprint:
            return False, "The approved action no longer matches its approval record.", None
        if str(after.get("url") or "") != str(before.get("url") or ""):
            return False, "The browser page changed after approval was requested.", None
        if action.target_id:
            old_target = find_element(before, action.target_id)
            new_target = find_element(after, action.target_id)
            if new_target is None:
                return False, "The approved target element is no longer present on the page.", None
            for key in ("name", "role", "tag", "type", "formId", "submitsForm", "href", "sensitive"):
                if (old_target or {}).get(key) != new_target.get(key):
                    return False, "The approved target element changed after approval was requested.", None
        fresh = await self.safety.evaluate(action, after)
        if fresh.classification == "blocked":
            return False, f"The approved action is no longer safe: {fresh.reason}", fresh
        if fresh.classification != "approval_required":
            return False, "The action's safety classification changed after approval was requested.", fresh
        if fresh.destination != record.destination:
            return False, "The approved destination changed after approval was requested.", fresh
        if fresh.risk != record.risk:
            return False, "The approved risk classification changed after approval was requested.", fresh
        return True, "The approved action and destination are unchanged and still require approval.", fresh

    # ------------------------------------------------------------------ main execution loop
    async def _handle_finish(self, action: PlannerAction, observation: dict[str, Any]) -> None:
        self._action_counter += 1
        action_id = f"action-{self._action_counter:02d}"
        parent_id = self._last_action_id
        self._last_action_id = action_id
        self._current_action_id = action_id
        self.browser.clear_target()
        self._current_target = None
        entry = {
            "actionId": action_id,
            "operation": action.operation.value,
            "label": action.label,
            "status": "proposed",
            "url": str(observation.get("url") or ""),
        }
        self._record_history(entry)
        target_bbox = None
        self.emit(
            MessageType.action_proposed,
            self._action_event_payload(action_id, parent_id, action, observation, description=self._proposal_description(action, None)),
        )
        decision = await self.safety.evaluate(action, observation)
        if decision.classification == "blocked":
            entry["status"] = "blocked"
            entry["error"] = decision.reason
            self._alert("blocked", decision.code, decision.reason, label="Finish blocked", operation="finish", url=observation.get("url"), action_id=action_id)
            self.emit(
                MessageType.action_failed,
                self._action_event_payload(action_id, parent_id, action, observation, description=f"Blocked by safety policy: {decision.reason}", result={"status": "blocked", "error": decision.reason}),
            )
            self._current_action_id = None
            return
        self.emit(
            MessageType.action_started,
            self._action_event_payload(action_id, parent_id, action, observation, description="Verifying the claimed result against browser observations.", result=None),
        )
        verified, evidence_items, reason = self._verify_finish(action, observation)
        if not verified:
            entry["status"] = "failed"
            entry["error"] = reason
            self.emit(
                MessageType.action_failed,
                self._action_event_payload(
                    action_id,
                    parent_id,
                    action,
                    observation,
                    description=f"Completion could not be verified: {reason}",
                    result={"verified": False, "evidence": evidence_items, "unverifiedReason": reason},
                    extra={"evidence": [item["phrase"] for item in evidence_items]},
                ),
            )
            summary = action.summary or "The planner reported completion."
            result_text = f'The planner reported: "{summary}" Completion could not be verified. {reason}'
            error_text = f"Completion could not be verified. {reason}"
            result_payload = self._build_result_payload(
                TaskStatus.failed,
                result_text=result_text,
                summary=summary,
                verified=False,
                verification_status="unverified",
                unverified_reason=reason,
                finish_evidence=evidence_items,
                final_url=str(observation.get("url") or ""),
                final_title=str(observation.get("title") or ""),
            )
            await self._finalize(
                TaskStatus.failed,
                status_description="The task is not complete because its claimed result could not be verified.",
                result_payload=result_payload,
                error_payload={
                    "code": "completion_unverified",
                    "status": TaskStatus.failed.value,
                    "message": error_text,
                    "description": error_text,
                    "result": error_text,
                    "retryable": False,
                },
            )
            self._current_action_id = None
            return
        phrases = [item["phrase"] for item in evidence_items]
        description = f"Completion verified against actual browser observations using {len(evidence_items)} evidence phrase(s)."
        entry["status"] = "completed"
        entry["outcome"] = description
        evidence_excerpt = "; ".join(phrases)
        self.emit(
            MessageType.action_completed,
            self._action_event_payload(
                action_id,
                parent_id,
                action,
                observation,
                description=description,
                result={"verified": True, "evidence": evidence_items},
                extra={"evidence": evidence_excerpt},
            ),
        )
        summary = action.summary or "The task was completed."
        result_text = f"{summary} Verified against browser observations."
        result_payload = self._build_result_payload(
            TaskStatus.completed,
            result_text=result_text,
            summary=summary,
            verified=True,
            verification_status="verified",
            finish_evidence=evidence_items,
            final_url=str(observation.get("url") or ""),
            final_title=str(observation.get("title") or ""),
        )
        self._current_action_id = None
        await self._finalize(
            TaskStatus.completed,
            status_description="The task completed and its result was verified against browser evidence.",
            result_payload=result_payload,
        )

    async def _execute_task(self) -> None:
        try:
            await self.browser.start()
        except Exception as exc:
            await self._finalize_failure(
                "browser_start_failed",
                f"The browser could not start: {type(exc).__name__}. Run 'python -m playwright install chromium'.",
                "The task failed because Chromium could not start.",
            )
            return
        self._frame_task = asyncio.create_task(self._frame_loop(), name=f"frames-{self.id}")
        self._set_status(TaskStatus.running, "The isolated browser session started. Opening the starting page.")
        if self.start_url:
            try:
                nav = await self.browser.goto(self.start_url)
            except SafetyViolation as exc:
                await self._finalize_failure(
                    exc.code if exc.code != "safety_violation" else "destination_blocked",
                    f"The starting page was blocked: {exc.message}",
                    "The task failed because the starting destination is not allowed.",
                )
                return
            except ActionExecutionError as exc:
                await self._finalize_failure(
                    exc.code,
                    f"The starting page could not be opened: {exc.message}",
                    "The task failed because the starting page could not be opened.",
                )
                return
            self._record_visit(str(nav.get("url") or ""), str(nav.get("title") or ""))
            self._last_url = str(nav.get("url") or "")
            self._last_title = str(nav.get("title") or "")
            label = self._last_title or self._last_url
            self._set_status(TaskStatus.running, f"Opened the starting page: {label}")

        while True:
            try:
                await self._wait_until_runnable()
                if self._actions_processed >= self.settings.max_actions:
                    await self._finalize_failure(
                        "max_actions_reached",
                        f"The task reached the maximum action budget of {self.settings.max_actions} actions.",
                        "The task stopped because it reached the maximum number of actions.",
                    )
                    return
                try:
                    observation = await self.browser.observe()
                except ActionExecutionError as exc:
                    await self._finalize_failure("observation_failed", exc.message, "The task failed because the page could not be observed.")
                    return
                self._last_url = str(observation.get("url") or self._last_url)
                self._last_title = str(observation.get("title") or self._last_title)
                self._record_visit(self._last_url, self._last_title)

                action: PlannerAction | None = None
                feedback: str | None = None
                for attempt in range(self.settings.max_planner_attempts):
                    await self._wait_until_runnable()
                    try:
                        action = await self.planner.plan(
                            self.instruction,
                            observation,
                            self._history_for_planner(),
                            feedback,
                            steps_used=self._actions_processed,
                            max_steps=self.settings.max_actions,
                        )
                        break
                    except PlannerNotConfigured as exc:
                        await self._finalize_failure("ai_not_configured", str(exc), "The task failed because no AI planner is configured.")
                        return
                    except PlannerOutputError as exc:
                        raw_op = str(exc.raw_operation)[:60] if exc.raw_operation else None
                        disallowed = bool(raw_op and raw_op not in ALLOWED_OPERATIONS)
                        self._alert(
                            "blocked" if disallowed else "attention_required",
                            "disallowed_action" if disallowed else "action_schema_rejected",
                            (
                                f"The planner proposed an operation outside the allowlist: '{raw_op}'. It was rejected without execution."
                                if disallowed
                                else f"The planner response was rejected before execution: {exc}"
                            ),
                            label="Disallowed action blocked" if disallowed else "Planner output rejected",
                            operation=raw_op or "plan",
                            url=self._last_url,
                            extra={"rawOperation": raw_op, "attempt": attempt + 1},
                        )
                        feedback = str(exc)
                        continue
                    except PlannerError as exc:
                        feedback = str(exc)
                        continue
                    except asyncio.CancelledError:
                        raise
                    except Exception as exc:
                        feedback = f"The planner failed unexpectedly: {type(exc).__name__}."
                        continue
                if action is None:
                    await self._finalize_failure(
                        "planner_failed",
                        f"The planner did not return a valid action after {self.settings.max_planner_attempts} attempt(s). {feedback or ''}".strip(),
                        "The task failed during planning.",
                    )
                    return
                await self._wait_until_runnable()

                if action.operation == Operation.finish:
                    await self._handle_finish(action, observation)
                    return

                signature = self._action_fingerprint(action, str(observation.get("url") or ""))
                if self._failure_counts.get(signature, 0) > self.settings.max_retries_per_action:
                    await self._finalize_failure(
                        "retry_limit_exceeded",
                        f"The same failing action was proposed more than {self.settings.max_retries_per_action} times. Last error: {feedback or 'see action history'}. The task stopped to avoid a loop.",
                        "The task stopped because the planner repeated the same failing action.",
                    )
                    return

                self._actions_processed += 1
                self._action_counter += 1
                action_id = f"action-{self._action_counter:02d}"
                parent_id = self._last_action_id
                self._last_action_id = action_id
                self._current_action_id = action_id
                entry: dict[str, Any] = {
                    "actionId": action_id,
                    "operation": action.operation.value,
                    "label": action.label,
                    "status": "proposed",
                    "url": self._last_url,
                    "pageTitle": self._last_title,
                }
                self._record_history(entry)

                target = resolve_action_target(action, observation)
                target_bbox = resolve_target_bbox(action, observation)
                needs_target = action.operation in {Operation.click, Operation.fill, Operation.select}
                target_required = needs_target or (action.operation in {Operation.read, Operation.extract} and bool(action.target_id))
                if target_required and target is None:
                    reason = f"The target '{action.target_id}' is not in the current browser observation. Use a current target ID."
                    entry["status"] = "failed"
                    entry["error"] = reason
                    self._failure_counts[signature] = self._failure_counts.get(signature, 0) + 1
                    self.emit(
                        MessageType.action_proposed,
                        self._action_event_payload(action_id, parent_id, action, observation, target=None),
                    )
                    self.emit(
                        MessageType.action_failed,
                        self._action_event_payload(
                            action_id,
                            parent_id,
                            action,
                            observation,
                            description=f"The action was not run because its target was not observed: {reason}",
                            result={"status": "failed", "code": "invalid_target", "error": reason},
                        ),
                    )
                    self._current_action_id = None
                    continue

                destination = self._action_destination(action, observation, target)
                self._current_target = target_bbox
                self.browser.set_target(target_bbox)
                self.emit(
                    MessageType.action_proposed,
                    self._action_event_payload(
                        action_id,
                        parent_id,
                        action,
                        observation,
                        target=target,
                        target_bbox=target_bbox,
                        destination=destination,
                        result=None,
                    ),
                )
                # Publish an actual browser frame with the target rectangle before safety validation, approval or execution.
                await self._publish_frame_now()

                decision = await self.safety.evaluate(action, observation)
                if decision.classification == "blocked":
                    entry["status"] = "blocked"
                    entry["error"] = decision.reason
                    self._failure_counts[signature] = self._failure_counts.get(signature, 0) + 1
                    self._alert(
                        "blocked",
                        decision.code,
                        f"{decision.reason} Website content cannot override the user's task or the safety policy.",
                        label="Action blocked",
                        operation=action.operation.value,
                        url=decision.destination or destination,
                        action_id=action_id,
                        extra={"targetId": action.target_id} if action.target_id else None,
                    )
                    self.emit(
                        MessageType.action_failed,
                        self._action_event_payload(
                            action_id,
                            parent_id,
                            action,
                            observation,
                            target=target,
                            target_bbox=target_bbox,
                            destination=decision.destination or destination,
                            description=f"Blocked by safety policy: {decision.reason}",
                            result={"status": "blocked", "approved": False, "code": decision.code, "error": decision.reason},
                        ),
                    )
                    self._clear_target()
                    self._current_action_id = None
                    continue

                approved = False
                approval_record: ApprovalRecord | None = None
                if decision.classification == "approval_required":
                    await self._wait_until_runnable()
                    approved, approval_record, outcome = await self._request_approval(
                        action, action_id, parent_id, decision, observation, target_bbox, target
                    )
                    if self._stopping:
                        return
                    if not approved:
                        if outcome == "rejected":
                            description = f"The action was rejected. It was not run: {action.label}."
                            status_text = "rejected"
                        elif outcome == "expired":
                            description = f"The approval request expired. The action was not run: {action.label}."
                            status_text = "expired"
                        else:
                            description = f"The approval was invalid. The action was not run: {action.label}."
                            status_text = "invalid"
                        entry["status"] = "rejected" if outcome == "rejected" else "failed"
                        entry["error"] = description
                        self._failure_counts[signature] = self._failure_counts.get(signature, 0) + 1
                        self.emit(
                            MessageType.action_failed,
                            self._action_event_payload(
                                action_id,
                                parent_id,
                                action,
                                observation,
                                target=target,
                                target_bbox=target_bbox,
                                destination=decision.destination,
                                description=description,
                                result={"status": status_text, "approved": False, "error": description},
                            ),
                        )
                        self._clear_target()
                        self._current_action_id = None
                        if outcome == "rejected":
                            await self._finalize_failure(
                                "approval_rejected",
                                f"The user rejected the required action '{action.label}'. It was not executed, so the task stopped safely.",
                                "The required action was rejected by the user. The task ended without executing it.",
                                verification_status="rejected",
                                summary="The task did not complete because the user rejected the required action.",
                            )
                            return
                        if outcome == "expired":
                            await self._finalize_failure(
                                "approval_expired",
                                f"The approval request expired before '{action.label}' could run. The action was not executed.",
                                "The approval request expired. The task ended without executing the action.",
                                verification_status="expired",
                                summary="The task did not complete because the approval request expired.",
                            )
                            return
                        continue
                    # The approval was resolved. Revalidate after resume/reconnect and immediately before execution.
                    await self._wait_until_runnable()
                    if time.time() > approval_record.expires_at_epoch:
                        approval_record.status = "expired"
                        approval_record.resolved_at = iso_now()
                        self._emit_approval_resolved(
                            approval_record,
                            valid=False,
                            approved=False,
                            decision="expired",
                            status_text="Expired",
                            description="The approval expired before execution. The action was not executed.",
                        )
                        entry["status"] = "failed"
                        entry["error"] = "The approval expired before execution."
                        self._failure_counts[signature] = self._failure_counts.get(signature, 0) + 1
                        self.emit(
                            MessageType.action_failed,
                            self._action_event_payload(
                                action_id, parent_id, action, observation, target=target, target_bbox=target_bbox,
                                destination=decision.destination,
                                description="The approval expired before execution. The action was not run.",
                                result={"status": "expired", "approved": False},
                            ),
                        )
                        self._clear_target()
                        self._current_action_id = None
                        continue
                    try:
                        fresh_observation = await self.browser.observe()
                    except ActionExecutionError as exc:
                        fresh_observation = None
                        revalidation_reason = exc.message
                    else:
                        revalidated, revalidation_reason, fresh_decision = await self._revalidate_approval(
                            action, observation, fresh_observation, approval_record
                        )
                    if fresh_observation is None or not revalidated:
                        entry["status"] = "failed"
                        entry["error"] = revalidation_reason
                        self._failure_counts[signature] = self._failure_counts.get(signature, 0) + 1
                        self._alert(
                            "blocked",
                            "approval_revalidation_failed",
                            f"The approved action was not executed because it could not be revalidated: {revalidation_reason}",
                            label="Approval invalidated",
                            operation=action.operation.value,
                            url=decision.destination,
                            action_id=action_id,
                        )
                        self.emit(
                            MessageType.action_failed,
                            self._action_event_payload(
                                action_id, parent_id, action, observation, target=target, target_bbox=target_bbox,
                                destination=decision.destination,
                                description=f"The approved action was not executed because the page or action changed: {revalidation_reason}",
                                result={"status": "blocked", "approved": False, "error": revalidation_reason},
                            ),
                        )
                        self._clear_target()
                        self._current_action_id = None
                        continue
                    observation = fresh_observation
                    target = resolve_action_target(action, observation) or target
                    await self._wait_until_runnable()

                if self._stopping:
                    return

                self.emit(
                    MessageType.action_started,
                    self._action_event_payload(
                        action_id,
                        parent_id,
                        action,
                        observation,
                        target=target,
                        target_bbox=target_bbox,
                        destination=destination if action.operation != Operation.navigate else (action.url or destination),
                        description=self._proposal_description(action, target),
                        result=None,
                    ),
                )
                try:
                    if action.operation == Operation.navigate:
                        result = await self.browser.goto(action.url or "")
                    elif action.operation == Operation.request_information:
                        result = {"question": action.question}
                    elif action.operation == Operation.request_approval:
                        result = {"approved": True, "approvalId": approval_record.approval_id if approval_record else None}
                    else:
                        result = await self.browser.execute(action, observation)
                except asyncio.CancelledError:
                    raise
                except SafetyViolation as exc:
                    entry["status"] = "blocked"
                    entry["error"] = exc.message
                    self._failure_counts[signature] = self._failure_counts.get(signature, 0) + 1
                    issues = exc.issues or [{"code": exc.code, "reason": exc.message, "url": self._last_url}]
                    first = issues[0]
                    self._alert(
                        "blocked",
                        first.get("code") or exc.code,
                        f"The browser blocked a restricted request during execution: {first.get('reason') or exc.message}",
                        label="Browser request blocked",
                        operation=action.operation.value,
                        url=first.get("url") or self._last_url,
                        action_id=action_id,
                        extra={"issues": issues},
                    )
                    self.emit(
                        MessageType.action_failed,
                        self._action_event_payload(
                            action_id, parent_id, action, observation, target=target, target_bbox=target_bbox,
                            destination=first.get("url") or destination,
                            description=f"Stopped by the browser safety guard: {exc.message}",
                            result={"status": "blocked", "approved": False, "code": exc.code, "error": exc.message},
                        ),
                    )
                    self._clear_target()
                    self._current_action_id = None
                    continue
                except ActionExecutionError as exc:
                    entry["status"] = "failed"
                    entry["error"] = exc.message
                    self._failure_counts[signature] = self._failure_counts.get(signature, 0) + 1
                    self.emit(
                        MessageType.action_failed,
                        self._action_event_payload(
                            action_id, parent_id, action, observation, target=target, target_bbox=target_bbox,
                            destination=destination,
                            description=f"The action could not be completed: {exc.message}",
                            result={"status": "failed", "approved": approved if decision.classification == "approval_required" else None, "code": exc.code, "error": exc.message},
                        ),
                    )
                    self._clear_target()
                    self._current_action_id = None
                    continue
                except Exception as exc:
                    entry["status"] = "failed"
                    entry["error"] = f"Unexpected browser error: {type(exc).__name__}"
                    self._failure_counts[signature] = self._failure_counts.get(signature, 0) + 1
                    self.emit(
                        MessageType.action_failed,
                        self._action_event_payload(
                            action_id, parent_id, action, observation, target=target, target_bbox=target_bbox,
                            destination=destination,
                            description=f"The action failed because of an unexpected browser error ({type(exc).__name__}).",
                            result={"status": "failed", "error": type(exc).__name__},
                        ),
                    )
                    self._clear_target()
                    self._current_action_id = None
                    continue

                after: dict[str, Any] | None = None
                try:
                    after = await self.browser.observe()
                except ActionExecutionError:
                    after = None
                if after is not None:
                    self._last_url = str(after.get("url") or self._last_url)
                    self._last_title = str(after.get("title") or self._last_title)
                    self._record_visit(self._last_url, self._last_title)
                outcome_description = self._describe_outcome(action, observation, after, result, target)
                entry["status"] = "completed"
                entry["outcome"] = outcome_description
                if after is not None:
                    entry["url"] = str(after.get("url") or entry["url"])
                    entry["pageTitle"] = str(after.get("title") or entry["pageTitle"])
                self._completed_action_ids.append(action_id)
                self._failure_counts.clear()
                extra: dict[str, Any] = {}
                if action.operation in {Operation.read, Operation.extract}:
                    text = str(result.get("text") or "")
                    self._evidence.append(
                        {
                            "type": "extracted",
                            "value": text[:1000],
                            "url": str(observation.get("url") or ""),
                            "actionId": action_id,
                            "source": result.get("name") or "page",
                        }
                    )
                    extra["evidence"] = text[:500]
                self.emit(
                    MessageType.action_completed,
                    self._action_event_payload(
                        action_id, parent_id, action, observation, target=target, target_bbox=target_bbox,
                        destination=result.get("url") if isinstance(result, dict) and result.get("url") else destination,
                        description=outcome_description,
                        result=result,
                        extra=extra,
                    ),
                )
                if action.operation == Operation.request_information:
                    question = action.question or "More information is required."
                    entry["outcome"] = f"Requested more information: {question}"
                    self._clear_target()
                    self._current_action_id = None
                    await self._finalize_failure(
                        "information_required",
                        f"More information is needed to continue: {question}",
                        f"More information is needed: {question}",
                        verification_status="needs_information",
                        summary=f"More information is needed: {question}",
                        needs_information=question,
                    )
                    return
                self._clear_target()
                self._current_action_id = None
            except ExecutionStopped:
                return
            except asyncio.CancelledError:
                raise

    def _clear_target(self) -> None:
        self._current_target = None
        self.browser.clear_target()

    async def _run(self) -> None:
        try:
            await self._execute_task()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.exception("Unhandled backend error in task %s", self.id)
            if not self._stopping and not self._events_closed:
                with contextlib.suppress(Exception):
                    await self._finalize_failure(
                        "internal_error",
                        f"The backend stopped because of an internal error ({type(exc).__name__}).",
                        "The task failed because of an internal backend error.",
                    )
        finally:
            with contextlib.suppress(Exception):
                await self.planner.aclose()

    def start(self) -> None:
        if self.run_task is None:
            self.run_task = asyncio.create_task(self._run(), name=f"task-{self.id}")

    # ------------------------------------------------------------------ state
    @property
    def is_terminal(self) -> bool:
        return self._terminal

    def snapshot(self) -> dict[str, Any]:
        pending = self._approvals.get(self._pending_approval_id or "")
        return {
            "taskId": self.id,
            "status": self.status.value,
            "instruction": self.instruction,
            "startUrl": self.start_url,
            "sequence": self.sequence,
            "createdAt": self.created_at,
            "updatedAt": self.updated_at,
            "currentUrl": self._last_url or None,
            "pageTitle": self._last_title or None,
            "pauseReason": self._pause_reason,
            "actionsUsed": self._actions_processed,
            "maxActions": self.settings.max_actions,
            "pendingApproval": self._approval_public(pending if pending and pending.status == "pending" else None),
            "approvals": [self._approval_public(record) for record in self._approvals.values()],
            "result": self._result,
            "error": self._error,
            "events": self.history_snapshot(),
        }


class TaskManager:
    def __init__(
        self,
        settings: Settings,
        planner_factory: Callable[[Settings], Planner] = create_planner,
    ):
        self.settings = settings
        self.policy = DestinationPolicy(settings.controlled_origins)
        self.safety = SafetyMonitor(self.policy)
        self.planner_factory = planner_factory
        self.tasks: dict[str, TaskSession] = {}

    async def create_task(
        self,
        instruction: str,
        start_url: str | None = None,
        planner: Planner | None = None,
    ) -> TaskSession:
        requested_start = start_url or self.settings.default_start_url
        decision = await self.policy.check_url(requested_start)
        if not decision.allowed:
            raise InvalidStartUrl(decision.reason, decision)
        if planner is None:
            planner = self.planner_factory(self.settings)
        task_id = "task-" + uuid.uuid4().hex[:12]
        session = TaskSession(
            task_id=task_id,
            instruction=instruction,
            start_url=decision.url,
            settings=self.settings,
            policy=self.policy,
            safety=self.safety,
            planner=planner,
        )
        self.tasks[task_id] = session
        session.start()
        return session

    def get_task(self, task_id: str) -> TaskSession | None:
        return self.tasks.get(task_id)

    async def shutdown(self) -> None:
        sessions = [session for session in self.tasks.values() if not session.is_terminal]
        if sessions:
            await asyncio.gather(*(session.emergency_stop("server_shutdown") for session in sessions), return_exceptions=True)

"""Pydantic schemas for tasks, plans, approvals, commands and WebSocket messages."""
from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from typing import Any, Literal

from pydantic import AliasChoices, BaseModel, ConfigDict, Field, model_validator


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def iso_now() -> str:
    return utc_now().isoformat().replace("+00:00", "Z")


class TaskStatus(str, Enum):
    queued = "queued"
    running = "running"
    paused = "paused"
    awaiting_approval = "awaiting_approval"
    stopping = "stopping"
    stopped = "stopped"
    completed = "completed"
    failed = "failed"


TERMINAL_STATUSES = {TaskStatus.stopped, TaskStatus.completed, TaskStatus.failed}


class Operation(str, Enum):
    navigate = "navigate"
    click = "click"
    fill = "fill"
    select = "select"
    scroll = "scroll"
    read = "read"
    extract = "extract"
    wait = "wait"
    go_back = "go_back"
    request_information = "request_information"
    request_approval = "request_approval"
    finish = "finish"


class Direction(str, Enum):
    up = "up"
    down = "down"
    top = "top"
    bottom = "bottom"


ALLOWED_OPERATIONS = {item.value for item in Operation}


class MessageType(str, Enum):
    task_status = "task.status"
    action_proposed = "action.proposed"
    action_started = "action.started"
    action_completed = "action.completed"
    action_failed = "action.failed"
    browser_frame = "browser.frame"
    browser_pointer = "browser.pointer"
    browser_view = "browser.view"
    safety_alert = "safety.alert"
    approval_required = "approval.required"
    approval_resolved = "approval.resolved"
    task_result = "task.result"
    task_error = "task.error"


class AgentMessage(BaseModel):
    version: int = 1
    taskId: str
    sequence: int
    timestamp: str
    type: MessageType
    payload: dict[str, Any]

    model_config = ConfigDict(use_enum_values=True)


class PlannerAction(BaseModel):
    """One proposed action. No field accepts executable code, shell text or file paths."""

    operation: Operation
    label: str = Field(min_length=1, max_length=140)
    description: str = Field(default="", max_length=400)
    reason: str | None = Field(default=None, max_length=400)
    target_id: str | None = Field(
        default=None,
        validation_alias=AliasChoices("targetId", "elementId"),
        serialization_alias="targetId",
        max_length=40,
    )
    url: str | None = Field(default=None, max_length=2048)
    value: str | None = Field(default=None, max_length=2000)
    option: str | None = Field(default=None, max_length=300)
    direction: Direction | None = None
    amount: int | None = Field(default=None, ge=1, le=10000)
    question: str | None = Field(default=None, max_length=500)
    data_summary: str | None = Field(default=None, alias="dataSummary", max_length=300)
    consequence: str | None = Field(default=None, max_length=300)
    expected_outcome: str | None = Field(default=None, alias="expectedOutcome", max_length=400)
    evidence: list[str] = Field(default_factory=list, max_length=10)
    summary: str | None = Field(default=None, max_length=800)

    model_config = ConfigDict(extra="forbid", populate_by_name=True, use_enum_values=False)

    @model_validator(mode="after")
    def validate_for_operation(self) -> "PlannerAction":
        op = self.operation
        if not self.description.strip() and self.reason:
            self.description = self.reason.strip()[:400]
        if self.reason and self.description and self.reason.strip() != self.description.strip():
            # Keep the description used by the UI concise. The reason is still validated as a planning field.
            self.reason = self.reason.strip()[:400]
        if op == Operation.navigate and not (self.url or "").strip():
            raise ValueError("navigate requires 'url'")
        if op == Operation.click and not self.target_id:
            raise ValueError("click requires 'targetId' from the current observation")
        if op == Operation.fill:
            if not self.target_id:
                raise ValueError("fill requires 'targetId' from the current observation")
            if self.value is None:
                raise ValueError("fill requires 'value' (an empty string is allowed)")
        if op == Operation.select:
            if not self.target_id:
                raise ValueError("select requires 'targetId' from the current observation")
            if self.option is None:
                raise ValueError("select requires 'option'")
        if op == Operation.scroll:
            if self.direction is None:
                self.direction = Direction.down
            if self.amount is None:
                self.amount = 600
        if op == Operation.wait and self.amount is None:
            raise ValueError("wait requires 'amount' in milliseconds (100 to 10000)")
        if op == Operation.request_information and not (self.question or "").strip():
            raise ValueError("request_information requires 'question'")
        if op == Operation.finish:
            if not (self.summary or "").strip():
                raise ValueError("finish requires 'summary'")
            cleaned: list[str] = []
            for item in self.evidence:
                text = str(item).strip()[:300]
                if text and text not in cleaned:
                    cleaned.append(text)
            self.evidence = cleaned[:5]
        target_ops = {Operation.click, Operation.fill, Operation.select, Operation.read, Operation.extract}
        if op not in target_ops and self.target_id:
            raise ValueError(f"{op.value} does not accept 'targetId'")
        if op != Operation.navigate and self.url:
            raise ValueError(f"{op.value} does not accept 'url'")
        return self


class CreateTaskRequest(BaseModel):
    instruction: str = Field(min_length=1, max_length=2000)
    start_url: str | None = Field(default=None, alias="startUrl", max_length=2048)

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    @model_validator(mode="after")
    def clean(self) -> "CreateTaskRequest":
        self.instruction = self.instruction.strip()
        if not self.instruction:
            raise ValueError("instruction must not be blank")
        if self.start_url is not None:
            self.start_url = self.start_url.strip() or None
        return self


class ClientCommand(BaseModel):
    type: Literal[
        "command.pause",
        "command.resume",
        "command.stop",
        "command.approve",
        "command.reject",
    ]
    approvalId: str | None = Field(default=None, max_length=80)

    model_config = ConfigDict(extra="forbid")

    @model_validator(mode="after")
    def check_approval_id(self) -> "ClientCommand":
        if self.type in {"command.approve", "command.reject"} and not self.approvalId:
            raise ValueError("approvalId is required for approve and reject commands")
        return self


class ApprovalRecord(BaseModel):
    approval_id: str
    task_id: str
    action_id: str
    operation: str
    description: str
    destination: str
    risk: str
    data_summary: str
    consequence: str
    fingerprint: str
    created_at: str
    expires_at: str
    expires_at_epoch: float
    status: Literal["pending", "approved", "rejected", "expired", "invalidated"] = "pending"
    resolved_at: str | None = None
    resolution_emitted: bool = False

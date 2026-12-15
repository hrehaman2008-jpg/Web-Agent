"""Environment-backed configuration. No credential values are hardcoded."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping

from dotenv import load_dotenv

from .url_policy import normalize_origin, parse_controlled_base

BASE_DIR = Path(__file__).resolve().parent.parent
VALID_AI_PROVIDERS = {"none", "openai_compatible", "anthropic", "test"}
LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}


def _bool(value: str | None, default: bool) -> bool:
    if value is None or value == "":
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _int(env: Mapping[str, str], name: str, default: int, low: int, high: int) -> int:
    raw = env.get(name)
    try:
        value = default if raw in (None, "") else int(raw)
    except ValueError as exc:
        raise ValueError(f"{name} must be an integer") from exc
    if not low <= value <= high:
        raise ValueError(f"{name} must be between {low} and {high}")
    return value


def _float(env: Mapping[str, str], name: str, default: float, low: float, high: float) -> float:
    raw = env.get(name)
    try:
        value = default if raw in (None, "") else float(raw)
    except ValueError as exc:
        raise ValueError(f"{name} must be a number") from exc
    if not low <= value <= high:
        raise ValueError(f"{name} must be between {low} and {high}")
    return value


def _origins(raw: str | None, default: str) -> tuple[str, ...]:
    result: set[str] = set()
    for item in (raw or default).split(","):
        item = item.strip()
        if not item:
            continue
        try:
            result.add(normalize_origin(item))
        except ValueError as exc:
            raise ValueError(f"Invalid frontend origin in configuration: {item!r}") from exc
    return tuple(sorted(result))


def _controlled(raw: str | None, default: str) -> tuple[str, ...]:
    result: list[str] = []
    for item in (raw or default).split(","):
        item = item.strip()
        if not item:
            continue
        try:
            normalized = parse_controlled_base(item).canonical
        except ValueError as exc:
            raise ValueError(f"Invalid controlled destination in configuration: {item!r}") from exc
        if normalized not in result:
            result.append(normalized)
    return tuple(result)


@dataclass(frozen=True)
class Settings:
    app_host: str = "127.0.0.1"
    app_port: int = 8000
    frontend_origins: tuple[str, ...] = (
        "http://127.0.0.1:3000",
        "http://127.0.0.1:4173",
        "http://127.0.0.1:5173",
        "http://localhost:3000",
        "http://localhost:4173",
        "http://localhost:5173",
    )
    controlled_origins: tuple[str, ...] = ("http://127.0.0.1:8000/demo", "http://localhost:8000/demo")
    demo_prefix: str = "/demo"

    ai_provider: str = "none"
    ai_api_key: str = ""
    ai_model: str = ""
    ai_base_url: str = ""
    ai_timeout_seconds: float = 60.0
    ai_max_output_tokens: int = 800

    max_actions: int = 20
    max_retries_per_action: int = 2
    max_planner_attempts: int = 2
    action_timeout_ms: int = 5000
    navigation_timeout_ms: int = 15000
    approval_ttl_seconds: int = 180
    event_buffer_size: int = 500

    browser_headless: bool = True
    viewport_width: int = 1280
    viewport_height: int = 720
    frame_fps_active: float = 12.0
    frame_fps_idle: float = 2.0
    jpeg_quality: int = 70
    subscriber_queue_size: int = 120

    @property
    def active_frame_interval(self) -> float:
        return 1.0 / self.frame_fps_active

    @property
    def idle_frame_interval(self) -> float:
        return 1.0 / self.frame_fps_idle

    @property
    def default_start_url(self) -> str:
        return self.controlled_origins[0] if self.controlled_origins else f"http://127.0.0.1:{self.app_port}/demo"

    @property
    def ai_autonomous(self) -> bool:
        return self.ai_provider in {"openai_compatible", "anthropic"}

    @property
    def ai_configured(self) -> bool:
        if self.ai_provider == "test":
            return True
        return self.ai_autonomous and bool(self.ai_api_key and self.ai_model)

    @property
    def planner_available(self) -> bool:
        return self.ai_configured

    @property
    def resolved_ai_base_url(self) -> str:
        if self.ai_base_url.strip():
            return self.ai_base_url.strip().rstrip("/")
        if self.ai_provider == "anthropic":
            return "https://api.anthropic.com/v1"
        return "https://api.openai.com/v1"

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "Settings":
        if env is None:
            load_dotenv(BASE_DIR / ".env", override=False)
            env = os.environ
        provider = (env.get("AI_PROVIDER") or "none").strip().lower()
        if provider == "scripted":
            provider = "test"
        if provider not in VALID_AI_PROVIDERS:
            raise ValueError(f"AI_PROVIDER must be one of: {', '.join(sorted(VALID_AI_PROVIDERS))}")
        host = (env.get("APP_HOST") or "127.0.0.1").strip()
        if host not in LOOPBACK_HOSTS:
            raise ValueError("APP_HOST must be a loopback address. Do not expose this server publicly.")
        port = _int(env, "APP_PORT", 8000, 1, 65535)
        frontend_origins = _origins(
            env.get("FRONTEND_ORIGINS"),
            "http://127.0.0.1:5173,http://localhost:5173,http://127.0.0.1:4173,http://localhost:4173,"
            "http://127.0.0.1:3000,http://localhost:3000",
        )
        default_demo = f"http://127.0.0.1:{port}/demo,http://localhost:{port}/demo"
        controlled_origins = _controlled(env.get("CONTROLLED_ORIGINS"), default_demo)
        return cls(
            app_host=host,
            app_port=port,
            frontend_origins=frontend_origins,
            controlled_origins=controlled_origins,
            demo_prefix="/demo",
            ai_provider=provider,
            ai_api_key=(env.get("AI_API_KEY") or "").strip(),
            ai_model=(env.get("AI_MODEL") or "").strip(),
            ai_base_url=(env.get("AI_BASE_URL") or "").strip(),
            ai_timeout_seconds=_float(env, "AI_TIMEOUT_SECONDS", 60.0, 5.0, 300.0),
            ai_max_output_tokens=_int(env, "AI_MAX_OUTPUT_TOKENS", 800, 100, 4000),
            max_actions=_int(env, "MAX_ACTIONS", 20, 1, 100),
            max_retries_per_action=_int(env, "MAX_RETRIES_PER_ACTION", 2, 0, 10),
            max_planner_attempts=_int(env, "MAX_PLANNER_ATTEMPTS", 2, 1, 5),
            action_timeout_ms=_int(env, "ACTION_TIMEOUT_MS", 5000, 500, 60000),
            navigation_timeout_ms=_int(env, "NAVIGATION_TIMEOUT_MS", 15000, 1000, 120000),
            approval_ttl_seconds=_int(env, "APPROVAL_TTL_SECONDS", 180, 5, 3600),
            event_buffer_size=_int(env, "EVENT_BUFFER_SIZE", 500, 50, 5000),
            browser_headless=_bool(env.get("BROWSER_HEADLESS"), True),
            viewport_width=_int(env, "VIEWPORT_WIDTH", 1280, 320, 3840),
            viewport_height=_int(env, "VIEWPORT_HEIGHT", 720, 240, 2160),
            frame_fps_active=_float(env, "FRAME_FPS_ACTIVE", 12.0, 1.0, 15.0),
            frame_fps_idle=_float(env, "FRAME_FPS_IDLE", 2.0, 0.2, 4.0),
            jpeg_quality=_int(env, "JPEG_QUALITY", 70, 30, 90),
            subscriber_queue_size=_int(env, "SUBSCRIBER_QUEUE_SIZE", 120, 10, 1000),
        )

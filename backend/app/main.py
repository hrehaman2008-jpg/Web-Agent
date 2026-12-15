"""FastAPI entry point: REST API, WebSocket stream and the controlled demo website."""
from __future__ import annotations

import asyncio
import contextlib
import json
from contextlib import asynccontextmanager
from typing import Any, Callable

from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from playwright.async_api import async_playwright
from pydantic import ValidationError

from demo_site.app import app as demo_app

from .config import Settings
from .models import ClientCommand, CreateTaskRequest, iso_now
from .planner import Planner, PlannerNotConfigured, ai_health, create_planner
from .tasks import InvalidStartUrl, Subscriber, TaskManager, TaskSession

BACKEND_VERSION = "1.0.0"


async def check_browser_health() -> dict[str, Any]:
    """Launch and close Chromium once so /api/health reports a real readiness check."""
    playwright: Any = None
    try:
        playwright = await async_playwright().start()
        browser = await asyncio.wait_for(
            playwright.chromium.launch(headless=True, args=["--disable-background-networking", "--no-default-browser-check"]),
            timeout=25.0,
        )
        version = browser.version
        await browser.close()
        return {
            "available": True,
            "engine": "playwright-chromium",
            "version": version,
            "headless": True,
            "isolatedContexts": True,
            "error": None,
        }
    except Exception as exc:
        return {
            "available": False,
            "engine": "playwright-chromium",
            "version": None,
            "headless": True,
            "isolatedContexts": True,
            "error": f"Chromium readiness check failed ({type(exc).__name__}). Run 'python -m playwright install chromium'.",
        }
    finally:
        if playwright is not None:
            with contextlib.suppress(Exception):
                await playwright.stop()


def create_app(
    settings: Settings | None = None,
    planner_factory: Callable[[Settings], Planner] = create_planner,
) -> FastAPI:
    cfg = settings or Settings.from_env()

    @asynccontextmanager
    async def lifespan(application: FastAPI):
        application.state.settings = cfg
        application.state.manager = TaskManager(cfg, planner_factory)
        application.state.browser_status = await check_browser_health()
        try:
            yield
        finally:
            with contextlib.suppress(Exception):
                await application.state.manager.shutdown()

    application = FastAPI(
        title="Web Agent Backend",
        version=BACKEND_VERSION,
        description="Local browser automation backend for Autonomous Web Task Agent. Bind to loopback only.",
        lifespan=lifespan,
    )
    application.add_middleware(
        CORSMiddleware,
        allow_origins=list(cfg.frontend_origins),
        allow_credentials=False,
        allow_methods=["GET", "POST", "OPTIONS"],
        allow_headers=["Content-Type"],
        max_age=600,
    )

    def manager_of(request_or_ws: Request | WebSocket) -> TaskManager:
        return request_or_ws.app.state.manager

    def health_payload(application: FastAPI) -> dict[str, Any]:
        browser = getattr(application.state, "browser_status", None) or {
            "available": False,
            "engine": "playwright-chromium",
            "version": None,
            "headless": True,
            "isolatedContexts": True,
            "error": "Browser readiness has not been checked yet.",
        }
        return {
            "status": "ok" if browser.get("available") else "degraded",
            "service": "Web Agent backend",
            "version": BACKEND_VERSION,
            "time": iso_now(),
            "ai": ai_health(cfg),
            "browser": browser,
            "demo": {
                "name": "Northbridge Services Portal (controlled fictional demo)",
                "url": cfg.default_start_url,
                "prefix": cfg.demo_prefix,
                "controlledDestinations": list(cfg.controlled_origins),
            },
            "streaming": {
                "frameMimeType": "image/jpeg",
                "base64": True,
                "activeFps": cfg.frame_fps_active,
                "idleFps": cfg.frame_fps_idle,
                "jpegQuality": cfg.jpeg_quality,
                "viewport": {"width": cfg.viewport_width, "height": cfg.viewport_height},
                "boundedSubscriberQueue": cfg.subscriber_queue_size,
            },
            "limits": {
                "maxActions": cfg.max_actions,
                "maxRetriesPerAction": cfg.max_retries_per_action,
                "maxPlannerAttempts": cfg.max_planner_attempts,
                "approvalTtlSeconds": cfg.approval_ttl_seconds,
                "eventBufferSize": cfg.event_buffer_size,
            },
            "security": {
                "bindAddress": f"{cfg.app_host}:{cfg.app_port}",
                "loopbackOnly": True,
                "frontendOrigins": list(cfg.frontend_origins),
                "controlledDestinations": list(cfg.controlled_origins),
                "privateNetworkBlockedByDefault": True,
            },
        }

    @application.get("/")
    async def root() -> dict[str, Any]:
        return {
            "service": "Web Agent backend",
            "version": BACKEND_VERSION,
            "health": "/api/health",
            "tasks": "/api/tasks",
            "demo": cfg.default_start_url,
        }

    @application.get("/api/health")
    async def health(request: Request) -> dict[str, Any]:
        return health_payload(request.app)

    @application.post("/api/tasks")
    async def create_task(payload: CreateTaskRequest, request: Request) -> dict[str, Any]:
        manager = manager_of(request)
        try:
            session = await manager.create_task(payload.instruction, payload.start_url)
        except InvalidStartUrl as exc:
            raise HTTPException(status_code=400, detail=f"The start URL is not allowed: {exc}") from exc
        except PlannerNotConfigured as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        return {"taskId": session.id, "status": "queued"}

    @application.get("/api/tasks/{task_id}")
    async def get_task(task_id: str, request: Request) -> dict[str, Any]:
        session = manager_of(request).get_task(task_id)
        if session is None:
            raise HTTPException(status_code=404, detail="Task not found.")
        return session.snapshot()

    @application.websocket("/ws/tasks/{task_id}")
    async def task_socket(websocket: WebSocket, task_id: str) -> None:
        # Restrict browser WebSocket origins to the configured frontend. Non-browser clients omit Origin.
        origin = websocket.headers.get("origin")
        if origin is not None and origin.rstrip("/") not in cfg.frontend_origins:
            await websocket.close(code=1008)
            return
        manager = manager_of(websocket)
        session: TaskSession | None = manager.get_task(task_id)
        if session is None:
            await websocket.close(code=1008)
            return
        await websocket.accept()
        subscriber: Subscriber = session.add_subscriber()
        replay = session.history_snapshot()
        last_replayed = int(replay[-1]["sequence"]) if replay else 0
        sender_task: asyncio.Task[Any] | None = None

        async def send_loop() -> None:
            while True:
                message = await subscriber.get(skip_through=last_replayed)
                await websocket.send_json(message)

        try:
            for envelope in replay:
                await websocket.send_json(envelope)
            sender_task = asyncio.create_task(send_loop(), name=f"ws-send-{task_id}")
            while True:
                raw = await websocket.receive_text()
                try:
                    data = json.loads(raw)
                except json.JSONDecodeError:
                    session.invalid_command("The WebSocket message was not valid JSON.")
                    continue
                try:
                    command = ClientCommand.model_validate(data)
                except ValidationError as exc:
                    first = exc.errors()[0] if exc.errors() else {"msg": "invalid command"}
                    session.invalid_command(f"Invalid command: {first.get('msg', 'validation failed')}.")
                    continue
                await session.handle_command(command)
        except WebSocketDisconnect:
            pass
        except Exception:
            # A socket error is treated like a disconnect: the task pauses if this was the last controller.
            pass
        finally:
            if sender_task is not None:
                sender_task.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await sender_task
            session.remove_subscriber(subscriber)

    # The demo site is served on the same loopback port under /demo only. The destination policy
    # allows that path prefix and blocks other paths on this origin, such as /api.
    application.mount(cfg.demo_prefix, demo_app)
    return application


app = create_app()


if __name__ == "__main__":
    import uvicorn

    settings = Settings.from_env()
    uvicorn.run("app.main:app", host=settings.app_host, port=settings.app_port, reload=False)

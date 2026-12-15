"""Playwright browser session: isolated context, network guard, observation, redaction and execution."""
from __future__ import annotations

import asyncio
import base64
import contextlib
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urljoin

from playwright.async_api import (
    Browser,
    BrowserContext,
    Error as PlaywrightError,
    Page,
    Route,
    TimeoutError as PlaywrightTimeoutError,
    async_playwright,
)

from .config import Settings
from .models import PlannerAction, Operation
from .observation import (
    MASK_JS,
    OBSERVATION_JS,
    UNMASK_JS,
    find_element,
    find_injection_notices,
    target_from_element,
)
from .redaction import Redactor
from .url_policy import DestinationPolicy


class ActionExecutionError(Exception):
    def __init__(self, message: str, code: str = "action_failed"):
        super().__init__(message)
        self.message = message
        self.code = code


class SafetyViolation(ActionExecutionError):
    def __init__(self, message: str, code: str = "safety_violation", issues: list[dict[str, Any]] | None = None):
        super().__init__(message, code)
        self.issues = issues or []


class BrowserSession:
    """One task owns one Chromium process, one context and one active page."""

    def __init__(self, settings: Settings, policy: DestinationPolicy, redactor: Redactor | None = None):
        self.settings = settings
        self.policy = policy
        self.redactor = redactor or Redactor()
        self._playwright: Any = None
        self._browser: Browser | None = None
        self._context: BrowserContext | None = None
        self._page: Page | None = None
        self._lock = asyncio.Lock()
        self._closed = False
        self._current_target: dict[str, int] | None = None
        self._audit: list[dict[str, Any]] = []
        self._popup_tasks: set[asyncio.Task[Any]] = set()
        self._popup_adoptions = 0
        self._helper_tasks: set[asyncio.Task[Any]] = set()
        self._telemetry_callback: Any = None
        self._progress_gate: Any = None
        self._viewport_id = "main"
        self._tab_id = "tab-1"
        self._pointer_x = float(settings.viewport_width) / 2.0
        self._pointer_y = float(settings.viewport_height) / 2.0
        self._pointer_timestamp = ""
        self._pointer_phase = "move"
        self._pointer_visible = False

    # ------------------------------------------------------------------ telemetry
    def set_telemetry_callback(self, callback: Any) -> None:
        self._telemetry_callback = callback

    def set_progress_gate(self, gate: Any) -> None:
        self._progress_gate = gate

    async def _progress(self) -> None:
        if self._progress_gate is not None:
            await self._progress_gate()

    @staticmethod
    def _telemetry_timestamp() -> str:
        return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")

    def _emit_telemetry(self, kind: str, payload: dict[str, Any]) -> None:
        if self._telemetry_callback is None:
            return
        with contextlib.suppress(Exception):
            self._telemetry_callback(kind, payload)

    def _emit_pointer(self, phase: str, x: float, y: float, visible: bool = True) -> None:
        now = self._telemetry_timestamp()
        self._pointer_phase = phase
        self._pointer_x = float(x)
        self._pointer_y = float(y)
        self._pointer_timestamp = now
        self._pointer_visible = bool(visible)
        self._emit_telemetry("pointer", {
            "viewportId": self._viewport_id, "tabId": self._tab_id,
            "x": round(float(x), 1), "y": round(float(y), 1),
            "visible": bool(visible), "phase": phase, "timestamp": now,
        })

    def current_pointer(self) -> dict[str, Any]:
        return {
            "viewportId": self._viewport_id, "tabId": self._tab_id,
            "x": round(self._pointer_x, 1), "y": round(self._pointer_y, 1),
            "visible": self._pointer_visible, "phase": self._pointer_phase,
            "timestamp": self._pointer_timestamp,
        }

    def build_view_payload(self, frame: dict[str, Any] | None = None) -> dict[str, Any]:
        if frame is not None:
            url = str(frame.get("url") or self.current_url)
            title = str(frame.get("title") or "")
            loading = bool(frame.get("loading", False))
        else:
            url = self.redactor.redact_text(self.current_url)
            title = ""
            loading = False
        tab = {"id": self._tab_id, "title": title, "url": url}
        return {
            "viewportId": self._viewport_id, "tabId": self._tab_id,
            "activeTabId": self._tab_id, "title": title, "url": url,
            "tabs": [tab], "loading": loading,
        }

    async def _move_pointer(self, x: float, y: float, steps: int = 8) -> None:
        page = self._page
        if page is None or page.is_closed():
            raise ActionExecutionError("The browser page is not available.", "browser_unavailable")
        x = max(0.0, min(float(x), float(self.settings.viewport_width - 1)))
        y = max(0.0, min(float(y), float(self.settings.viewport_height - 1)))
        start_x, start_y = self._pointer_x, self._pointer_y
        steps = max(4, min(10, int(steps)))
        for index in range(1, steps + 1):
            await self._progress()
            t = index / steps
            eased = 1.0 - (1.0 - t) ** 2
            nx = start_x + (x - start_x) * eased
            ny = start_y + (y - start_y) * eased
            try:
                await page.mouse.move(nx, ny)
            except PlaywrightError as exc:
                raise ActionExecutionError(f"The pointer could not move: {self._short_error(exc)}", "pointer_failed") from exc
            self._emit_pointer("move", nx, ny, True)
            await asyncio.sleep(0.018)
        self._pointer_x, self._pointer_y = x, y

    async def _pointer_click_at(self, x: float, y: float) -> None:
        page = self._page
        if page is None or page.is_closed():
            raise ActionExecutionError("The browser page is not available.", "browser_unavailable")
        await self._move_pointer(x, y)
        await self._progress()
        try:
            await page.mouse.down()
            self._emit_pointer("down", x, y, True)
            await asyncio.sleep(0.02)
            await page.mouse.up()
            self._emit_pointer("up", x, y, True)
            await asyncio.sleep(0.025)
            self._emit_pointer("click", x, y, True)
        except PlaywrightError as exc:
            raise ActionExecutionError(f"The pointer click failed: {self._short_error(exc)}", "click_failed") from exc

    async def _element_center(self, locator: Any) -> tuple[float, float] | None:
        try:
            await locator.scroll_into_view_if_needed(timeout=self.settings.action_timeout_ms)
            box = await locator.bounding_box(timeout=self.settings.action_timeout_ms)
        except PlaywrightError:
            return None
        if not box or float(box.get("width", 0)) <= 0 or float(box.get("height", 0)) <= 0:
            return None
        return float(box["x"]) + float(box["width"]) / 2.0, float(box["y"]) + float(box["height"]) / 2.0

    # ------------------------------------------------------------------ lifecycle
    async def start(self) -> None:
        self._playwright = await async_playwright().start()
        try:
            self._browser = await self._playwright.chromium.launch(
                headless=self.settings.browser_headless,
                args=["--disable-background-networking", "--disable-component-update", "--no-default-browser-check"],
            )
            self._context = await self._browser.new_context(
                viewport={"width": self.settings.viewport_width, "height": self.settings.viewport_height},
                device_scale_factor=1,
                is_mobile=False,
                has_touch=False,
                accept_downloads=False,
                locale="en-US",
                color_scheme="light",
                service_workers="block",
            )
            self._context.set_default_timeout(self.settings.action_timeout_ms)
            self._context.set_default_navigation_timeout(self.settings.navigation_timeout_ms)
            await self._context.route("**/*", self._route_request)
            self._page = await self._context.new_page()
            self._attach_page(self._page)
            self._context.on("page", self._on_context_page)
        except Exception:
            await self.close()
            raise

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        for task in list(self._popup_tasks) + list(self._helper_tasks):
            if not task.done():
                task.cancel()
        if self._popup_tasks or self._helper_tasks:
            with contextlib.suppress(Exception):
                await asyncio.gather(*list(self._popup_tasks), *list(self._helper_tasks), return_exceptions=True)
        self._popup_tasks.clear()
        self._helper_tasks.clear()
        with contextlib.suppress(Exception):
            if self._context is not None:
                await self._context.close()
        with contextlib.suppress(Exception):
            if self._browser is not None:
                await self._browser.close()
        with contextlib.suppress(Exception):
            if self._playwright is not None:
                await self._playwright.stop()
        self._page = None
        self._context = None
        self._browser = None
        self._playwright = None

    def _attach_page(self, page: Page) -> None:
        page.on("dialog", self._on_dialog)
        page.on("filechooser", self._on_file_chooser)

    @property
    def is_closed(self) -> bool:
        return self._closed

    @property
    def current_url(self) -> str:
        try:
            return self._page.url if self._page is not None and not self._page.is_closed() else "about:blank"
        except PlaywrightError:
            return "about:blank"

    def set_target(self, target: dict[str, int] | None) -> None:
        self._current_target = dict(target) if target else None

    def clear_target(self) -> None:
        self._current_target = None

    # ------------------------------------------------------------------ network guard
    async def _route_request(self, route: Route) -> None:
        request = route.request
        url = request.url
        decision = await self.policy.check_url(url)
        if not decision.allowed:
            self._record_audit(decision.code, url, decision.reason, resource_type=request.resource_type)
            with contextlib.suppress(PlaywrightError):
                await route.abort("blockedbyclient")
            return
        with contextlib.suppress(PlaywrightError):
            await route.continue_()

    def _record_audit(self, code: str, url: str, reason: str, **extra: Any) -> None:
        item = {"code": code, "url": self.redactor.redact_text(url)[:300], "reason": reason, **extra}
        if not any(old.get("code") == code and old.get("url") == item["url"] for old in self._audit):
            self._audit.append(item)

    def begin_action_audit(self) -> None:
        self._audit = []

    def collect_audit_issues(self) -> list[dict[str, Any]]:
        return [dict(item) for item in self._audit]

    def _raise_for_audit(self) -> None:
        issues = self.collect_audit_issues()
        if issues:
            first = issues[0]
            raise SafetyViolation(
                f"The browser blocked a restricted request: {first['reason']}",
                first["code"],
                issues,
            )

    def _on_context_page(self, page: Page) -> None:
        task = asyncio.create_task(self._handle_new_page(page))
        self._popup_tasks.add(task)
        task.add_done_callback(self._popup_tasks.discard)

    async def _handle_new_page(self, page: Page) -> None:
        """Adopt a validated new tab into the single active page, or close it."""
        try:
            loop = asyncio.get_running_loop()
            deadline = loop.time() + 2.5
            while loop.time() < deadline:
                if page.is_closed():
                    return
                if page.url and page.url != "about:blank":
                    break
                await asyncio.sleep(0.05)
            if page.is_closed():
                return
            with contextlib.suppress(PlaywrightError, asyncio.TimeoutError):
                await page.wait_for_load_state("domcontentloaded", timeout=2000)
            url = page.url
            decision = await self.policy.check_url(url)
            if not decision.allowed:
                self._record_audit("new_tab_blocked", url, f"The new tab destination is blocked. {decision.reason}")
                await self._close_page_quietly(page)
                return
            old = self._page
            if old is page:
                return
            self._attach_page(page)
            self._page = page
            self._popup_adoptions += 1
            self._tab_id = f"tab-{self._popup_adoptions + 1}"
            if old is not None:
                await self._close_page_quietly(old)
        except asyncio.CancelledError:
            await self._close_page_quietly(page)
            raise
        except Exception:
            await self._close_page_quietly(page)

    async def _close_page_quietly(self, page: Page) -> None:
        with contextlib.suppress(Exception):
            if not page.is_closed():
                await page.close()

    def _on_dialog(self, dialog: Any) -> None:
        async def dismiss() -> None:
            with contextlib.suppress(Exception):
                await dialog.dismiss()

        task = asyncio.create_task(dismiss())
        self._helper_tasks.add(task)
        task.add_done_callback(self._helper_tasks.discard)

    def _on_file_chooser(self, chooser: Any) -> None:
        page = self._page
        self._record_audit(
            "file_chooser_blocked",
            self.current_url,
            "File selection is not supported by the action schema. No file was chosen.",
        )

        async def clear() -> None:
            with contextlib.suppress(Exception):
                await chooser.set_files([])

        task = asyncio.create_task(clear())
        self._helper_tasks.add(task)
        task.add_done_callback(self._helper_tasks.discard)

    async def _wait_for_popups(self) -> None:
        pending = [task for task in self._popup_tasks if not task.done()]
        if pending:
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(asyncio.gather(*pending, return_exceptions=True), timeout=3.0)

    async def _wait_dom_ready(self, timeout_ms: int = 3000) -> None:
        page = self._page
        if page is None or page.is_closed():
            return
        with contextlib.suppress(PlaywrightTimeoutError, PlaywrightError):
            await page.wait_for_load_state("domcontentloaded", timeout=timeout_ms)

    async def _verify_current_destination(self) -> str:
        decision = await self.policy.check_url(self.current_url)
        if not decision.allowed:
            raise SafetyViolation(
                f"The browser is not on an allowed destination. {decision.reason}",
                decision.code,
            )
        return decision.url

    @staticmethod
    def _short_error(exc: Exception) -> str:
        text = str(exc).strip().splitlines()[0] if str(exc).strip() else exc.__class__.__name__
        return text[:240]

    # ------------------------------------------------------------------ navigation
    async def _screen_redirects(self, url: str, max_hops: int = 5) -> str:
        """Preflight a navigation or link target without following redirects, checking every hop.

        Playwright request routing does not reliably expose server-side redirect hops before Chromium
        follows them. This preflight closes that gap for top-level navigation and clicked links.
        The browser route guard still blocks subresources, frames and popups.
        """
        current = url
        for _ in range(max_hops + 1):
            decision = await self.policy.check_url(current)
            if not decision.allowed:
                self._record_audit(decision.code, decision.url, decision.reason, resource_type="redirect")
                self._raise_for_audit()
            if self._context is None:
                return decision.url
            try:
                response = await self._context.request.get(
                    decision.url,
                    max_redirects=0,
                    fail_on_status_code=False,
                    timeout=self.settings.navigation_timeout_ms,
                )
            except PlaywrightError:
                # Let the real page navigation report unreachable hosts without following a redirect.
                return decision.url
            try:
                if response.status in {301, 302, 303, 307, 308}:
                    location = response.headers.get("location") or ""
                    if not location:
                        return decision.url
                    next_url = urljoin(decision.url, location)
                    next_decision = await self.policy.check_url(next_url)
                    if not next_decision.allowed:
                        self._record_audit(
                            next_decision.code,
                            next_decision.url,
                            f"A redirect destination is blocked. {next_decision.reason}",
                            resource_type="redirect",
                        )
                        self._raise_for_audit()
                    current = next_decision.url
                    continue
                return decision.url
            finally:
                with contextlib.suppress(Exception):
                    await response.dispose()
        self._record_audit(
            "too_many_redirects",
            current,
            "The URL redirected more than the allowed number of hops.",
            resource_type="redirect",
        )
        self._raise_for_audit()
        return current

    async def goto(self, url: str) -> dict[str, Any]:
        async with self._lock:
            if self._page is None or self._closed:
                raise ActionExecutionError("The browser page is not available.", "browser_unavailable")
            decision = await self.policy.check_url(url, base=self.current_url if self.current_url.startswith("http") else None)
            if not decision.allowed:
                raise SafetyViolation(decision.reason, decision.code)
            self.begin_action_audit()
            safe_url = await self._screen_redirects(decision.url)
            page = self._page
            try:
                response = await page.goto(
                    safe_url, wait_until="domcontentloaded", timeout=self.settings.navigation_timeout_ms
                )
            except PlaywrightError as exc:
                self._raise_for_audit()
                raise ActionExecutionError(
                    f"The page could not be opened: {self._short_error(exc)}", "navigation_failed"
                ) from exc
            await asyncio.sleep(0.15)
            self._raise_for_audit()
            final_url = await self._verify_current_destination()
            title = await self._safe_title()
            return {
                "url": final_url,
                "title": title,
                "httpStatus": response.status if response is not None else None,
            }

    async def go_back(self) -> dict[str, Any]:
        if self._page is None or self._closed:
            raise ActionExecutionError("The browser page is not available.", "browser_unavailable")
        self.begin_action_audit()
        page = self._page
        try:
            response = await page.go_back(wait_until="domcontentloaded", timeout=self.settings.navigation_timeout_ms)
        except PlaywrightError as exc:
            self._raise_for_audit()
            raise ActionExecutionError(
                f"The browser could not go back: {self._short_error(exc)}", "go_back_failed"
            ) from exc
        if response is None:
            raise ActionExecutionError("There is no earlier page in this tab to go back to.", "no_history")
        await asyncio.sleep(0.15)
        self._raise_for_audit()
        final_url = await self._verify_current_destination()
        return {"url": final_url, "title": await self._safe_title(), "httpStatus": response.status}

    async def _safe_title(self) -> str:
        page = self._page
        if page is None or page.is_closed():
            return ""
        try:
            return self.redactor.redact_text((await page.title())[:200])
        except PlaywrightError:
            return ""

    # ------------------------------------------------------------------ observation and frames
    async def observe(self) -> dict[str, Any]:
        async with self._lock:
            page = self._page
            if page is None or page.is_closed():
                raise ActionExecutionError("The browser page is not available for observation.", "browser_unavailable")
            raw: dict[str, Any] | None = None
            last_error: Exception | None = None
            for attempt in range(2):
                try:
                    raw = await page.evaluate(OBSERVATION_JS, {"maxElements": 90, "maxText": 6000})
                    break
                except PlaywrightError as exc:
                    last_error = exc
                    if attempt == 0 and not page.is_closed():
                        await asyncio.sleep(0.25)
            if raw is None:
                raise ActionExecutionError(
                    f"The page could not be observed: {self._short_error(last_error or RuntimeError('unknown'))}",
                    "observation_failed",
                )
            raw = self.redactor.redact_obj(raw)
            raw["securityNotices"] = find_injection_notices(raw.get("visibleText", ""))
            raw.setdefault("viewport", {"width": self.settings.viewport_width, "height": self.settings.viewport_height})
            raw.setdefault("elements", [])
            raw.setdefault("headings", [])
            raw.setdefault("forms", [])
            raw.setdefault("links", [])
            raw.setdefault("buttons", [])
            raw.setdefault("formFields", [])
            return raw

    async def capture_frame(self) -> dict[str, Any] | None:
        """Capture a JPEG frame. Sensitive inputs are covered first; never returns an unmasked frame."""
        async with self._lock:
            page = self._page
            if page is None or page.is_closed() or self._closed:
                return None
            frames = list(page.frames) or [page.main_frame]
            unavailable_reason: str | None = None
            image_bytes: bytes | None = None
            meta: dict[str, Any] = {}
            masked_fields = 0
            try:
                for frame in frames:
                    try:
                        result = await frame.evaluate(MASK_JS)
                    except PlaywrightError:
                        if page.is_closed() or self._closed:
                            return None
                        unavailable_reason = "Sensitive fields could not be masked before capture."
                        break
                    if not isinstance(result, dict) or not result.get("ok"):
                        unavailable_reason = (
                            result.get("reason") if isinstance(result, dict) else None
                        ) or "Sensitive fields could not be masked before capture."
                        break
                    masked_fields += int(result.get("masked") or 0)
                if unavailable_reason is None:
                    try:
                        meta = await page.evaluate(
                            "() => ({ url: String(location.href), title: String(document.title || ''),"
                            " width: window.innerWidth, height: window.innerHeight,"
                            " loading: document.readyState !== 'complete' })"
                        )
                        image_bytes = await page.screenshot(
                            type="jpeg",
                            quality=self.settings.jpeg_quality,
                            full_page=False,
                            timeout=5000,
                            animations="disabled",
                        )
                    except PlaywrightError:
                        if page.is_closed() or self._closed:
                            return None
                        image_bytes = None
            finally:
                for frame in frames:
                    with contextlib.suppress(PlaywrightError, Exception):
                        await frame.evaluate(UNMASK_JS)

            url = self.redactor.redact_text(str(meta.get("url") or self.current_url))
            title = self.redactor.redact_text(str(meta.get("title") or ""))
            width = int(meta.get("width") or self.settings.viewport_width)
            height = int(meta.get("height") or self.settings.viewport_height)
            target = self._clamped_target(width, height)
            loading = bool(meta.get("loading", False))
            if unavailable_reason is not None:
                return {
                    "image": None, "mimeType": "image/jpeg", "width": width, "height": height,
                    "url": url, "title": title, "target": target, "loading": loading,
                    "unavailable": True, "reason": unavailable_reason,
                }
            if image_bytes is None:
                return None
            return {
                "image": base64.b64encode(image_bytes).decode("ascii"),
                "mimeType": "image/jpeg", "width": width, "height": height,
                "url": url, "title": title, "target": target, "loading": loading,
                "maskedFields": masked_fields,
            }

    def _clamped_target(self, width: int, height: int) -> dict[str, int] | None:
        target = self._current_target
        if not target:
            return None
        x = max(0, min(int(target["x"]), width - 1))
        y = max(0, min(int(target["y"]), height - 1))
        w = max(1, min(int(target["width"]), width - x))
        h = max(1, min(int(target["height"]), height - y))
        return {"x": x, "y": y, "width": w, "height": h}

    # ------------------------------------------------------------------ actions
    async def execute(self, action: PlannerAction, observation: dict[str, Any]) -> dict[str, Any]:
        if self._page is None or self._closed:
            raise ActionExecutionError("The browser page is not available.", "browser_unavailable")
        op = action.operation
        if op == Operation.click:
            return await self._click(action, observation)
        if op == Operation.fill:
            return await self._fill(action, observation)
        if op == Operation.select:
            return await self._select(action)
        if op == Operation.scroll:
            return await self._scroll(action)
        if op == Operation.wait:
            await asyncio.sleep((action.amount or 500) / 1000.0)
            return {"waitedMs": action.amount}
        if op == Operation.go_back:
            return await self.go_back()
        if op == Operation.read:
            return await self._read(action, observation, limit=2000, kind="read")
        if op == Operation.extract:
            return await self._read(action, observation, limit=1500, kind="extract")
        if op in {Operation.request_information, Operation.request_approval, Operation.finish}:
            return {}
        raise ActionExecutionError(f"Operation '{op.value}' cannot be executed in the browser.", "unsupported_operation")

    def _locator(self, element_id: str) -> Any:
        if self._page is None:
            raise ActionExecutionError("The browser page is not available.", "browser_unavailable")
        if not element_id or not all(ch.isalnum() or ch in "_-" for ch in element_id):
            raise ActionExecutionError("The element reference is not valid.", "invalid_element")
        return self._page.locator(f'[data-agent-id="{element_id}"]').first

    async def _click(self, action: PlannerAction, observation: dict[str, Any]) -> dict[str, Any]:
        target = find_element(observation, action.target_id)
        if target is None:
            raise ActionExecutionError(
                "That element is not in the current page observation. Use a current element ID.", "invalid_element"
            )
        if target.get("type") == "file":
            raise SafetyViolation(
                "File uploads are not supported by the action schema. No file was selected or uploaded.",
                "file_upload_unsupported",
            )
        locator = self._locator(str(action.target_id))
        page = self._page
        assert page is not None
        self.begin_action_audit()
        href = str(target.get("href") or "")
        if target.get("tag") == "a" and href.startswith(("http://", "https://")):
            await self._screen_redirects(href)
        adoptions_before = self._popup_adoptions
        try:
            await locator.scroll_into_view_if_needed(timeout=self.settings.action_timeout_ms)
            box = await locator.bounding_box(timeout=self.settings.action_timeout_ms)
            if box is not None and float(box.get("width", 0)) > 0 and float(box.get("height", 0)) > 0:
                await self._pointer_click_at(
                    float(box["x"]) + float(box["width"]) / 2.0,
                    float(box["y"]) + float(box["height"]) / 2.0,
                )
            else:
                await locator.click(timeout=self.settings.action_timeout_ms)
        except PlaywrightTimeoutError as exc:
            self._raise_for_audit()
            raise ActionExecutionError(
                f"The control '{target.get('name', 'element')}' could not be clicked in time. It may be covered or disabled.",
                "click_timeout",
            ) from exc
        except PlaywrightError as exc:
            self._raise_for_audit()
            raise ActionExecutionError(
                f"The control '{target.get('name', 'element')}' could not be clicked: {self._short_error(exc)}",
                "click_failed",
            ) from exc

        # Let a popup, redirect or navigation caused by the click settle, then inspect the audit trail.
        await asyncio.sleep(0.25)
        await self._wait_for_popups()
        await self._wait_dom_ready()
        self._raise_for_audit()
        final_url = await self._verify_current_destination()
        return {
            "elementId": target.get("id"),
            "clicked": target.get("name"),
            "url": final_url,
            "title": await self._safe_title(),
            "formSubmission": bool(target.get("submitsForm")),
            "openedNewTab": self._popup_adoptions > adoptions_before,
        }

    async def _fill(self, action: PlannerAction, observation: dict[str, Any]) -> dict[str, Any]:
        target = find_element(observation, action.target_id)
        if target is None:
            raise ActionExecutionError(
                "That field is not in the current page observation. Use a current element ID.", "invalid_element"
            )
        if target.get("submitsForm"):
            raise ActionExecutionError("That element is a button, not a fillable field.", "not_fillable")
        locator = self._locator(str(action.target_id))
        page = self._page
        assert page is not None
        value = action.value or ""
        sensitive = bool(target.get("sensitive"))
        if sensitive and value:
            self.redactor.add_secret(value)
        try:
            center = await self._element_center(locator)
            if center is not None:
                await self._pointer_click_at(center[0], center[1])
            else:
                await locator.click(timeout=self.settings.action_timeout_ms)
            await locator.fill("", timeout=self.settings.action_timeout_ms)
            for index, char in enumerate(value):
                await self._progress()
                await page.keyboard.type(char)
                if index < len(value) - 1:
                    await asyncio.sleep(0.018)
        except ActionExecutionError:
            raise
        except PlaywrightError as exc:
            raise ActionExecutionError(
                f"The field '{target.get('name', 'element')}' could not be filled: {self._short_error(exc)}",
                "fill_failed",
            ) from exc
        return {
            "elementId": target.get("id"),
            "field": target.get("name"),
            "sensitive": sensitive,
            "valueLength": len(value),
        }

    async def _select(self, action: PlannerAction) -> dict[str, Any]:
        locator = self._locator(str(action.target_id))
        option = action.option if action.option is not None else ""
        try:
            center = await self._element_center(locator)
            if center is not None:
                await self._move_pointer(center[0], center[1])
        except ActionExecutionError:
            pass
        try:
            await locator.select_option(label=option, timeout=self.settings.action_timeout_ms)
        except PlaywrightError:
            try:
                await locator.select_option(value=option, timeout=self.settings.action_timeout_ms)
            except PlaywrightError as exc:
                raise ActionExecutionError(
                    f"The option '{option}' could not be selected: {self._short_error(exc)}", "select_failed"
                ) from exc
        return {"elementId": action.target_id, "selectedOption": option}

    async def _scroll(self, action: PlannerAction) -> dict[str, Any]:
        page = self._page
        assert page is not None
        direction = action.direction.value if action.direction else "down"
        amount = int(action.amount or 600)
        try:
            scroll_y = await page.evaluate(
                """(opts) => {
                    const instant = { behavior: 'instant' };
                    if (opts.direction === 'top') window.scrollTo({ top: 0, ...instant });
                    else if (opts.direction === 'bottom') window.scrollTo({ top: document.documentElement.scrollHeight, ...instant });
                    else window.scrollBy({ top: opts.direction === 'up' ? -opts.amount : opts.amount, ...instant });
                    return Math.round(window.scrollY);
                }""",
                {"direction": direction, "amount": amount},
            )
        except PlaywrightError as exc:
            raise ActionExecutionError(f"The page could not be scrolled: {self._short_error(exc)}", "scroll_failed") from exc
        return {"direction": direction, "scrollY": scroll_y}

    async def _read(self, action: PlannerAction, observation: dict[str, Any], limit: int, kind: str) -> dict[str, Any]:
        source = "page"
        name = "page text"
        text = str(observation.get("visibleText") or "")
        if action.target_id:
            target = find_element(observation, action.target_id)
            if target is None:
                raise ActionExecutionError(
                    "That element is not in the current page observation.", "invalid_element"
                )
            locator = self._locator(str(action.target_id))
            try:
                text = await locator.inner_text(timeout=self.settings.action_timeout_ms)
            except PlaywrightError:
                try:
                    text = await locator.input_value(timeout=self.settings.action_timeout_ms)
                except PlaywrightError as exc:
                    raise ActionExecutionError(
                        f"The content of '{target.get('name', 'element')}' could not be read: {self._short_error(exc)}",
                        "read_failed",
                    ) from exc
            source = "element"
            name = str(target.get("name") or "element")
        text = self.redactor.redact_text(str(text or "").strip())
        truncated = len(text) > limit
        return {"source": source, "name": name, "text": text[:limit], "truncated": truncated, "kind": kind}


def resolve_action_target(action: PlannerAction, observation: dict[str, Any]) -> dict[str, Any] | None:
    """Return the observed element for target-based operations, or None."""
    if action.operation in {Operation.click, Operation.fill, Operation.select, Operation.read, Operation.extract}:
        return find_element(observation, action.target_id)
    return None


def resolve_target_bbox(action: PlannerAction, observation: dict[str, Any]) -> dict[str, int] | None:
    return target_from_element(resolve_action_target(action, observation))

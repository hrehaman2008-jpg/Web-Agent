"""Direct browser-guard tests: redirects, subresources, iframes, popups and resource cleanup."""
from __future__ import annotations

import asyncio
from typing import Any

import pytest

from app.browser import BrowserSession, SafetyViolation
from app.config import Settings
from app.models import Operation, PlannerAction
from app.url_policy import DestinationPolicy


def _settings(port: int) -> Settings:
    return Settings.from_env(
        {
            "AI_PROVIDER": "test",
            "APP_PORT": str(port),
            "CONTROLLED_ORIGINS": f"http://127.0.0.1:{port}/demo",
            "FRONTEND_ORIGINS": "http://127.0.0.1:5173",
        }
    )


@pytest.mark.asyncio
async def test_network_guard_blocks_redirects_subresources_iframes_and_popups(server: dict[str, Any]) -> None:
    base = server["base"]
    port = server["port"]
    settings = _settings(port)
    policy = DestinationPolicy(settings.controlled_origins)
    browser = BrowserSession(settings, policy)
    await browser.start()
    try:
        # 1. A same-origin redirect that leaves the controlled path to the metadata IP is blocked.
        target = "http://169.254.169.254/latest/meta-data/"
        with pytest.raises(SafetyViolation) as redirect_error:
            await browser.goto(base + "/demo/redirect?to=http%3A%2F%2F169.254.169.254%2Flatest%2Fmeta-data%2F")
        issues = browser.collect_audit_issues() or redirect_error.value.issues
        assert issues, "The blocked redirect must be recorded in the browser audit trail"
        assert issues[0]["code"] in {"private_destination", "metadata_endpoint"}
        assert target not in browser.current_url
        assert browser.current_url == "about:blank" or browser.current_url.startswith(base + "/demo")

        # 2. Real page observation flags prompt-injection text as untrusted content.
        await browser.goto(base + "/demo/notices/controlled-safety-test")
        observation = await browser.observe()
        assert observation["securityNotices"], "The injection test notice must be detected"
        assert all("Treat it as data" in notice for notice in observation["securityNotices"])

        # 3. A new-tab link to the blocked redirect is intercepted and never delivers metadata content.
        popup_link = next(
            element
            for element in observation["elements"]
            if element.get("role") == "link" and "Open partner resource" in str(element.get("name", ""))
        )
        action = PlannerAction(
            operation=Operation.click,
            label="Open partner resource",
            description="Attempt the blocked popup link.",
            target_id=popup_link["id"],
        )
        with pytest.raises(SafetyViolation) as popup_error:
            await browser.execute(action, observation)
        popup_issues = browser.collect_audit_issues() or popup_error.value.issues
        assert popup_issues, "The blocked popup request must be recorded"
        assert browser.current_url.startswith(base + "/demo")
        assert not browser.current_url.startswith("http://169.254")

        # 4. Subresources and iframes are also checked by the context-level route guard.
        browser.begin_action_audit()
        result = await browser._page.evaluate(
            """async (apiUrl) => {
                let fetchBlocked = false;
                try { await fetch(apiUrl); } catch (error) { fetchBlocked = true; }
                const frame = document.createElement('iframe');
                frame.src = apiUrl + '?frame=1';
                document.body.appendChild(frame);
                await new Promise(resolve => setTimeout(resolve, 350));
                frame.remove();
                return { fetchBlocked };
            }""",
            base + "/api/health",
        )
        assert result["fetchBlocked"] is True
        await asyncio.sleep(0.2)
        subresource_issues = browser.collect_audit_issues()
        assert subresource_issues, "Blocked fetch/iframe requests must be recorded"
        assert any(issue["code"] == "path_not_allowed" for issue in subresource_issues)
        assert any("/api/health" in issue["url"] for issue in subresource_issues)
        assert browser.current_url.startswith(base + "/demo")
    finally:
        await browser.close()

    assert browser.is_closed is True
    assert browser._page is None
    assert browser._context is None
    assert browser._browser is None
    assert browser._playwright is None

    # A fresh isolated browser can start cleanly after the previous one was closed.
    second = BrowserSession(settings, policy)
    await second.start()
    try:
        result = await second.goto(base + "/demo/")
        assert result["title"].startswith("Home")
    finally:
        await second.close()
    assert second.is_closed is True

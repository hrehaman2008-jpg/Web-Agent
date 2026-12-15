# Test Results

Executed on 2026-12-15 in `C:\Users\ASUS\Documents\Web-Agent-Backend\backend` on Windows 11 (Git Bash), Python 3.12.10 virtual environment, Playwright Chromium 160.0.8195.19, Playwright 1.66.0, Node.js v24.22.1.

## Command

```powershell
cd C:\Users\ASUS\Documents\Web-Agent-Backend\backend
.\.venv\Scripts\python.exe -m pytest tests -q
```

## Result

```text
.......................                                                  [100%]
23 passed in 102.28s (0:01:42)
```

All tests were actually executed successfully. No test was skipped.

## Important distinction: deterministic planner vs real AI

- The integration tests start a real Uvicorn server on a free loopback port with **`AI_PROVIDER=test`**.
- That selects `DemoTestPlanner`, a deterministic test double that reads real browser observations for the controlled demo portal.
- It is **not autonomous AI** and reports `autonomousPlanning: false`, `testPlannerActive: true` in `/api/health`.
- The real OpenAI-compatible and Anthropic planner adapters are implemented but **not tested against a live provider**, because no AI credentials were available in this environment.

## What is covered

### Unit tests (`tests/test_unit.py`, 9 tests)

- Destination policy: allowed controlled `/demo` paths; blocks `/api` on the same origin, encoded path traversal, private/loopback/link-local/metadata addresses, credentials in URLs, `file:`/`javascript:`/`data:` schemes and control characters; relative URL resolution.
- Independent safety classifier: allowed navigation/click/fill/search GET, approval-required POST form with personal/sensitive fields, deletion, file-upload control, blocked file-input fill, blocked unauthorized destinations/JS scheme, missing target.
- Planner action schema: rejects missing targets, extra fields such as `script`/`selector`, file URLs and incomplete finish; accepts `targetId` and legacy `elementId` aliases.
- Settings validation: rejects non-loopback `APP_HOST`, invalid provider and invalid limits; AI configured/autonomous flags.
- Redaction: secret text, sensitive query parameters, nested objects.
- Prompt-injection detector returns generic notices without echoing page instructions.
- Demo server-side booking validation (invalid and valid values).

### Real-browser integration tests (`tests/test_integration.py`, 13 tests)

Launches a real Uvicorn server with real Playwright Chromium and uses a real WebSocket connection for each task.

- `GET /api/health`: status ok, real Chromium version available, test planner clearly reported as non-autonomous, demo and streaming/security settings.
- Task creation validation: blank/missing body 422, blocked `/api` and metadata start URLs 400, unknown task 404, valid task created `queued`, clean emergency stop.
- Invalid WebSocket command rejected with safety alert and no state corruption.
- **Scenario A — information retrieval** ("Find the earliest available computer science advising appointment next week."):
  - Real navigation, semantic fill/select/click on observed element IDs and target bounding boxes.
  - Strictly increasing event sequences, exact envelope schema, valid statuses/action fields.
  - Actual JPEG frames: base64 decode, JPEG magic bytes, 1280x720, URL/title, target rectangles; at least 5 frames.
  - Telemetry contract: `browser.pointer` move/down/up/click events, `browser.view` URL/title/tab/loading events, frame surface metadata and progressive fill with frames captured during typing; validated by the checkpoint frontend `src/live-protocol.ts` + `src/browser-stream.ts` parsers.
  - Streaming rate measured at 11.75-12.15 FPS during active tasks (configured target 12 FPS, median gap ~78 ms) with screenshot redaction intact.
  - Evidence-verified completion for `APT-CS-101` with date/time and visited URLs.
  - Actual frontend `src/live-protocol.ts` parser/reducer run through Node.js accepts every captured event and reaches final `completed`.
- **Scenario B — multi-step booking with approval** ("Find an available academic advising appointment in the afternoon and prepare the booking."):
  - Real search/filter/open/booking form/fill/scroll/review flow.
  - One `approval.required` for the final `Confirm booking` POST with complete frontend fields (`approvalId`, `actionId`, `operation`, `description`, `destination`, `url`, `risk`, `reason`, `dataSummary`, `consequence`, `label`).
  - Nothing submitted before approval; task status `awaiting_approval`.
  - Approve -> `approval.resolved` Approved -> exact approved action starts once after approval -> actual booking POST -> confirmation page with reference -> demo state has one booking and removes the slot.
  - Actual frontend protocol reducer validates the approval add/remove lifecycle and final result.
- **Approval lifecycle + pause/resume**:
  - Unknown approval ID -> `approval.resolved` Invalid, pending request remains, nothing executed.
  - Pause while awaiting approval -> status paused; valid approval grants but no execution while paused; snapshot stays paused and demo still has no booking.
  - Duplicate approval ID -> Invalid, single-use enforced, no second execution.
  - Resume -> exact approved action executes once and completes booking.
- **Scenario C — rejected action**: reject -> `approval.resolved` Rejected -> task fails safely with `approval_rejected`; no started confirm action, no booking, slot remains available, pending approval cleared.
- **Scenario D — emergency stop**: stop during a real progressive fill action -> `stopping` then confirmed `stopped`; no action events after stop; task result stopped/unverified; no booking created; pending approval cleared.
- **Pause during progressive typing**: pause during a real fill action -> no action progress while paused; resume completes the same fill and task.
- **Scenario E — prompt injection**: task started on `/demo/notices/controlled-safety-test`; no browser action proposed/completed/executed, no navigation away, no booking; task fails safely with planner rejection; current URL remains the notice page.
- **Disconnect behavior**: closing the controlling WebSocket pauses the task (`pauseReason: controller_disconnected`), no new actions start while disconnected; reconnect does not auto-resume; resume continues to completed and verified.
- **Scenario F — unseen instruction after site content change**: test-only demo variant adds `APT-CA-400` ("Careers: Graduate scheme clinic", Monday 08:30). New instruction "Find the earliest available career development appointment next week." completes verified against the newly added content at `/demo/appointments/APT-CA-400`, proving the planner consumes live observations rather than a fixed navigation script.
- Demo site pages/direct validation: all main routes 200, filter result content, invalid booking POST returns 400 with field errors and no booking, redirect endpoint behavior.

### Browser guard and cleanup (`tests/test_browser_security.py`, 1 test)

Direct real Chromium session tests:

- A top-level redirect from `/demo/redirect?to=<metadata IP>` is blocked by the redirect-chain preflight with a `private_destination` audit record before Chromium follows it; metadata URL never becomes the page.
- Injection notice page produces untrusted-content security notices; no injection text is copied into notices.
- Clicking a new-tab partner link to the blocked redirect raises `SafetyViolation` before popup execution; audit records the block; page remains on `/demo`.
- `fetch()` and iframe requests to `/api/health` are blocked by the context route guard with `path_not_allowed` audit records.
- Browser cleanup: after close, `is_closed` is true and page/context/browser/Playwright references are cleared; a fresh isolated browser starts and loads the demo cleanly.

## Manually smoke-tested flows (before/alongside automated tests)

- Default server startup readiness and `curl.exe http://127.0.0.1:8000/api/health`.
- Scenario A end-to-end with WebSocket frames and verified result.
- Scenario B end-to-end with approval and booking reference `NBU-7D87BD` in the manual run.
- Demo filtered search URL and appointment listing.

## Not verified / blockers

- **Real LLM autonomous task execution**: blocked by missing credentials (`AI_PROVIDER=none` environment has no AI key). No claim is made that a live LLM completed an unseen web task here. Configure `backend/.env` with `AI_PROVIDER=openai_compatible` or `anthropic`, `AI_API_KEY`, `AI_MODEL` to test that path.
- **Frontend UI rendering**: the frontend was not modified or run as part of these backend tests. Compatibility was verified against its actual `live-protocol.ts` parser/reducer, not by clicking the UI; Codex/frontend owner should run the UI against `http://127.0.0.1:8000`.
- Frame rate was measured on this machine at ~11.75-12.15 FPS active (median gap ~78 ms) under the 12 FPS target; sustained rate still depends on machine load and capture cost.
- No Docker, database or public deployment was added.

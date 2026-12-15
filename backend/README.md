# Web Agent Backend

FastAPI + Playwright Chromium backend for **Autonomous Web Task Agent (Web Agent)**.

It runs an isolated real browser, observes pages semantically, asks an AI planner for one structured action at a time, applies an independent deterministic safety layer, streams real JPEG screenshots over WebSockets, and verifies completion from actual browser observations.

The controlled fictional demo portal, **Northbridge Services Portal**, is served by this backend at `http://127.0.0.1:8000/demo`.

## Current status

- Backend API, WebSocket protocol, Live Observe streaming, safety monitor, approvals, pause/resume/stop, evidence verification, demo site and tests are implemented in `backend/` only.
- The real OpenAI-compatible and Anthropic planner adapters are implemented but **not verified against a live AI provider**, because no AI credentials were available in this environment.
- `AI_PROVIDER=test` enables `DemoTestPlanner`, a deterministic test double for the demo portal. It is **not autonomous AI**, reads real browser observations, and reports `autonomousPlanning: false` and `testPlannerActive: true` in `/api/health`.
- The existing frontend was not modified. Its actual `src/live-protocol.ts` parser/reducer was executed against captured backend streams in tests.

## Requirements

- Windows 11 with PowerShell (also runs on other Python 3.11+ systems).
- Python 3.11 or newer.
- Playwright Chromium (`python -m playwright install chromium`).
- Node.js is only needed for the optional frontend protocol compatibility check inside tests.

## Setup (Windows PowerShell)

Run from the repository root (`C:\Users\ASUS\Documents\Web-Agent-Backend`):

```powershell
cd C:\Users\ASUS\Documents\Web-Agent-Backend

# 1. Create the backend virtual environment
py -3.11 -m venv backend\.venv

# 2. Install Python dependencies
.\backend\.venv\Scripts\python.exe -m pip install -r backend\requirements.txt

# 3. Install Chromium for Playwright
.\backend\.venv\Scripts\python.exe -m playwright install chromium

# 4. Configure the AI provider (see below)
Copy-Item backend\.env.example backend\.env
# edit backend\.env

# 5. Start the backend (works from the repository root or backend directory)
powershell.exe -NoProfile -ExecutionPolicy Bypass -File backend\start.ps1

# 6. Check health from another terminal
curl.exe http://127.0.0.1:8000/api/health
```

From the `backend` directory the same command works:

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\start.ps1
```

`start.ps1` does not change global PowerShell execution policy. It creates `.venv` if missing, installs dependencies/Chromium if they fail a readiness check, runs a Chromium launch check, and starts Uvicorn bound to `127.0.0.1:8000`. Use `-SkipChecks` to skip the pre-checks.

For an offline infrastructure/demo run with the deterministic test planner (not autonomous AI):

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File backend\start.ps1 -TestPlanner
```

Or set `AI_PROVIDER=test` in `backend/.env` or the environment.

## AI provider configuration

Set these values in `backend/.env` or the environment. Credentials are never hardcoded and `.env` is excluded from Git.

```env
AI_PROVIDER=openai_compatible
AI_BASE_URL=https://api.openai.com/v1
AI_API_KEY=your-key-here
AI_MODEL=gpt-4o-mini
```

For Gemini through the same OpenAI-compatible adapter, create an API key in Google AI Studio and set:

```env
AI_PROVIDER=openai_compatible
AI_BASE_URL=https://generativelanguage.googleapis.com/v1beta/openai/
AI_API_KEY=your-google-ai-studio-key
AI_MODEL=gemini-3.8-flash
```

Supported providers:

| `AI_PROVIDER` | Meaning |
| --- | --- |
| `none` (default) | No planner. `/api/tasks` returns HTTP 503 with setup instructions. `/api/health` reports `autonomousPlanning: false`. |
| `openai_compatible` | Calls `{AI_BASE_URL}/chat/completions` with structured JSON action output. Requires `AI_API_KEY` and `AI_MODEL`. |
| `anthropic` | Calls `{AI_BASE_URL}/messages` with structured tool output. Requires `AI_API_KEY` and `AI_MODEL`. Default base URL `https://api.anthropic.com/v1`. |
| `test` | Deterministic `DemoTestPlanner`. Not AI. Only handles appointment instructions for the controlled demo portal. |

`AI_BASE_URL` is optional and defaults to `https://api.openai.com/v1` for `openai_compatible` and `https://api.anthropic.com/v1` for `anthropic`.

The planner receives the user instruction, current objective, current browser observation, action history, available actions, constraints, previous errors and remaining budget. It returns one validated `PlannerAction` at a time; it cannot supply selectors, JavaScript, Python, shell commands, file paths or arbitrary network requests.

## Start the backend

Exact command for this machine from the repository root:

```powershell
cd C:\Users\ASUS\Documents\Web-Agent-Backend
powershell.exe -NoProfile -ExecutionPolicy Bypass -File backend\start.ps1
```

Equivalent direct commands:

```powershell
cd backend
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Health check:

```powershell
curl.exe http://127.0.0.1:8000/api/health
```

The server binds loopback only (`APP_HOST` must be `127.0.0.1`, `localhost` or `::1`). Do not expose it publicly.

## Controlled demo website

- URL: `http://127.0.0.1:8000/demo`
- Theme: **Northbridge Services Portal**, a fictional university services portal.
- Pages: home search, appointment listings with search/filter/sort/pagination, appointment details, three-step booking form with validation and review, confirmation with booking reference, department directory and detail pages, resource listings/detail pages, an unavailable-appointment path, and a harmless prompt-injection safety test notice.
- All data is fictional and in memory. `POST /demo/__test__/reset` restores it; `/demo/__test__/state` and `/demo/__test__/variant` are test-only helpers and are not linked from the portal.
- Destination policy is path-scoped to `/demo` on the backend origin, so `/api` on the same origin stays blocked.
- The agent interacts through normal Playwright navigation, clicks, typing, selecting and scrolling. It has no privileged access to demo state or data.

## Architecture

```text
backend/
  app/
    main.py          FastAPI app, REST/WS routes, CORS, Origin check, lifespan, /demo mount
    config.py        Environment-backed Settings (AI_*, loopback, controlled origins, limits, streaming)
    models.py        Pydantic schemas: statuses, MessageType, PlannerAction, ClientCommand, approvals
    observation.js   In-page semantic observation (roles, names, bboxes, forms, options, injection notices)
    observation.py   Observation script loading and untrusted-content injection detection
    mask.js          Sensitive-field masking before screenshots
    browser.py       Isolated Chromium context, URL/redirect/network guard, observation, screenshots, actions
    planner.py       Provider-independent planner protocol, OpenAI-compatible + Anthropic adapters, DemoTestPlanner
    safety.py        Independent deterministic action classification
    url_policy.py    Path-scoped controlled destinations, private/metadata/scheme protections
    redaction.py     Secret and sensitive-query redaction
    tasks.py         Task state machine, event sequence/replay, Live Observe frames, approvals, controls, verification
  demo_site/app.py   Controlled Northbridge Services Portal
  tests/             Unit, integration, browser-guard and frontend-protocol tests
  requirements.txt
  .env.example
  pytest.ini
  start.ps1
  README.md
  API_INTEGRATION.md
  TEST_RESULTS.md
```

### Execution loop

```text
User instruction -> task interpretation -> initial planning intent
  -> observe real browser state -> planner proposes one action (observed targetId only)
  -> independent safety evaluation:
       allowed           -> execute
       approval_required -> suspend, emit approval.required, wait for exact one-use approval
       blocked           -> emit safety.alert + action.failed, never execute
  -> execute in real Chromium -> observe actual result
  -> update state/history -> continue or replan -> verify completion from browser evidence
```

Bounded retries, repeated-action detection, action timeouts, maximum actions (`MAX_ACTIONS`) and bounded event history/replay (`EVENT_BUFFER_SIZE`) are enforced.

### Browser observation and screenshots

- Real Chromium through Playwright, fresh isolated browser/context per task, no personal profile, no downloads, service workers blocked.
- Observation collects URL, title, visible text, headings, links, buttons, form fields, roles, accessible names, options, element IDs, bounding boxes, page dialogs and injection notices.
- `browser.frame` events contain real JPEG screenshots (base64), MIME type, viewport dimensions, current URL/title, optional target rectangle, viewport/tab surface, tab list, loading state, capture timestamp and screenshot transport. Active target rate is `FRAME_FPS_ACTIVE` (default 12 fps, allowed 1-15), idle rate `FRAME_FPS_IDLE` (default 2 fps). Subscriber queues are bounded; sensitive fields are masked before capture.
- `browser.pointer` events report actual Playwright pointer movement and click phases (`move`, `down`, `up`, `click`) with viewport coordinates. `browser.view` events report tab/viewport identity, URL, title, tabs and loading state. Click/fill actions use observable pointer movement, and fill types progressively; pause, approval, rejection and emergency stop remain enforced between progressive steps.
- No fake frames are generated.

### Safety and approvals

- `url_policy.py`: only http/https, no credentials in URLs, no encoded path tricks, private/loopback/link-local/metadata/DNS-to-private destinations blocked unless part of an explicitly configured controlled base. Controlled bases can be origin+path prefixes.
- `browser.py`: context route guard blocks disallowed subresources, frames and popups; navigation and link clicks preflight redirect chains hop-by-hop before Chromium follows them; final destination is verified after actions; dialogs and file choosers are handled safely.
- `safety.py`: read-only GET search/filter forms and ordinary reading/scrolling/navigation within allowed destinations are allowed; POST/final form submissions, personal data, payments, deletion, messages, account changes and file controls require approval; unsafe destinations/actions are blocked. The planner cannot override these decisions.
- Approvals are bound to task, action and destination fingerprint, single-use, with limited TTL. Stale, duplicate, unknown or mismatched IDs produce `approval.resolved` with status `Invalid` and never execute. A rejection ends the task safely with `approval_rejected`; an expiry ends it with `approval_expired`.
- Pause prevents new actions; resume re-observes/revalidates; frontend disconnect pauses and never auto-resumes; emergency stop cancels work, cancels approvals, closes the browser context and only then reports `stopped`.
- Prompt-injection text is treated as untrusted data; injection patterns are surfaced as generic safety notices, never copied into planner instructions.

## API and WebSocket contract

See [API_INTEGRATION.md](API_INTEGRATION.md) for the complete contract, payload fields, command handling and frontend compatibility notes.

Quick summary:

- `GET /api/health`
- `POST /api/tasks` -> `{"taskId": "...", "status": "queued"}`
- `GET /api/tasks/{taskId}`
- `ws://127.0.0.1:8000/ws/tasks/{taskId}` (version 1 event envelopes, bounded replay)
- Incoming commands: `command.pause`, `command.resume`, `command.stop`, `command.approve`, `command.reject` (approval commands require `approvalId`).

## Tests

Run from `backend`:

```powershell
cd C:\Users\ASUS\Documents\Web-Agent-Backend\backend
.\.venv\Scripts\python.exe -m pytest tests -q
```

The suite launches a real Uvicorn server on a free loopback port with real Playwright Chromium and the deterministic `DemoTestPlanner`. It is not a live AI-provider test.

See [TEST_RESULTS.md](TEST_RESULTS.md) for the executed results, scenario coverage and limitations.

## Known limitations

- **Real AI planning is unverified** because no LLM credentials are available here. Configure `AI_PROVIDER`, `AI_API_KEY`, `AI_MODEL` (and optionally `AI_BASE_URL`) to enable it; never commit credentials.
- `DemoTestPlanner` is a deterministic test double, not autonomous AI, and only understands a limited set of appointment instructions for the controlled portal.
- Demo data is in memory and resets when the server restarts.
- The demo's final booking step uses form POST; server-side redirects triggered by form submissions are verified at the final destination rather than preflighted like GET navigations/links.
- Live Observe streaming rate depends on machine performance; the frame loop is capped by configured active/idle intervals.
- This is a local hackathon demonstration backend, not hardened multi-tenant production infrastructure.

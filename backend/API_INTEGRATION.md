# API and Frontend Integration Contract

Verified against the frontend branch `origin/feature/live-observe-frontend` at commit `bfa3aa6e40916a5589328360c810c151ec603d8c` (`src/live-protocol.ts`, `src/live-session.ts`).

Base URL: `http://127.0.0.1:8000`
WebSocket base: `ws://127.0.0.1:8000`

The backend binds loopback only. CORS allows configured local frontend origins. Browser WebSocket connections must send an allowed `Origin`; non-browser clients may omit `Origin`.

## REST endpoints

### `GET /api/health`

Returns real readiness, including a real Chromium launch/close check and AI configuration status.

Important fields:

```json
{
  "status": "ok",
  "service": "Web Agent backend",
  "version": "1.0.0",
  "time": "ISO-8601",
  "ai": {
    "provider": "none | openai_compatible | anthropic | test",
    "configured": false,
    "autonomousPlanning": false,
    "model": null,
    "baseUrl": null,
    "reason": "AI_PROVIDER is not configured...",
    "testPlannerActive": false
  },
  "browser": {
    "available": true,
    "engine": "playwright-chromium",
    "version": "Chromium version",
    "headless": true,
    "isolatedContexts": true,
    "error": null
  },
  "demo": {
    "name": "Northbridge Services Portal (controlled fictional demo)",
    "url": "http://127.0.0.1:8000/demo",
    "prefix": "/demo",
    "controlledDestinations": ["http://127.0.0.1:8000/demo", "http://localhost:8000/demo"]
  },
  "streaming": {
    "frameMimeType": "image/jpeg",
    "base64": true,
    "activeFps": 4,
    "idleFps": 1,
    "jpegQuality": 70,
    "viewport": {"width": 1280, "height": 720},
    "boundedSubscriberQueue": 120
  },
  "limits": {
    "maxActions": 20,
    "maxRetriesPerAction": 2,
    "maxPlannerAttempts": 2,
    "approvalTtlSeconds": 180,
    "eventBufferSize": 500
  },
  "security": {
    "bindAddress": "127.0.0.1:8000",
    "loopbackOnly": true,
    "frontendOrigins": ["..."],
    "controlledDestinations": ["..."],
    "privateNetworkBlockedByDefault": true
  }
}
```

`status` is `"degraded"` only if Chromium readiness fails.

### `POST /api/tasks`

Request:

```json
{
  "instruction": "Find the earliest available computer science advising appointment next week.",
  "startUrl": "http://127.0.0.1:8000/demo"
}
```

`startUrl` is optional / may be `null`; when omitted or null the configured controlled demo URL is used. Any supplied start URL is validated by the destination policy before a task is created.

Success `200`:

```json
{"taskId": "task-0123456789ab", "status": "queued"}
```

Error responses:

- `400`: start URL is blocked/not allowed.
- `422`: request validation failed (blank instruction, unknown fields, too long).
- `503`: no AI planner is configured (`AI_PROVIDER=none`, or missing key/model). The detail contains setup instructions.

The frontend currently only surfaces generic HTTP errors, so a 503 appears as an unavailable backend; configure the provider or use the documented test switch for offline demos.

### `GET /api/tasks/{taskId}`

Returns a snapshot for reconciliation and reconnects:

```json
{
  "taskId": "...",
  "status": "queued | running | paused | awaiting_approval | stopping | stopped | completed | failed",
  "instruction": "...",
  "startUrl": "...",
  "sequence": 12,
  "createdAt": "ISO-8601",
  "updatedAt": "ISO-8601",
  "currentUrl": "http://127.0.0.1:8000/demo/...",
  "pageTitle": "...",
  "pauseReason": "user_requested | controller_disconnected | null",
  "actionsUsed": 3,
  "maxActions": 20,
  "pendingApproval": {
    "approvalId": "approval-01",
    "actionId": "action-07",
    "operation": "click",
    "description": "...",
    "destination": "http://127.0.0.1:8000/demo/book/APT-AA-202/confirm",
    "risk": "personal_data_submission",
    "reason": "...",
    "dataSummary": "Full name, Student email, Student ID, Study programme, Reason for visit",
    "consequence": "...",
    "expiresAt": "ISO-8601",
    "status": "pending"
  },
  "approvals": [],
  "result": { "...": "task.result payload or null" },
  "error": { "...": "task.error payload or null" },
  "events": ["bounded non-frame event history"]
}
```

`404` for an unknown task ID.

## WebSocket endpoint

```text
ws://127.0.0.1:8000/ws/tasks/{taskId}
```

- Unknown task or disallowed browser `Origin` -> close code `1008`.
- On connect, bounded non-frame history is replayed in sequence order; live frames/events continue after replay. Subscriber queues are bounded and drop oldest frames if needed.
- The frontend parser ignores events with `sequence <= cursor`; backend replay/live transitions are ordered and unique.

### Event envelope

```json
{
  "version": 1,
  "taskId": "task-...",
  "sequence": 1,
  "timestamp": "2026-12-15T12:00:00.000Z",
  "type": "task.status",
  "payload": {}
}
```

`sequence` is a strictly increasing integer per task. `timestamp` is ISO-8601 UTC.

Supported `type` values (exact frontend set):

```text
task.status
action.proposed
action.started
action.completed
action.failed
browser.frame
browser.pointer
browser.view
safety.alert
approval.required
approval.resolved
task.result
task.error
```

### `task.status` payload

`status` is one of the exact frontend statuses:

```text
queued, planning, running, paused, awaiting_approval, stopping, stopped, completed, failed
```

Payload includes `status`, `label`, `description`; paused statuses add `reason` (`user_requested` or `controller_disconnected`).

### Action events (`action.proposed`, `action.started`, `action.completed`, `action.failed`)

Payload fields:

```json
{
  "actionId": "action-03",
  "parentActionId": null,
  "operation": "click",
  "label": "Open the booking form",
  "description": "Opening the multi-step booking form...",
  "url": "http://127.0.0.1:8000/demo/book/APT-AA-202",
  "result": null,
  "targetId": "e12",
  "targetName": "Book this appointment",
  "target": {"x": 100, "y": 200, "width": 180, "height": 42}
}
```

- `result` is populated on completion/failure (for example `{"status": "blocked", "approved": false, "code": "...", "error": "..."}`).
- `target` is the observed element bounding box in viewport pixels when available.
- Fill events include a sanitized `dataSummary`; sensitive values are never included.
- Operations come from the strict allowlist: `navigate`, `click`, `fill`, `select`, `scroll`, `read`, `extract`, `wait`, `go_back`, `request_information`, `request_approval`, `finish`.

### `browser.frame` payload

```json
{
  "image": "base64-encoded JPEG",
  "mimeType": "image/jpeg",
  "width": 1280,
  "height": 720,
  "url": "http://127.0.0.1:8000/demo/...",
  "title": "Current page title",
  "target": {"x": 100, "y": 200, "width": 120, "height": 40},
  "viewportId": "main",
  "tabId": "tab-1",
  "activeTabId": "tab-1",
  "tabs": [{"id": "tab-1", "title": "Current page title", "url": "http://127.0.0.1:8000/demo/..."}],
  "loading": false,
  "capturedAt": "2026-12-15T12:00:00.000Z",
  "transport": "screenshots"
}
```

`image` is a real Playwright JPEG screenshot, base64 encoded. `target` may be `null`. Sensitive fields are masked before capture; if masking cannot be confirmed, the frame carries `image: null`, `unavailable: true` and a `reason`. Frames are not stored in replay history. The active target rate is 12 fps (allowed 1-15), idle 2 fps.

### `browser.pointer` and `browser.view` payloads

`browser.pointer` matches the frontend `readPointer` contract: `viewportId`, `tabId`, numeric `x`/`y`, boolean `visible`, `phase` (`move`, `down`, `up`, `click`) and ISO `timestamp`. Coordinates come from actual Playwright mouse movement/click events.

`browser.view` matches `readBrowserView`: `viewportId`, `tabId`, `activeTabId`, `title`, `url`, `tabs` (each `{id, title, url}`) and boolean `loading`. View events are emitted when the surface state changes (URL, title, tabs, loading). Popup adoption increments `tabId`.

### `safety.alert` payload

`category` is one of the exact frontend categories:

```text
blocked, attention_required, approval_required, failed, informational, allowed
```

Payload includes `category`, `severity` (same value), `code`, `label`, `description`, `message`, and optionally `operation`, `url`, `actionId`, `issues`, `targetId`.

Used for blocked actions/requests, planner output rejections, invalid commands and browser-guard violations.

### `approval.required` payload

```json
{
  "approvalId": "approval-01",
  "actionId": "action-15",
  "operation": "click",
  "label": "Approval required: Confirm the booking",
  "description": "Submitting the reviewed booking...",
  "destination": "http://127.0.0.1:8000/demo/book/APT-AA-202/confirm",
  "url": "http://127.0.0.1:8000/demo/book/APT-AA-202/confirm",
  "risk": "personal_data_submission",
  "reason": "This action would send the entered personal information to the website.",
  "dataSummary": "Full name, Student email, Student ID, Study programme, Reason for visit",
  "consequence": "Sends the entered personal information to the website.",
  "expiresAt": "ISO-8601",
  "target": {"x": 989, "y": 657, "width": 169, "height": 42}
}
```

The task status becomes `awaiting_approval` and no browser action starts until a valid approval is received.

### `approval.resolved` payload

```json
{
  "approvalId": "approval-01",
  "actionId": "action-15",
  "operation": "click",
  "approved": true,
  "valid": true,
  "decision": "approved | rejected | expired | invalidated | invalid",
  "status": "Approved | Rejected | Expired | Cancelled | Invalid",
  "label": "Approval approved",
  "description": "...",
  "destination": "http://127.0.0.1:8000/demo/book/APT-AA-202/confirm",
  "url": "http://127.0.0.1:8000/demo/book/APT-AA-202/confirm"
}
```

- Approvals are single-use and bound to the task, action and destination fingerprint.
- Unknown/mismatched ID -> `status: "Invalid"`; pending request remains pending.
- Duplicate/stale ID -> `status: "Invalid"`; no execution.
- Expired -> `status: "Expired"`; task fails safely with `approval_expired`.
- Rejected -> `status: "Rejected"`; task fails safely with `approval_rejected`; no submission.
- Emergency stop invalidates pending approvals -> `status: "Cancelled"`.
- After approval, the browser state and destination are revalidated immediately before execution. Approved actions never execute while paused or without a controlling frontend.

### `task.result` payload

Includes `taskId`, `status` (`completed`, `failed`, or `stopped`), `result` text, `summary`, `verified` boolean, `verificationStatus` (`verified`, `partial`, `unverified`, `failed`, `rejected`, `expired`, `stopped`), `partial`, `evidence`, `visitedUrls`, `pages`, `actions`, `approvals`, and timing/metrics fields.

Completion is not accepted on the planner's claim alone: `finish` evidence phrases are checked against the current real browser observation. Scenario A and B results include verified phrases and actual URLs.

### `task.error` payload

Includes `code`, `status`, `message`, `description`, `result`, `retryable` (for example planner rejection, retry limit, approval rejection/expiry, planner not configured, max actions).

## Incoming WebSocket commands

Send JSON text messages:

```json
{"type": "command.pause"}
{"type": "command.resume"}
{"type": "command.stop"}
{"type": "command.approve", "approvalId": "approval-01"}
{"type": "command.reject", "approvalId": "approval-01"}
```

- `command.approve` / `command.reject` require a non-empty `approvalId`.
- Invalid JSON/schema produces a `safety.alert` with code `invalid_command`; the command is ignored.
- Unknown IDs / wrong task produce `approval.resolved` with status `Invalid` and do not execute anything.
- `command.pause`: prevents new actions; preserves task state.
- `command.resume`: re-observes/revalidates and continues; ignored if not paused or if no controller is connected.
- `command.stop`: emergency stop; cancels active work and pending approvals, closes the isolated browser context, emits `stopping` then confirmed `stopped`, then `task.result`. No action events occur after confirmed stop.
- Disconnecting the last WebSocket controller pauses the task with `pauseReason: "controller_disconnected"`. Reconnecting does not auto-resume; the frontend must send `command.resume`. Pending approvals remain pending until approved/rejected/cancelled.

## Frontend compatibility verification

The backend test suite extracts the actual frontend `src/live-protocol.ts` from `origin/feature/live-observe-frontend` and runs its `newLiveTask`, `parseMessage`, `readFrame` and `reduceMessage` with Node.js against captured backend WebSocket streams from Scenario A (information retrieval, frames) and Scenario B (booking with approval). This checks envelope fields, sequence ordering, frame parsing, action reduction, approval add/remove, safety categories, result/error handling and final status consistency with the real frontend code, not a hand-written approximation.

No frontend files were modified. No frontend integration changes were required for this backend contract.

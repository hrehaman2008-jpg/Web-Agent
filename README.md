# Autonomous Web Task Agent

Web Agent is a local frontend preview for an accessible web task agent. The home screen follows the supplied reference, with a task composer and an expandable execution route.

## Run locally

From this folder, using Node.js 20.19 or newer:

```sh
npm ci
npm run dev
```

Vite prints the local address, normally http://127.0.0.1:5173. To build and serve the production version:

```sh
npm run build
npm run preview
```

## Try the preview

- **Register** finds a free AI workshop, compares sample events, asks for a workshop and reminder preference, and waits for approval before verifying a demo receipt.
- **Compare** filters sample laptops by price and memory and shows a rejected branch.
- **Search** summarises sample renewable-energy briefings.
- **Fill a form** asks for a programme, then waits for approval before simulating submission.
- **Help → Try recovery** shows an unavailable page and a partial result from an alternate archive.

Choose a shortcut to fill the composer, then press Enter or select the arrow. Use Shift+Enter for a new line. Select a route node to inspect its reasoning and evidence. Activity keeps finished and stopped routes in the current browser.

The Assist accessibility workspace offers Voice, Listen, Simplify and Guided Assistance. Voice and playback use browser speech capabilities. Availability depends on browser support, device permissions and installed voices. The editable transcript and visible announcements remain available throughout. Preferences store high contrast, text size, reduced motion, speech speed, spoken progress and the completion notice locally.

## Assist and hands-free controls

Open **Assist · Accessibility** to use Voice, Listen, Simplify or Guided Assistance. Voice commands also have a text fallback. Try “Find a free AI workshop”, “Read my options”, “Select the first option”, “Where am I?”, “What happens next?”, “Describe page”, “Inspect”, “Repeat that”, “Pause the task”, “Continue”, “Stop everything”, and “Go home”.

During review, choose Approve or Reject on the screen. For voice, “Approve” reads the proposed action. A separate, confidently recognised “Confirm simulated submission” is required to proceed. If your browser does not report sufficient confidence, use the text command or keyboard confirmation. Recognition is suspended while the agent speaks.

Listen and Simplify offer three information levels. Guided Assistance uses actual task checkpoints in the workshop and college registration simulations. The route also has a static text view. Preferences are saved locally.

## Live Observe

Select **Live** in the navigation mode switch to start a real backend task. The switch stays fixed while a task is active. Demo remains the default and uses the local simulation. Live mode accepts a free-form instruction and optional starting URL. Use **Watch Agent** to show or minimise the read-only browser without changing the task. The Activity Feed and Safety Monitor open beside the browser and keep an approval accessible during inspection. The task state and Emergency Stop remain available while you switch panels. Pause, Resume, and Stop also work from Assist Voice.

The default backend origin is `http://127.0.0.1:8000`. To use another backend, set `VITE_BACKEND_URL` in `.env.local` (the earlier `VITE_AGENT_BASE_URL` is a fallback) and restart Vite. The backend must allow the frontend origin for HTTP requests and accept its WebSocket origin. For an HTTPS deployment, use a compatible secure backend endpoint.

### Observation handoff for Freebuff

The running backend advertises JPEG screenshots at 4 FPS while active and 1 FPS while idle. The observer labels this **Reduced-rate observation** and shows measured rendered FPS and frame age. A future low-latency Chromium screencast can use the existing version 1 `browser.frame` envelope and send optional `transport: "screencast"`, `capturedAt` (ISO timestamp or Unix milliseconds), `viewportId`, and `tabId`. Keep the fallback unchanged when those fields are absent. Prefer ~15–30 FPS and adapt capture size/quality upstream to load. The frontend drops superseded frames and scales its backing canvas to the displayed size without sending any new commands.

These are optional additions proposed for coordination; current task and approval messages and commands remain the same.

- **browser.pointer** sends actual source-pixel `x`, `y`, explicit `visible`, `phase` (move, down, up, click), the `viewportId` and `tabId` of the observed frame, and an optional `timestamp`. A frame can carry a `pointer` snapshot of the same shape, or null to clear the overlay. Send down and up independently where possible. Keep pointer and frame timestamps close and on the same server clock.
- **browser.view** sends reported `url`, `title`, `loading`, `viewportId`, `activeTabId`, and optional `tabs` entries with `id`, `title`, and `url`. Emit view changes on real navigation and tab activation. Include matching IDs on frames and pointers, or omit tab telemetry entirely for older browsers. The viewer holds mismatched frames until the active surface is available.
- Cursor tracking, tab chrome, loading, and click feedback only render when the backend supplies their corresponding state. The viewer does not derive them from target rectangles, predicted actions, or typed input.

### Backend handoff

- The frontend checks `GET /api/health`, posts `{ instruction, startUrl }` to `POST /api/tasks`, and connects to `/ws/tasks/{taskId}`. Use `null` when no starting URL is provided. Creation must return `{ taskId, status }`. The frontend also reads `GET /api/tasks/{taskId}` for status reconciliation.
- Send version 1 JSON envelopes with the same task ID and strictly increasing task-scoped sequence numbers, including frames. Use ISO timestamps. The frontend keeps separate watermarks for frames and other events, so a fresh high-rate frame cannot suppress missed action events on reconnect. Duplicate and out-of-order messages within each stream are ignored. Replay missed non-frame events at their original sequence numbers. `GET /api/tasks/{taskId}` can reconcile status, pending approvals, results and its bounded event history. Events absent from both the snapshot and the WebSocket remain unknown.
- Send browser frame bytes as base64 without a data-URL prefix. The renderer supports JPEG, PNG, and WebP. Width, height, and target coordinates use source pixels. The latest frame stays visible after a disconnect and is labelled as such. Browser content is displayed as a screenshot.
- Send a unique approval ID with the destination, data summary, consequence, and reason or risk classification. Use an explicit value such as “None” if a field is inapplicable. Approval and rejection are sent once per ID in the current session. The backend resolves the decision and should enforce idempotency and task ownership. No approval is resent on reconnect.
- Pause, resume, and stop requests are acknowledged by backend status events. A stop is shown as complete only after a `stopped` status event or snapshot. If the connection drops before confirmation, the user can request Stop again after reconnecting. Emergency Stop cannot undo completed actions.
- Activity and route history stay in browser memory, bounded to the latest 250 events and 96 actions. After a disconnect, the controls wait for a pending approval in an authoritative task snapshot or a new approval event. The frontend honours the backend’s approval deadline when it is present. Previously sent decisions remain locked by approval ID. Automatic socket reconnect backs off for five attempts before manual retry. Live event data stays in memory for the current browser session. The existing saved history continues to cover simulated tasks. The frontend does not perform browser actions or make safety decisions.

### Integration checklist

| Area | Confirmed from the backend workspace | Still to verify with Freebuff |
| --- | --- | --- |
| Tasks and commands | The live frontend created controlled tasks over HTTP and received WebSocket and snapshot updates. Pause, Resume and Emergency Stop received backend acknowledgements. | Live approval and rejection still need a booking task that reaches review. The frontend recognises planning if it is added to the wire protocol. |
| Readiness | The running /api/health returns planner fields under ai, browser.available, and the controlled demo URL under demo.url. Capabilities remain unknown when fields are absent. | Validate health with a configured real AI provider. The local backend is using the deterministic test planner. |
| Frames | Actual JPEG frames rendered from the running Chromium service. The frontend also understands viewport metadata and unavailable frames. | Target alignment and unavailable-frame rendering passed the mock fixture; test them across other real viewport sizes. |
| Reconnect and approvals | The running task snapshot includes events and pending approval state. The schema requires approvalId for approve and reject. | Replay and approval decisions passed the mock fixture. Retest real reconnection and approvals after the booking planner reaches review. |
| Results and controlled site | The task implementation now provides visited pages, observed evidence, explicit verification and partial outcomes. The frontend displays verification only when the backend supplies evidence and reports verification. | The running backend advertises the controlled Northbridge portal at http://127.0.0.1:8000/demo. Real AI quality and production endpoints remain outside this demo verification. |

The redesign was checked against the running Northbridge portal with the deterministic test planner. A read-only advising lookup completed with real Chromium frames and reported click, field-fill, and selection actions. A separate task reached real approval review alongside the browser and acknowledged Emergency Stop. The current backend did not provide cursor or tab telemetry, continuous scrolling, or character-by-character typing data. Those behaviors require the observation handoff above. Approval and rejection commands are covered by the fixture suite.

Run `npm test` for isolated protocol fixtures. For the browser fixture harness, build first and run `npm run test:browser` with Playwright installed and Chrome available. Set `WEB_AGENT_PLAYWRIGHT` and `WEB_AGENT_AXE` to resolve the test packages from an external directory if needed. `WEB_AGENT_CHROME` can point to a Chrome executable. The harness intercepts HTTP and WebSocket messages and never starts a browser-agent backend.

## Simulation and integration

The fixtures in `src/engine.ts` simulate page exploration, searches, form preparation, alternate routes, evidence and verification. The browser panel displays sample content. A supplied website address labels the route without being opened. Unsupported instructions produce an explanation.

The route chart, transcript, inspector and history use the same `AgentEvent` records. A production integration would replace the timed transitions with an API or event stream, connect browser previews and evidence to the engine, and send input, pause, stop and approval actions through the same task lifecycle. History and preferences currently use browser storage.

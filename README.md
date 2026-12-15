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

Select **Live · backend required** in the composer to start a real backend task. Demo remains the default and uses the local simulation. Live mode accepts a free-form instruction and optional starting URL. Use **Observe** for the browser stream, **Activity Feed** for backend events, and **Safety Monitor** for decisions and approvals. These panels open one at a time. The task state and Emergency Stop remain available while you switch panels. Pause, Resume, and Stop also work from Assist Voice.

The default backend origin is `http://127.0.0.1:8000`. To use another backend, set `VITE_AGENT_BASE_URL` in `.env.local` and restart Vite. The backend must allow the frontend origin for HTTP requests and accept its WebSocket origin. For an HTTPS deployment, use a compatible secure backend endpoint.

### Backend handoff

- The frontend checks `GET /api/health`, posts `{ instruction, startUrl }` to `POST /api/tasks`, and connects to `/ws/tasks/{taskId}`. Use `null` when no starting URL is provided. Creation must return `{ taskId, status }`. The frontend also reads `GET /api/tasks/{taskId}` for status reconciliation.
- Send version 1 JSON envelopes with the same task ID and strictly increasing task-scoped sequence numbers, including frames. Use ISO timestamps. Duplicate, out-of-order, mismatched, or invalid messages are ignored. To recover missed feed items, replay events with their original sequence when reconnecting. A status snapshot updates the task status but does not invent missing events.
- Send browser frame bytes as base64 without a data-URL prefix. The renderer supports JPEG, PNG, and WebP. Width, height, and target coordinates use source pixels. The latest frame stays visible after a disconnect and is labelled as such. Browser content is displayed as a screenshot.
- Send a unique approval ID with the destination, data summary, consequence, and reason or risk classification. Use an explicit value such as “None” if a field is inapplicable. Approval and rejection are sent once per ID in the current session. The backend resolves the decision and should enforce idempotency and task ownership. No approval is resent on reconnect.
- Pause, resume, and stop requests are acknowledged by backend status events. A stop is shown as complete only after a `stopped` status event or snapshot. If the connection drops before confirmation, the user can request Stop again after reconnecting. Emergency Stop cannot undo completed actions.
- Live event data stays in memory for the current browser session. The existing saved history continues to cover simulated tasks. The frontend does not perform browser actions or make safety decisions.

## Simulation and integration

The fixtures in `src/engine.ts` simulate page exploration, searches, form preparation, alternate routes, evidence and verification. The browser panel displays sample content. A supplied website address labels the route without being opened. Unsupported instructions produce an explanation.

The route chart, transcript, inspector and history use the same `AgentEvent` records. A production integration would replace the timed transitions with an API or event stream, connect browser previews and evidence to the engine, and send input, pause, stop and approval actions through the same task lifecycle. History and preferences currently use browser storage.


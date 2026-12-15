// Runs the real checkpoint frontend protocol modules against captured backend events.
// Usage: node frontend_protocol_runner.mjs <live-protocol.ts> <browser-stream.ts> <events.json>
import fs from 'node:fs'
import { pathToFileURL } from 'node:url'

const [protocolPath, streamPath, eventsPath] = process.argv.slice(2)
if (!protocolPath || !streamPath || !eventsPath) {
  console.error('usage: node frontend_protocol_runner.mjs <live-protocol.ts> <browser-stream.ts> <events.json>')
  process.exit(1)
}
const data = JSON.parse(fs.readFileSync(eventsPath, 'utf8'))
const taskId = data.taskId
const messages = data.messages

const mod = await import(pathToFileURL(protocolPath).href)
const stream = await import(pathToFileURL(streamPath).href)
let task = mod.newLiveTask(taskId, 'captured backend task', null, 'queued')
let cursor = -1
let frames = 0
let unavailableFrames = 0
let actionEvents = 0
let approvalsRequired = 0
let approvalsResolved = 0
let maxPendingApprovals = 0
let safetyAlerts = 0
let pointerEvents = 0
let pointerPhases = []
let viewEvents = 0
let loadingSeen = false
let lastView = null
const statusTransitions = []

for (const item of messages) {
  const msg = mod.parseMessage(JSON.stringify(item), taskId, cursor)
  if (!msg) {
    console.error(`parseMessage rejected sequence=${item.sequence} type=${item.type}`)
    process.exit(2)
  }
  cursor = msg.sequence
  if (msg.type === 'browser.frame') {
    if (msg.payload.image === null && msg.payload.unavailable === true && typeof msg.payload.reason === 'string') {
      const surface = stream.surfaceOf(msg.payload)
      if (!surface.viewportId || !surface.tabId || !Number.isFinite(stream.timestamp(msg.payload.capturedAt))) {
        console.error(`unavailable frame sequence=${msg.sequence} has invalid surface metadata`)
        process.exit(9)
      }
      unavailableFrames += 1
      continue
    }
    const frame = mod.readFrame(msg.payload)
    if (!frame) {
      console.error(`readFrame rejected sequence=${msg.sequence}`)
      process.exit(3)
    }
    const surface = stream.surfaceOf(msg.payload)
    if (!surface.viewportId || !surface.tabId) {
      console.error(`frame sequence=${msg.sequence} has no viewport/tab surface`)
      process.exit(9)
    }
    if (!Number.isFinite(stream.timestamp(msg.payload.capturedAt))) {
      console.error(`frame sequence=${msg.sequence} has no valid capturedAt`)
      process.exit(10)
    }
    frames += 1
    continue
  }
  if (msg.type === 'browser.pointer') {
    const pointer = stream.readPointer(msg.payload, stream.surfaceOf(msg.payload), Date.parse(msg.timestamp))
    if (!pointer) {
      console.error(`readPointer rejected sequence=${msg.sequence}`)
      process.exit(11)
    }
    pointerEvents += 1
    if (!pointerPhases.includes(pointer.phase)) pointerPhases.push(pointer.phase)
    continue
  }
  if (msg.type === 'browser.view') {
    const view = stream.readBrowserView(msg.payload)
    if (!view.viewportId || !view.tabId || !view.activeTabId || !view.tabs.length) {
      console.error(`readBrowserView returned incomplete surface at sequence=${msg.sequence}`)
      process.exit(12)
    }
    viewEvents += 1
    if (typeof view.loading === 'boolean') loadingSeen = true
    lastView = view
    continue
  }
  const beforeStatus = task.status
  task = mod.reduceMessage(task, msg)
  if (task.status !== beforeStatus) statusTransitions.push(task.status)
  if (msg.type.startsWith('action.')) actionEvents += 1
  if (msg.type === 'approval.required') {
    approvalsRequired += 1
    maxPendingApprovals = Math.max(maxPendingApprovals, task.approvals.length)
  }
  if (msg.type === 'approval.resolved') {
    approvalsResolved += 1
    if (msg.payload.approvalId && task.approvals.some((item) => item.id === msg.payload.approvalId)) {
      console.error(`approval ${msg.payload.approvalId} was not removed after approval.resolved`)
      process.exit(6)
    }
  }
  if (msg.type === 'safety.alert') safetyAlerts += 1
}

const terminal = [...messages].reverse().find((item) => item.type === 'task.result')
const finalStatus = terminal?.payload?.status
if (!finalStatus) {
  console.error('No task.result was captured')
  process.exit(4)
}
if (task.status !== finalStatus) {
  console.error(`Frontend task status ${task.status} does not match backend task.result status ${finalStatus}`)
  process.exit(5)
}
if (cursor !== messages[messages.length - 1].sequence) {
  console.error('Cursor did not advance to the final backend sequence')
  process.exit(7)
}
if (task.approvals.length !== 0) {
  console.error('Terminal frontend task still has pending approvals')
  process.exit(8)
}

console.log(JSON.stringify({
  frames,
  unavailableFrames,
  actionEvents,
  approvalsRequired,
  approvalsResolved,
  maxPendingApprovals,
  safetyAlerts,
  pointerEvents,
  pointerPhases,
  viewEvents,
  loadingSeen,
  lastView,
  taskStatus: task.status,
  finalStatus,
  cursor,
  entries: task.entries.length,
  actions: task.actions.length,
  result: task.result?.summary ?? '',
  error: task.error,
  statusTransitions,
}))

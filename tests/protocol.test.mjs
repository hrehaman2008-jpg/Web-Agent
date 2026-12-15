// Mock protocol fixtures only. This suite never contacts or starts a backend.
import test, { after } from 'node:test'
import assert from 'node:assert/strict'
import { createServer } from 'vite'

const vite = await createServer({ configFile: false, server: { middlewareMode: true, watch: null, ws: false }, appType: 'custom' })
after(() => vite.close())
const p = await vite.ssrLoadModule('/src/live-protocol.ts')
const api = await vite.ssrLoadModule('/src/backend-client.ts')
const stream = await vite.ssrLoadModule('/src/browser-stream.ts')
const id = 'test-fixture-task'
const stamp = '2026-01-01T12:00:00.000Z'
const event = (sequence, type, payload) => ({ version: 1, taskId: id, sequence, type, timestamp: stamp, payload })
const run = () => p.newLiveTask(id, 'Test fixture instruction', null, 'queued')

test('backend paths preserve a proxy base path and use WSS for HTTPS', () => {
  assert.equal(api.backendAddress('http://127.0.0.1:8000/', '/api/health').href, 'http://127.0.0.1:8000/api/health')
  assert.equal(api.backendAddress('https://example.com/agent//', '/ws/tasks/x%2Fy', true).href, 'wss://example.com/agent/ws/tasks/x%2Fy')
  assert.throws(() => api.backendAddress('https://user:p@example.com', '/api/tasks'))
  assert.throws(() => api.backendAddress('ftp://example.com', '/api/tasks'))
})
test('readiness leaves unreported capability values unknown', () => {
  assert.deepEqual(api.readHealth({ status: 'ok' }), { transport: 'reachable', browser: 'unknown', planning: 'unknown', message: '', demo: null })
  assert.equal(api.readHealth({ planner: { configured: false } }).planning, 'unconfigured')
  assert.equal(api.readHealth({ planner: { mode: 'scripted', configured: true } }).planning, 'scripted')
  const actual = api.readHealth({ ai: { provider: 'test', testPlannerActive: true, configured: true }, browser: { available: true }, demo: { name: 'Fixture portal', url: 'http://127.0.0.1:8000/demo' } })
  assert.equal(actual.planning, 'scripted')
  assert.equal(actual.demo.url, 'http://127.0.0.1:8000/demo')
  assert.equal(api.readHealth({ planner: { configured: true, autonomousPlanning: true } }).planning, 'configured')
  assert.match(api.readinessBlocker(api.readHealth({ browser: { available: false } })), /browser engine/)
})
test('version, task identity, sequence and action IDs are validated', () => {
  const sample = event(1, 'action.proposed', { actionId: 'a' })
  assert.equal(p.inspectMessage(JSON.stringify({ ...sample, version: 2 }), id, -1), 'protocol mismatch')
  assert.equal(p.inspectMessage(JSON.stringify(sample), 'another', -1), undefined)
  assert.equal(p.inspectMessage(JSON.stringify(sample), id, 1), undefined)
  assert.equal(p.inspectMessage(JSON.stringify({ ...sample, payload: {} }), id, -1), undefined)
  assert.equal(p.inspectMessage(JSON.stringify(event(1, 'task.status', { status: 'invented' })), id, -1), undefined)
  assert.equal(p.inspectMessage(JSON.stringify(event(1, 'task.status', { status: 'planning' })), id, -1).payload.status, 'planning')
})
test('approval and errors cannot advance the lifecycle without authoritative status', () => {
  let task = run()
  task = p.reduceMessage(task, event(1, 'task.status', { status: 'planning' }))
  task = p.reduceMessage(task, event(2, 'approval.required', { approvalId: 'demo-approval', actionId: 'a' }))
  assert.equal(task.status, 'planning')
  assert.equal(task.approvals[0].id, 'demo-approval')
  task = p.reduceMessage(task, event(3, 'approval.resolved', { approvalId: 'demo-approval', decision: 'rejected' }))
  assert.equal(task.approvals.length, 0)
  task = p.reduceMessage(task, event(4, 'task.error', { message: 'Fixture error without a terminal status' }))
  assert.equal(task.status, 'planning')
  task = p.reduceMessage(task, event(5, 'task.status', { status: 'stopped' }))
  assert.equal(p.reduceMessage(task, event(6, 'task.status', { status: 'running' })).status, 'stopped')
  assert.equal(p.reduceMessage(task, event(7, 'task.result', { status: 'completed', summary: 'Fixture' })).status, 'stopped')
})
test('blocked actions, bounded history and structured evidence remain accurate', () => {
  let task = p.reduceMessage(run(), event(1, 'action.started', { actionId: 'a', label: 'Fixture action' }))
  task = p.reduceMessage(task, event(2, 'safety.alert', { actionId: 'a', category: 'blocked', description: 'Fixture policy' }))
  assert.equal(task.actions[0].state, 'Blocked')
  for (let i = 3; i <= p.FEED_LIMIT + p.ACTION_LIMIT; i++) {
    task = p.reduceMessage(task, event(i, 'action.completed', { actionId: 'fixture-' + i }))
  }
  assert.equal(task.entries.length, p.FEED_LIMIT)
  assert.equal(task.actions.length, p.ACTION_LIMIT)
  assert.ok(task.omittedEntries > 0 && task.omittedActions > 0)
  const partial = p.readResult({ result: { outcome: 'partial', summary: 'Fixture partial result', evidence: ['Fixture observation'], limitations: ['Fixture limitation'], sources: [{ url: 'https://example.com/', title: 'Fixture site' }, { url: 'javascript:void(0)' }] } })
  assert.equal(partial.outcome, 'Partial completion')
  assert.equal(partial.sources.length, 1)
  assert.equal(p.readResult({ outcome: 'verified', summary: 'No evidence' }).outcome, 'Unverified')
  assert.equal(p.readResult({ outcome: 'verified', evidence: ['Fixture receipt'] }).outcome, 'Verified')
  const actualShape = p.readResult({ result: 'Fixture observed result', partial: true, verified: true, visitedPages: [{ url: 'https://example.com/', title: 'Fixture page' }], evidence: [{ type: 'observed_phrase', phrase: 'Fixture receipt', found: true }], unverifiedReason: 'Fixture limitation' })
  assert.equal(actualShape.outcome, 'Partial completion')
  assert.equal(actualShape.evidence, 'Observed: Fixture receipt')
  assert.equal(actualShape.sources[0].title, 'Fixture page')
  assert.equal(actualShape.limitations, 'Fixture limitation')
  assert.equal(p.readResult({ verified: true, evidence: [{ type: 'observed_phrase', phrase: 'Fixture claim', found: false }] }).outcome, 'Unverified')
  assert.equal(p.approvalExpired(p.readApproval({ approvalId: 'fixture', expiresAt: '2026-01-01T00:00:00Z' }), Date.parse(stamp)), true)
  assert.equal(p.describe({ reasoning: 'Private inference', internal: 'Never render unknown fields' }), '')
})
test('reported pointer coordinates only map onto the matching timely browser surface', () => {
  const frame = { viewportId: 'viewport-a', tabId: 'tab-a', width: 1280, height: 800, capturedAt: Date.parse(stamp) }
  assert.equal(stream.readPointer({ x: 300, y: 200 }, frame, frame.capturedAt), undefined)
  const pointer = stream.readPointer({ x: 320, y: 200, visible: true, phase: 'click' }, frame, frame.capturedAt)
  assert.deepEqual(stream.projectPointer(pointer, frame), { left: 25, top: 25 })
  assert.equal(stream.projectPointer({ ...pointer, tabId: 'tab-b' }, frame), undefined)
  assert.equal(stream.projectPointer({ ...pointer, at: frame.capturedAt - 1900 }, frame), undefined)
  assert.equal(stream.projectPointer({ ...pointer, visible: false }, frame), undefined)
  assert.deepEqual(stream.readBrowserView({ title: 'Fixture page' }).tabs, [])
  assert.equal(p.inspectMessage(JSON.stringify(event(5, 'browser.pointer', { visible: false })), id, -1).type, 'browser.pointer')
  const buffer = stream.latestValue()
  buffer.publish('old')
  buffer.publish('latest')
  const values = []
  const unsubscribe = buffer.subscribe(value => values.push(value))
  unsubscribe()
  buffer.publish('third')
  assert.deepEqual(values, ['latest'])
})

test('JPEG dimensions, MIME types, targets and command wire format', () => {
  const frame = { image: 'YWJj', mimeType: 'image/jpeg', width: 100, height: 100, target: { x: -10, y: 30, width: 30, height: 100 } }
  assert.deepEqual(p.readFrame(frame).target, { x: 0, y: 30, width: 20, height: 70 })
  assert.equal(p.readFrame({ ...frame, mimeType: 'image/svg+xml' }), undefined)
  assert.equal(p.readFrame({ ...frame, image: null, unavailable: true }), undefined)
  assert.deepEqual(p.command('pause'), { type: 'command.pause' })
  assert.deepEqual(p.command('stop'), { type: 'command.stop' })
  assert.deepEqual(p.command('reject', 'fixture-id'), { type: 'command.reject', approvalId: 'fixture-id' })
  assert.equal(p.command('approve'), undefined)
})

const messageTypes = [
  'task.status', 'action.proposed', 'action.started', 'action.completed', 'action.failed',
  'browser.frame', 'browser.pointer', 'browser.view', 'safety.alert', 'approval.required', 'approval.resolved', 'task.result', 'task.error',
] as const
export type MessageType = typeof messageTypes[number]
export interface AgentMessage {
  version: 1
  taskId: string
  sequence: number
  timestamp: string
  type: MessageType
  payload: Record<string, unknown>
}
const statuses = ['queued', 'planning', 'running', 'paused', 'awaiting_approval', 'stopping', 'stopped', 'completed', 'failed'] as const
export type TaskStatus = typeof statuses[number]
export type Connection = 'connecting' | 'connected' | 'connection lost' | 'reconnecting' | 'protocol mismatch' | 'closed'
export type SafetyLevel = 'Informational' | 'Allowed' | 'Attention required' | 'Approval required' | 'Blocked' | 'Failed'
export type ActionState = 'Pending' | 'In progress' | 'Completed' | 'Failed' | 'Blocked'
export type Target = { x: number; y: number; width: number; height: number }
export type BrowserFrame = {
  image: string; mimeType: 'image/jpeg' | 'image/png' | 'image/webp'; width: number; height: number
  url: string; title: string; target: Target | null
}
export type Approval = {
  id: string; actionId: string; description: string; operation: string; destination: string
  reason: string; dataSummary: string; consequence: string; expiresAt?: string
}
export type LiveEntry = {
  sequence: number; timestamp: string; operation: string; label: string; description: string
  destination: string; status: string; result: string; evidence: string; safety?: SafetyLevel
}
export type LiveAction = LiveEntry & { id: string; parent: string; state: ActionState }
export type LiveResult = {
  summary: string; outcome: 'Verified' | 'Partial completion' | 'Unverified'
  evidence: string; limitations: string; sources: { url: string; title: string }[]
}
export const FEED_LIMIT = 250
export const ACTION_LIMIT = 96
export type LiveTask = {
  id: string; instruction: string; startUrl: string | null; status: TaskStatus; sequence: number
  entries: LiveEntry[]; actions: LiveAction[]; approvals: Approval[]; result: LiveResult | null; error: string; announcement: string; omittedEntries: number; omittedActions: number
}
export type CommandType = 'pause' | 'resume' | 'stop' | 'approve' | 'reject'
export type TaskCommand =
  | { type: 'command.pause' | 'command.resume' | 'command.stop' }
  | { type: 'command.approve' | 'command.reject'; approvalId: string }

export const terminalLive = (status: TaskStatus) => ['stopped', 'completed', 'failed'].includes(status)
export const statusLabel: Record<TaskStatus, string> = {
  queued: 'Queued', planning: 'Planning', running: 'Running', paused: 'Paused', awaiting_approval: 'Awaiting approval',
  stopping: 'Stopping', stopped: 'Stopped', completed: 'Completed', failed: 'Failed',
}
export function record(value: unknown): Record<string, unknown> | undefined {
  return value !== null && typeof value === 'object' && !Array.isArray(value) ? value as Record<string, unknown> : undefined
}
export const string = (value: unknown) => typeof value === 'string' ? value.trim().slice(0, 10000) : ''
export const readStatus = (value: unknown): TaskStatus | undefined => statuses.find(item => item === value)
export function describe(value: unknown, depth = 0): string {
  if (depth > 2) return ''
  if (typeof value === 'number' || typeof value === 'boolean') return String(value)
  if (typeof value === 'string') return string(value)
  if (Array.isArray(value)) return value.slice(0, 20).map(item => describe(item, depth + 1)).filter(Boolean).join('\n').slice(0, 10000)
  const data = record(value)
  if (!data) return ''
  return string(data.summary) || string(data.description) || string(data.message) || string(data.error) || string(data.text) || string(data.url)
}

export function authoritativeStatus(current: TaskStatus, next: TaskStatus | undefined) {
  return terminalLive(current) ? current : next ?? current
}

export function readApproval(value: unknown): Approval | undefined {
  const data = record(value)
  const id = string(data?.approvalId)
  if (!data || !id) return undefined
  const expiresAt = string(data.expiresAt)
  return {
    id, actionId: string(data.actionId), description: string(data.description) || 'Approval requested by the backend.',
    operation: string(data.operation), destination: string(data.destination) || string(data.url),
    dataSummary: describe(data.dataSummary), consequence: describe(data.consequence),
    reason: string(data.reason) || string(data.risk), expiresAt: Number.isFinite(Date.parse(expiresAt)) ? expiresAt : undefined,
  }
}

export function approvalExpired(approval: Approval, now = Date.now()) {
  return Boolean(approval.expiresAt && Date.parse(approval.expiresAt) <= now)
}

export function readResult(value: Record<string, unknown>): LiveResult {
  const result = record(value.result) ?? value
  const outcome = (string(result.outcome) || string(result.verificationStatus)).toLowerCase()
  const list = result.evidence ?? value.evidence
  const evidence = Array.isArray(list) ? list.slice(0, 30).map(item => {
    const detail = record(item)
    const phrase = string(detail?.phrase)
    if (phrase) return (detail?.found === true ? 'Observed: ' : detail?.found === false ? 'Not found: ' : '') + phrase
    return describe(detail?.value ?? item)
  }).filter(Boolean).join('\n').slice(0, 10000) : describe(list)
  const verifiedEvidence = Array.isArray(list) ? list.some(item => {
    const detail = record(item)
    return detail?.found !== false && Boolean(string(detail?.phrase) || describe(detail?.value ?? item))
  }) : Boolean(evidence)
  const urls = result.sources ?? result.visitedPages ?? result.visitedUrls
  const sources = Array.isArray(urls) ? urls.slice(0, 25).flatMap(item => {
    const data = record(item)
    const url = string(data?.url) || string(item)
    try {
      const parsed = new URL(url)
      return (['https:', 'http:'].includes(parsed.protocol) && !parsed.username && !parsed.password)
        ? [{ url: parsed.href, title: string(data?.title) || parsed.hostname }] : []
    } catch { return [] }
  }) : []
  return {
    summary: string(result.result) || describe(value.result) || string(result.summary) || string(value.description) || string(value.message),
    outcome: result.partial === true || outcome === 'partial' || outcome === 'partial_completion' ? 'Partial completion'
      : verifiedEvidence && (outcome === 'verified' || result.verified === true) ? 'Verified' : 'Unverified',
    evidence, limitations: describe(result.limitations) || string(result.unverifiedReason), sources,
  }
}

export function inspectMessage(raw: unknown, taskId: string, after: number): AgentMessage | 'protocol mismatch' | undefined {
  if (typeof raw !== 'string' || raw.length > 12_000_000) return undefined
  let data: Record<string, unknown> | undefined
  try { data = record(JSON.parse(raw)) } catch { return undefined }
  if (!data || data.taskId !== taskId) return undefined
  if (typeof data.version === 'number' && data.version !== 1) return 'protocol mismatch'
  if (data.version !== 1) return undefined
  const { sequence, timestamp } = data
  const type = messageTypes.find(candidate => candidate === data.type)
  const payload = record(data.payload)
  if (typeof sequence !== 'number' || sequence < 0 || !Number.isSafeInteger(sequence) || sequence <= after) return undefined
  if (typeof timestamp !== 'string' || !Number.isFinite(Date.parse(timestamp)) || !type || !payload) return undefined
  if (type === 'task.status' && !readStatus(payload.status)) return undefined
  if (type.startsWith('action.') && !string(payload.actionId)) return undefined
  if (type.startsWith('approval.') && !string(payload.approvalId)) return undefined
  return { version: 1, taskId, sequence, timestamp, type, payload }
}

export function parseMessage(raw: unknown, taskId: string, after: number) {
  const event = inspectMessage(raw, taskId, after)
  return event === 'protocol mismatch' ? undefined : event
}

const dimension = (value: unknown): value is number =>
  typeof value === 'number' && Number.isInteger(value) && value > 0 && value <= 8192

export function readFrame(payload: AgentMessage['payload']): BrowserFrame | undefined {
  const { image, mimeType, width, height } = payload
  if (typeof image !== 'string' || image.length < 4 || image.length > 11_500_000) return undefined
  if (mimeType !== 'image/jpeg' && mimeType !== 'image/png' && mimeType !== 'image/webp') return undefined
  if (!dimension(width) || !dimension(height)) return undefined
  const rect = record(payload.target)
  let target: Target | null = null
  if (rect) {
    const { x, y, width: w, height: h } = rect
    if (typeof x === 'number' && typeof y === 'number' && typeof w === 'number' && typeof h === 'number'
      && [x, y, w, h].every(Number.isFinite) && w > 0 && h > 0) {
      const left = Math.max(0, x)
      const top = Math.max(0, y)
      const right = Math.min(width, x + w)
      const bottom = Math.min(height, y + h)
      if (right > left && bottom > top) target = { x: left, y: top, width: right - left, height: bottom - top }
    }
  }
  return { image, mimeType, width, height, target, url: string(payload.url), title: string(payload.title) }
}

const actionStates = {
  'action.proposed': 'Pending',
  'action.started': 'In progress',
  'action.completed': 'Completed',
  'action.failed': 'Failed',
} as const
const safetyLabels: Record<string, SafetyLevel> = {
  informational: 'Informational', info: 'Informational', allowed: 'Allowed',
  attention_required: 'Attention required', attention: 'Attention required', warning: 'Attention required',
  approval_required: 'Approval required', blocked: 'Blocked', failed: 'Failed',
}

export function newLiveTask(id: string, instruction: string, startUrl: string | null, status: TaskStatus): LiveTask {
  return { id, instruction, startUrl, status, sequence: -1, entries: [], actions: [], approvals: [], result: null, error: '', announcement: 'Live task ' + statusLabel[status].toLowerCase() + '.', omittedEntries: 0, omittedActions: 0 }
}

export function reduceMessage(task: LiveTask, event: AgentMessage): LiveTask {
  if (event.taskId !== task.id || event.sequence <= task.sequence || event.type === 'browser.frame' || event.type === 'browser.pointer' || event.type === 'browser.view') return task
  const p = event.payload
  const next = { ...task, sequence: event.sequence }
  const entry: LiveEntry = {
    sequence: event.sequence, timestamp: event.timestamp, operation: string(p.operation), label: string(p.label),
    description: string(p.description) || string(p.message), destination: string(p.url) || string(p.destination),
    status: '', result: describe(p.result), evidence: describe(p.evidence),
  }
  if (event.type in actionStates) {
    const id = string(p.actionId)
    if (!id) return next
    const proposedState = actionStates[event.type as keyof typeof actionStates]
    const state = proposedState === 'Failed' && (record(p.result)?.status === 'blocked' || p.status === 'blocked') ? 'Blocked' : proposedState
    const prior = task.actions.find(action => action.id === id)
    if (prior && ['Completed', 'Failed', 'Blocked'].includes(prior.state) && ['Pending', 'In progress'].includes(state)) return next
    entry.label ||= prior?.label || entry.operation || 'Browser action'
    entry.operation ||= prior?.operation || ''
    entry.destination ||= prior?.destination || ''
    entry.status = state
    const action: LiveAction = {
      ...entry, id, state, parent: string(p.parentActionId) || prior?.parent || '',
      description: entry.description || prior?.description || '',
      evidence: entry.evidence || prior?.evidence || '', result: entry.result || prior?.result || '',
    }
    next.actions = prior ? task.actions.map(item => item.id === id ? action : item) : [...task.actions, action]
    if (state !== 'Pending') next.announcement = entry.label + '. ' + state + '. ' + (entry.result || entry.description)
  } else if (event.type === 'task.status') {
    const status = readStatus(p.status)
    if (!status) return next
    if (authoritativeStatus(task.status, status) !== status) return next
    next.status = status
    entry.status = statusLabel[status]
    entry.label ||= 'Task ' + entry.status.toLowerCase()
    if (status === task.status && !entry.description && !entry.result) return next
    next.announcement = entry.label + '. ' + entry.description
  } else if (event.type === 'approval.required') {
    const approval = readApproval(p)
    if (!approval || terminalLive(task.status)) return next
    next.approvals = [...task.approvals.filter(item => item.id !== approval.id), approval]
    entry.status = entry.safety = 'Approval required'
    entry.label ||= 'Approval required'
    next.announcement = 'Approval required. ' + approval.description + ' ' + approval.consequence
  } else if (event.type === 'approval.resolved') {
    const id = string(p.approvalId)
    if (!id) return next
    const approval = task.approvals.find(item => item.id === id)
    next.approvals = task.approvals.filter(item => item.id !== id)
    entry.destination ||= approval?.destination || ''
    entry.operation ||= approval?.operation || ''
    entry.label ||= 'Approval resolved'
    entry.status = string(p.status) || string(p.decision) || 'Resolved'
    next.announcement = entry.label + '. ' + entry.status + '.'
  } else if (event.type === 'safety.alert') {
    const category = (string(p.category) || string(p.severity) || string(p.level) || string(p.status)).toLowerCase().replace(/[ -]+/g, '_')
    entry.status = entry.safety = (Object.hasOwn(safetyLabels, category) ? safetyLabels[category] : undefined) ?? 'Informational'
    const actionId = string(p.actionId)
    if (entry.status === 'Blocked' && actionId) {
      const previous = task.actions.find(action => action.id === actionId)
      if (previous && (previous.state === 'Pending' || previous.state === 'In progress')) {
        next.actions = task.actions.map(action => action.id === actionId ? { ...action, state: 'Blocked', status: 'Blocked', sequence: event.sequence } : action)
      }
    }
    entry.label ||= entry.status
    if (['Blocked', 'Approval required', 'Failed', 'Attention required'].includes(entry.status)) {
      next.announcement = entry.status + '. ' + (entry.description || entry.label)
    }
  } else if (event.type === 'task.result') {
    entry.label ||= 'Task result'
    const result = readResult(p)
    entry.status = result.outcome
    entry.result = result.summary
    entry.evidence = result.evidence
    next.result = result
    next.status = authoritativeStatus(task.status, readStatus(p.status))
    next.announcement = result.summary ? 'Task result. ' + result.summary : 'Task result received.'
  } else if (event.type === 'task.error') {
    entry.label ||= 'Task error'
    entry.status = entry.safety = 'Failed'
    next.error = entry.description || entry.result || 'The backend reported a task error.'
    next.status = authoritativeStatus(task.status, readStatus(p.status))
    next.announcement = 'Task error. ' + next.error
  }
  next.entries = [...task.entries, entry].slice(-FEED_LIMIT)
  if (task.entries.length === FEED_LIMIT) next.omittedEntries++
  if (next.actions.length > ACTION_LIMIT) {
    next.omittedActions += next.actions.length - ACTION_LIMIT
    next.actions = next.actions.slice(-ACTION_LIMIT)
  }
  if (terminalLive(next.status)) next.approvals = []
  return next
}

export function command(type: CommandType, approvalId?: string): TaskCommand | undefined {
  if (type === 'approve' || type === 'reject') return approvalId ? { type: 'command.' + type as 'command.approve' | 'command.reject', approvalId } : undefined
  return { type: 'command.' + type as 'command.pause' | 'command.resume' | 'command.stop' }
}

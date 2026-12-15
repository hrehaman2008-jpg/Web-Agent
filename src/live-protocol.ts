const messageTypes = [
  'task.status', 'action.proposed', 'action.started', 'action.completed', 'action.failed',
  'browser.frame', 'safety.alert', 'approval.required', 'approval.resolved', 'task.result', 'task.error',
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
const statuses = ['queued', 'running', 'paused', 'awaiting_approval', 'stopping', 'stopped', 'completed', 'failed'] as const
export type TaskStatus = typeof statuses[number]
export type Connection = 'connecting' | 'connected' | 'connection lost' | 'closed'
export type SafetyLevel = 'Informational' | 'Allowed' | 'Attention required' | 'Approval required' | 'Blocked' | 'Failed'
export type ActionState = 'Pending' | 'In progress' | 'Completed' | 'Failed'
export type Target = { x: number; y: number; width: number; height: number }
export type BrowserFrame = {
  image: string; mimeType: 'image/jpeg' | 'image/png' | 'image/webp'; width: number; height: number
  url: string; title: string; target: Target | null
}
export type Approval = {
  id: string; actionId: string; description: string; operation: string; destination: string
  reason: string; dataSummary: string; consequence: string
}
export type LiveEntry = {
  sequence: number; timestamp: string; operation: string; label: string; description: string
  destination: string; status: string; result: string; evidence: string; safety?: SafetyLevel
}
export type LiveAction = LiveEntry & { id: string; parent: string; state: ActionState }
export type LiveTask = {
  id: string; instruction: string; startUrl: string | null; status: TaskStatus; sequence: number
  entries: LiveEntry[]; actions: LiveAction[]; approvals: Approval[]; result: string; error: string; announcement: string
}
export type CommandType = 'pause' | 'resume' | 'stop' | 'approve' | 'reject'
export type TaskCommand =
  | { type: 'command.pause' | 'command.resume' | 'command.stop' }
  | { type: 'command.approve' | 'command.reject'; approvalId: string }

export const terminalLive = (status: TaskStatus) => ['stopped', 'completed', 'failed'].includes(status)
export const statusLabel: Record<TaskStatus, string> = {
  queued: 'Queued', running: 'Running', paused: 'Paused', awaiting_approval: 'Awaiting approval',
  stopping: 'Stopping', stopped: 'Stopped', completed: 'Completed', failed: 'Failed',
}
export function record(value: unknown): Record<string, unknown> | undefined {
  return value !== null && typeof value === 'object' && !Array.isArray(value) ? value as Record<string, unknown> : undefined
}
export const string = (value: unknown) => typeof value === 'string' ? value.trim().slice(0, 10000) : ''
export const readStatus = (value: unknown): TaskStatus | undefined => statuses.find(item => item === value)
export const describe = (value: unknown): string => {
  if (typeof value === 'number' || typeof value === 'boolean') return String(value)
  if (typeof value === 'string') return string(value)
  if (Array.isArray(value)) return value.slice(0, 20).map(describe).filter(Boolean).join('\n')
  const data = record(value)
  if (!data) return ''
  return string(data.summary) || string(data.description) || string(data.message) || string(data.text) || string(data.url) || JSON.stringify(data).slice(0, 10000)
}

export function parseMessage(raw: unknown, taskId: string, after: number): AgentMessage | undefined {
  if (typeof raw !== 'string' || raw.length > 12_000_000) return undefined
  let data: Record<string, unknown> | undefined
  try { data = record(JSON.parse(raw)) } catch { return undefined }
  if (!data || data.version !== 1 || data.taskId !== taskId) return undefined
  const { sequence, timestamp } = data
  const type = messageTypes.find(candidate => candidate === data.type)
  const payload = record(data.payload)
  if (typeof sequence !== 'number' || sequence < 0 || !Number.isSafeInteger(sequence) || sequence <= after) return undefined
  if (typeof timestamp !== 'string' || !Number.isFinite(Date.parse(timestamp)) || !type || !payload) return undefined
  return { version: 1, taskId, sequence, timestamp, type, payload }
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
  return { id, instruction, startUrl, status, sequence: -1, entries: [], actions: [], approvals: [], result: '', error: '', announcement: 'Live task ' + statusLabel[status].toLowerCase() + '.' }
}

export function reduceMessage(task: LiveTask, event: AgentMessage): LiveTask {
  if (event.taskId !== task.id || event.sequence <= task.sequence || event.type === 'browser.frame') return task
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
    const state = actionStates[event.type as keyof typeof actionStates]
    const prior = task.actions.find(action => action.id === id)
    entry.label ||= prior?.label || entry.operation || 'Browser action'
    entry.operation ||= prior?.operation || ''
    entry.destination ||= prior?.destination || ''
    entry.status = state
    const action = {
      ...entry, id, state, parent: string(p.parentActionId) || prior?.parent || '',
      description: entry.description || prior?.description || '',
      evidence: entry.evidence || prior?.evidence || '', result: entry.result || prior?.result || '',
    }
    next.actions = prior ? task.actions.map(item => item.id === id ? action : item) : [...task.actions, action]
    if (state !== 'Pending') next.announcement = entry.label + '. ' + state + '. ' + (entry.result || entry.description)
  } else if (event.type === 'task.status') {
    const status = readStatus(p.status)
    if (!status) return next
    next.status = status
    entry.status = statusLabel[status]
    entry.label ||= 'Task ' + entry.status.toLowerCase()
    if (status === task.status && !entry.description && !entry.result) return next
    next.announcement = entry.label + '. ' + entry.description
  } else if (event.type === 'approval.required') {
    const id = string(p.approvalId)
    if (!id) return next
    const approval = {
      id, actionId: string(p.actionId), description: entry.description || 'Approval requested by the backend.',
      operation: entry.operation, destination: entry.destination, dataSummary: describe(p.dataSummary),
      consequence: describe(p.consequence), reason: string(p.reason) || string(p.risk),
    }
    next.approvals = [...task.approvals.filter(item => item.id !== id), approval]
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
    entry.status = entry.safety = safetyLabels[category] ?? 'Informational'
    entry.label ||= entry.status
    if (['Blocked', 'Approval required', 'Failed', 'Attention required'].includes(entry.status)) {
      next.announcement = entry.status + '. ' + (entry.description || entry.label)
    }
  } else if (event.type === 'task.result') {
    entry.label ||= 'Task result'
    entry.status = readStatus(p.status) ? statusLabel[readStatus(p.status)!] : 'Result received'
    next.result = entry.result || string(p.summary) || entry.description
    next.status = readStatus(p.status) ?? next.status
    next.announcement = next.result ? 'Task result. ' + next.result : 'Task result received.'
  } else if (event.type === 'task.error') {
    entry.label ||= 'Task error'
    entry.status = entry.safety = 'Failed'
    next.error = entry.description || entry.result || 'The backend reported a task error.'
    next.status = readStatus(p.status) ?? 'failed'
    next.announcement = 'Task error. ' + next.error
  }
  next.entries = [...task.entries, entry]
  if (terminalLive(next.status)) next.approvals = []
  return next
}

export function command(type: CommandType, approvalId?: string): TaskCommand | undefined {
  if (type === 'approve' || type === 'reject') return approvalId ? { type: 'command.' + type as 'command.approve' | 'command.reject', approvalId } : undefined
  return { type: 'command.' + type as 'command.pause' | 'command.resume' | 'command.stop' }
}

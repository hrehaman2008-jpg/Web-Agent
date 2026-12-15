import { useEffect, useRef, useState } from 'react'
import {
  command, newLiveTask, parseMessage, readFrame, readStatus, record, reduceMessage, statusLabel, string, terminalLive,
  type BrowserFrame, type CommandType, type Connection, type LiveTask,
} from './live-protocol'

type Observer = (frame: BrowserFrame | null) => void
export function createFrameChannel() {
  let latest: BrowserFrame | null = null
  const observers = new Set<Observer>()
  return {
    publish(frame: BrowserFrame | null) {
      latest = frame
      observers.forEach(observer => observer(frame))
    },
    subscribe(observer: Observer) {
      observers.add(observer)
      observer(latest)
      return () => { observers.delete(observer) }
    },
  }
}
export type FrameChannel = ReturnType<typeof createFrameChannel>
type PageInfo = { title: string; url: string; target: boolean }
type Control = 'pause' | 'resume' | 'stop'
type RequestState = { kind: Control; retry: boolean }
const emptyPage: PageInfo = { title: '', url: '', target: false }

const env = (import.meta as ImportMeta & { env: { VITE_AGENT_BASE_URL?: string } }).env
function backendUrl(path: string, streaming = false) {
  const base = new URL(env.VITE_AGENT_BASE_URL || 'http://127.0.0.1:8000')
  if (!['http:', 'https:'].includes(base.protocol) || base.username || base.password) throw Error('Configure an HTTP or HTTPS agent backend URL.')
  const url = new URL(base.pathname.replace(/\/$/, '') + path, base.origin)
  if (streaming) url.protocol = base.protocol === 'https:' ? 'wss:' : 'ws:'
  return url
}
async function api(path: string, init?: RequestInit) {
  const response = await fetch(backendUrl(path), { ...init, signal: AbortSignal.timeout(8000) })
  if (!response.ok) throw Error('Agent backend returned HTTP ' + response.status + '.')
  return response
}

export function useLiveSession() {
  const [task, setTask] = useState<LiveTask | null>(null)
  const [connection, setConnection] = useState<Connection>('closed')
  const [starting, setStarting] = useState(false)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [page, setPage] = useState<PageInfo>(emptyPage)
  const [request, setRequest] = useState<RequestState | null>(null)
  const [submitted, setSubmitted] = useState<Record<string, 'approve' | 'reject'>>({})
  const [frames] = useState(createFrameChannel)
  const taskRef = useRef<LiveTask | null>(null)
  const socketRef = useRef<WebSocket | null>(null)
  const creating = useRef(false)
  const cursor = useRef(-1)
  const pageRef = useRef(emptyPage)
  const lockedApprovals = useRef(new Map<string, 'approve' | 'reject'>())
  const control = useRef<RequestState | null>(null)
  const taskId = task?.id

  function updateTask(value: LiveTask) {
    taskRef.current = value
    setTask(value)
  }
  function noteRequest(value: RequestState | null) {
    control.current = value
    setRequest(value)
  }

  async function start(instruction: string, startUrl: string | null) {
    if (creating.current || taskRef.current && !terminalLive(taskRef.current.status)) return false
    creating.current = true
    setStarting(true)
    setError('')
    try {
      try { await api('/api/health') }
      catch { throw Error('Live backend unavailable. Check the configured backend, or choose Demo to run the simulation.') }
      const response = await api('/api/tasks', {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ instruction, startUrl }),
      })
      const result = record(await response.json())
      const id = string(result?.taskId)
      const status = readStatus(result?.status)
      if (!id || !status) throw Error('The backend did not return a valid task ID and status.')
      cursor.current = -1
      lockedApprovals.current = new Map()
      setSubmitted({})
      noteRequest(null)
      setNotice('')
      frames.publish(null)
      pageRef.current = emptyPage
      setPage(emptyPage)
      setConnection(terminalLive(status) ? 'closed' : 'connecting')
      updateTask(newLiveTask(id, instruction, startUrl, status))
      return true
    } catch (failure) {
      setError(failure instanceof Error && failure.name !== 'TimeoutError' && failure.name !== 'TypeError' ? failure.message : 'The backend did not confirm task creation. Check it before trying again.')
      return false
    } finally {
      creating.current = false
      setStarting(false)
    }
  }

  useEffect(() => {
    if (!taskId || !taskRef.current || terminalLive(taskRef.current.status)) return
    let closed = false
    let retry: ReturnType<typeof setTimeout> | undefined
    let attempts = 0

    const reconcile = async () => {
      const before = cursor.current
      try {
        const response = await api('/api/tasks/' + encodeURIComponent(taskId))
        const payload = record(await response.json())
        const status = readStatus(payload?.status)
        const current = taskRef.current
        if (closed || !status || !current || current.id !== taskId || cursor.current !== before) return
        const pending = control.current
        if (terminalLive(status) || status === 'stopping' || (pending?.kind === 'pause' && status === 'paused') || (pending?.kind === 'resume' && status === 'running')) {
          noteRequest(null)
          if (status === 'stopped') setNotice('The backend confirmed the stop. Completed actions have not been undone.')
          else if (pending) setNotice('')
        }
        updateTask({
          ...current, status, approvals: terminalLive(status) ? [] : current.approvals,
          announcement: status !== current.status ? 'Live task ' + statusLabel[status].toLowerCase() + '.' : current.announcement,
        })
      } catch { /* Ordered socket events remain authoritative while connected. */ }
    }

    function disconnected() {
      if (closed) return
      const current = taskRef.current
      if (!current || current.id !== taskId || terminalLive(current.status)) { setConnection('closed'); return }
      setConnection('connection lost')
      const pending = control.current
      if (pending?.kind === 'stop') {
        noteRequest({ kind: 'stop', retry: true })
        setNotice('Connection lost. The backend has not confirmed the stop. You can retry when it reconnects.')
      } else {
        noteRequest(null)
        setNotice('Connection lost. Reconnecting without resending commands.')
      }
      void reconcile()
      retry = setTimeout(connect, Math.min(1000 * 2 ** attempts++, 12000))
    }

    function connect() {
      const current = taskRef.current
      if (closed || !current || terminalLive(current.status)) return
      let socket: WebSocket
      try { socket = new WebSocket(backendUrl('/ws/tasks/' + encodeURIComponent(taskId!), true)) }
      catch { disconnected(); return }
      socketRef.current = socket
      socket.onopen = () => {
        if (closed || socketRef.current !== socket) return
        attempts = 0
        setConnection('connected')
        if (!control.current?.retry) setNotice('')
        void reconcile()
      }
      socket.onmessage = ({ data }) => {
        if (closed || socketRef.current !== socket) return
        const prior = taskRef.current
        if (!prior || prior.id !== taskId) return
        const event = parseMessage(data, prior.id, cursor.current)
        if (!event) return
        cursor.current = event.sequence
        if (event.type === 'browser.frame') {
          const frame = readFrame(event.payload)
          if (!frame) return
          frames.publish(frame)
          const info = { title: frame.title, url: frame.url, target: Boolean(frame.target) }
          const previous = pageRef.current
          if (info.title !== previous.title || info.url !== previous.url || info.target !== previous.target) {
            pageRef.current = info
            setPage(info)
          }
          return
        }
        const next = reduceMessage(prior, event)
        updateTask(next)
        if (event.type === 'approval.resolved') {
          const approvalId = string(event.payload.approvalId)
          if (lockedApprovals.current.has(approvalId)) setNotice('The backend resolved the approval request.')
        }
        const pending = control.current
        if ((event.type === 'task.status' && readStatus(event.payload.status) &&
            (next.status === 'stopping' || pending?.kind === 'pause' && next.status === 'paused' || pending?.kind === 'resume' && next.status === 'running')) || terminalLive(next.status)) {
          noteRequest(null)
          if (pending && next.status !== 'stopped') setNotice('')
        }
        if (next.status === 'stopped') setNotice('The backend confirmed the stop. Completed actions have not been undone.')
      }
      socket.onerror = () => { if (!closed) socket.close() }
      socket.onclose = () => {
        if (socketRef.current !== socket) return
        socketRef.current = null
        disconnected()
      }
    }
    connect()
    return () => {
      closed = true
      if (retry) clearTimeout(retry)
      const socket = socketRef.current
      socketRef.current = null
      socket?.close()
    }
  }, [taskId, frames])

  function send(kind: CommandType, approvalId?: string) {
    const active = taskRef.current
    if (!active || terminalLive(active.status)) { setNotice('There is no live task to control.'); return false }
    const socket = socketRef.current
    if (!socket || socket.readyState !== WebSocket.OPEN) { setNotice('Command not sent. The live connection is unavailable.'); return false }
    const message = command(kind, approvalId)
    if (!message) return false
    if (kind === 'approve' || kind === 'reject') {
      if (!approvalId || lockedApprovals.current.has(approvalId) || !active.approvals.some(item => item.id === approvalId)
        || active.status === 'stopping' || control.current?.kind === 'stop') return false
    } else {
      if (kind === 'pause' && active.status !== 'running' || kind === 'resume' && active.status !== 'paused') return false
      const pending = control.current
      if (active.status === 'stopping' || (pending?.kind === 'stop' && (kind !== 'stop' || !pending.retry)) || (pending?.kind === kind && !pending.retry)) return false
    }
    try { socket.send(JSON.stringify(message)) }
    catch { setNotice('Command could not be sent. Reconnect and try again.'); return false }
    if ((kind === 'approve' || kind === 'reject') && approvalId) {
      lockedApprovals.current.set(approvalId, kind)
      setSubmitted(previous => ({ ...previous, [approvalId]: kind }))
      setNotice('Decision sent. Waiting for the backend to resolve it.')
    } else if (kind === 'pause' || kind === 'resume' || kind === 'stop') {
      noteRequest({ kind, retry: false })
      setNotice(kind === 'stop' ? 'Stop requested. Waiting for backend confirmation.' : (kind === 'pause' ? 'Pause' : 'Resume') + ' requested. Waiting for backend confirmation.')
    }
    return true
  }

  return { task, connection, starting, error, notice, request, submitted, page, frames, start, send }
}
export type LiveSession = ReturnType<typeof useLiveSession>

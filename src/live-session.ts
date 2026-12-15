import { useEffect, useRef, useState } from 'react'
import { backendApi, BackendHttpError, health, initialReadiness, readinessBlocker, taskSocketUrl, type Readiness } from './backend-client'
import {
  approvalExpired, authoritativeStatus, command, FEED_LIMIT, inspectMessage, newLiveTask, readApproval, readFrame, readResult, readStatus, record, reduceMessage, statusLabel, string, terminalLive,
  type AgentMessage, type BrowserFrame, type CommandType, type Connection, type LiveTask, type TaskStatus,
} from './live-protocol'

import { latestValue, readBrowserView, readPointer, surfaceOf, timestamp, type BrowserView, type Pointer, type StreamInfo } from './browser-stream'

export type ObservedFrame = BrowserFrame & StreamInfo
export function createFrameChannel() {
  return { ...latestValue<ObservedFrame>(), pointer: latestValue<Pointer>() }
}
export type FrameChannel = ReturnType<typeof createFrameChannel>
type PageInfo = BrowserView & { target: boolean; unavailable: string; transport: StreamInfo['transport']; pointer: boolean }
type Control = 'pause' | 'resume' | 'stop'
type RequestState = { kind: Control; retry: boolean }
const emptyPage: PageInfo = { ...readBrowserView({}), target: false, unavailable: '', transport: 'screenshots', pointer: false }
const reconnectDelays = [1000, 2000, 4000, 8000, 12000]
const confirmedStop = 'The backend confirmed the stop. Completed actions have not been undone.'

export function useLiveSession() {
  const [task, setTask] = useState<LiveTask | null>(null)
  const [connection, setConnection] = useState<Connection>('closed')
  const [readiness, setReadiness] = useState<Readiness>(initialReadiness)
  const [starting, setStarting] = useState(false)
  const [uncertain, setUncertain] = useState(false)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [page, setPage] = useState<PageInfo>(emptyPage)
  const [stale, setStale] = useState(false)
  const [request, setRequest] = useState<RequestState | null>(null)
  const [submitted, setSubmitted] = useState<Record<string, 'approve' | 'reject'>>({})
  const [frames] = useState(createFrameChannel)
  const [reconnectCount, setReconnectCount] = useState(0)
  const taskRef = useRef<LiveTask | null>(null)
  const socketRef = useRef<WebSocket | null>(null)
  const creating = useRef(false)
  const uncertainRef = useRef(false)
  const cursor = useRef(-1)
  const frameSequence = useRef(-1)
  const pointerSequence = useRef(-1)
  const viewSequence = useRef(-1)
  const lastFrameAt = useRef(0)
  const revision = useRef(0)
  const healthRequest = useRef<AbortController | null>(null)
  const creationRequest = useRef<AbortController | null>(null)
  const pageRef = useRef(emptyPage)
  const lockedApprovals = useRef(new Map<string, 'approve' | 'reject'>())
  const control = useRef<RequestState | null>(null)
  const taskId = task?.id

  useEffect(() => () => { healthRequest.current?.abort(); creationRequest.current?.abort() }, [])
  useEffect(() => {
    if (!taskId || connection === 'closed') return
    const timer = setInterval(() => {
      setStale(lastFrameAt.current > 0 && performance.now() - lastFrameAt.current > 6000)
    }, 1200)
    return () => clearInterval(timer)
  }, [taskId, connection])

  function updateTask(value: LiveTask) {
    taskRef.current = value
    setTask(value)
  }
  function noteRequest(value: RequestState | null) {
    control.current = value
    setRequest(value)
  }
  function updatePage(value: PageInfo) {
    const prior = pageRef.current
    if (value.title !== prior.title || value.url !== prior.url || value.target !== prior.target || value.unavailable !== prior.unavailable || value.transport !== prior.transport || value.pointer !== prior.pointer
      || value.viewportId !== prior.viewportId || value.tabId !== prior.tabId || value.activeTabId !== prior.activeTabId
      || value.loading !== prior.loading || value.tabs !== prior.tabs) {
      pageRef.current = value
      setPage(value)
    }
  }
  async function refreshHealth() {
    healthRequest.current?.abort()
    const request = new AbortController()
    healthRequest.current = request
    setReadiness({ ...initialReadiness, transport: 'checking' })
    try {
      const result = await health(request.signal)
      setReadiness(result)
      return result
    } catch { return null }
  }

  async function start(instruction: string, startUrl: string | null) {
    if (creating.current || uncertainRef.current || taskRef.current && !terminalLive(taskRef.current.status)) return false
    creating.current = true
    setStarting(true)
    setError('')
    let submittedTask = false
    const request = new AbortController()
    creationRequest.current = request
    try {
      const readiness = await refreshHealth()
      if (!readiness || request.signal.aborted) return false
      const blocker = readinessBlocker(readiness)
      if (blocker) { setError(blocker); return false }
      submittedTask = true
      const response = await backendApi('/api/tasks', {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ instruction, startUrl }), signal: request.signal,
      })
      const result = record(await response.json())
      const id = string(result?.taskId)
      const status = readStatus(result?.status)
      if (!id || !status) throw Error('Task creation response did not match the protocol.')
      cursor.current = -1
      frameSequence.current = -1
      pointerSequence.current = -1
      viewSequence.current = -1
      frames.pointer.publish(null)
      lastFrameAt.current = 0
      revision.current++
      lockedApprovals.current = new Map()
      setSubmitted({})
      noteRequest(null)
      setNotice('')
      frames.publish(null)
      updatePage(emptyPage)
      setStale(false)
      setConnection(terminalLive(status) ? 'closed' : 'connecting')
      updateTask(newLiveTask(id, instruction, startUrl, status))
      return true
    } catch (failure) {
      if (request.signal.aborted) return false
      const rejected = failure instanceof BackendHttpError && failure.status < 500
      if (submittedTask && !rejected) {
        uncertainRef.current = true
        setUncertain(true)
        setError('The backend did not confirm task creation. Check whether it created a task before refreshing this page and starting another.')
      } else setError(failure instanceof Error ? failure.message : 'Task creation failed.')
      return false
    } finally {
      creating.current = false
      if (!request.signal.aborted) setStarting(false)
    }
  }

  useEffect(() => {
    if (!taskId || !taskRef.current || terminalLive(taskRef.current.status)) return
    const id = taskId
    let closed = false
    let incompatible = false
    let retry: ReturnType<typeof setTimeout> | undefined
    let handshake: ReturnType<typeof setTimeout> | undefined
    let finish: ReturnType<typeof setTimeout> | undefined
    let snapshot: AbortController | undefined
    let attempts = 0
    let healthReconciled = false
    let buffered: AgentMessage[] | null = null

    function acknowledge(status: TaskStatus) {
      const pending = control.current
      if (terminalLive(status) || status === 'stopping'
        || pending?.kind === 'pause' && status === 'paused' || pending?.kind === 'resume' && status === 'running') {
        noteRequest(null)
        if (status === 'stopped') setNotice(confirmedStop)
        else if (pending) setNotice('')
      }
      if (terminalLive(status) && !finish) {
        clearTimeout(retry)
        finish = setTimeout(() => {
          socketRef.current?.close()
          setConnection('closed')
        }, 8000)
      }
    }

    async function reconcile() {
      snapshot?.abort()
      const request = new AbortController()
      snapshot = request
      const before = revision.current
      try {
        const response = await backendApi('/api/tasks/' + encodeURIComponent(id), { signal: request.signal }, 4500)
        const payload = record(await response.json())
        const reported = readStatus(payload?.status)
        const current = taskRef.current
        if (closed || request.signal.aborted || !reported || !current || current.id !== id
          || (typeof payload?.taskId === 'string' && payload.taskId !== id) || revision.current !== before) return
        const events = (Array.isArray(payload?.events) ? payload.events.slice(-FEED_LIMIT) : []).flatMap(item => {
          const event = inspectMessage(JSON.stringify(item), id, cursor.current)
          return event && event !== 'protocol mismatch' && !event.type.startsWith('browser.') ? [event] : []
        }).sort((first, second) => first.sequence - second.sequence)
        let restored = current
        for (const event of events) {
          if (event.sequence <= cursor.current) continue
          cursor.current = event.sequence
          restored = reduceMessage(restored, event)
        }
        const status = authoritativeStatus(restored.status, reported)
        acknowledge(status)
        const result = !restored.result && payload?.result != null ? readResult(payload) : null
        const pending = readApproval(payload?.pendingApproval)
        const approvals = terminalLive(status) || socketRef.current?.readyState !== WebSocket.OPEN ? []
          : Object.hasOwn(payload ?? {}, 'pendingApproval') ? pending && !approvalExpired(pending) ? [pending] : [] : restored.approvals
        if (restored !== current || status !== restored.status || result || approvals !== restored.approvals) {
          revision.current++
          updateTask({
            ...restored, status, result: result ?? restored.result, approvals,
            announcement: result?.summary ? 'Task result. ' + result.summary
              : pending && approvals.includes(pending) ? 'Approval required. ' + pending.description
              : status !== restored.status ? 'Live task ' + statusLabel[status].toLowerCase() + '.' : restored.announcement,
          })
        }
      } catch { /* A failed snapshot request never changes task state. */ }
    }

    function disconnected() {
      clearTimeout(handshake)
      buffered = null
      if (closed || incompatible) return
      const current = taskRef.current
      if (!current || current.id !== id || terminalLive(current.status)) { setConnection('closed'); return }
      setConnection('connection lost')
      frames.pointer.publish(null)
      if (current.approvals.length) updateTask({ ...current, approvals: [] })
      const pending = control.current
      if (pending?.kind === 'stop') {
        noteRequest({ kind: 'stop', retry: true })
        setNotice('Connection lost before the backend confirmed Stop.')
      } else {
        noteRequest(null)
        setNotice('Connection lost. Task status will be checked without resending commands.')
      }
      if (!healthReconciled) { healthReconciled = true; void reconcile() }
      const delay = reconnectDelays[attempts++]
      if (delay === undefined) {
        setNotice('Automatic reconnection paused. Use Reconnect or check the backend. Commands have not been resent.')
      } else {
        retry = setTimeout(() => { setConnection('reconnecting'); connect() }, delay)
      }
    }

    function connect() {
      const current = taskRef.current
      if (closed || incompatible || !current || terminalLive(current.status)) return
      let socket: WebSocket
      try { socket = new WebSocket(taskSocketUrl(id)) }
      catch { disconnected(); return }
      socketRef.current = socket
      handshake = setTimeout(() => {
        if (socketRef.current === socket && socket.readyState !== WebSocket.OPEN) socket.close()
      }, 8000)
      socket.onopen = () => {
        if (closed || socketRef.current !== socket) return
        clearTimeout(handshake)
        setConnection('connected')
        if (!control.current?.retry) setNotice('')
        buffered = []
        void reconcile().finally(() => {
          if (closed || socketRef.current !== socket || !buffered) return
          const events = buffered
          buffered = null
          events.sort((first, second) => first.sequence - second.sequence).forEach(consume)
        })
      }
      socket.onmessage = ({ data }) => {
        if (closed || incompatible || socketRef.current !== socket) return
        const prior = taskRef.current
        if (!prior || prior.id !== id) return
        const event = inspectMessage(data, id, -1)
        if (event === 'protocol mismatch') {
          incompatible = true
          if (prior.approvals.length) updateTask({ ...prior, approvals: [] })
          setConnection('protocol mismatch')
          setNotice('The live backend is using an unsupported protocol version. Check frontend and backend versions before reconnecting.')
          socket.close()
          return
        }
        if (!event) return
        if (event.type === 'browser.pointer') {
          if (event.sequence <= pointerSequence.current) return
          const pointer = readPointer(event.payload, surfaceOf(event.payload), Date.parse(event.timestamp))
          if (!pointer) return
          pointerSequence.current = event.sequence
          frames.pointer.publish(pointer)
          updatePage({ ...pageRef.current, pointer: true })
          return
        }
        if (event.type === 'browser.view') {
          if (event.sequence <= viewSequence.current) return
          viewSequence.current = event.sequence
          const view = readBrowserView(event.payload)
          const old = pageRef.current
          updatePage({ ...old, ...view, tabs: Array.isArray(event.payload.tabs) ? view.tabs : old.tabs })
          return
        }
        if (event.type === 'browser.frame') {
          if (event.sequence <= frameSequence.current) return
          const frame = readFrame(event.payload)
          const unavailable = event.payload.unavailable === true && event.payload.image == null
          if (!frame && !unavailable) return
          frameSequence.current = event.sequence
          attempts = 0
          healthReconciled = false
          if (frame) {
            lastFrameAt.current = performance.now()
            setStale(false)
            const meta = surfaceOf(event.payload)
            const captured = timestamp(event.payload.capturedAt)
            const capturedAt = Number.isFinite(captured) ? captured : Date.parse(event.timestamp)
            const transport = event.payload.transport === 'screencast' ? 'screencast' : 'screenshots'
            const previous = pageRef.current
            let reportedPointer = previous.pointer
            if (Object.hasOwn(event.payload, 'pointer') && event.sequence >= pointerSequence.current) {
              const pointer = readPointer(event.payload.pointer, meta, capturedAt)
              if (pointer || event.payload.pointer === null) {
                pointerSequence.current = event.sequence
                frames.pointer.publish(pointer ?? null)
                reportedPointer ||= Boolean(pointer)
              }
            }
            frames.publish({ ...frame, ...meta, capturedAt, transport })
            if (event.sequence >= viewSequence.current) {
              viewSequence.current = event.sequence
              const view = readBrowserView(event.payload)
              const sameTab = !meta.tabId || meta.tabId === previous.tabId
              updatePage({
                ...previous, ...meta, title: frame.title, url: frame.url, transport,
                activeTabId: view.activeTabId || previous.activeTabId,
                tabs: Array.isArray(event.payload.tabs) ? view.tabs : previous.tabs,
                loading: view.loading ?? (sameTab ? previous.loading : null), pointer: reportedPointer,
                target: Boolean(frame.target), unavailable: '',
              })
            } else {
              updatePage({ ...previous, transport, pointer: reportedPointer, target: Boolean(frame.target), unavailable: '' })
            }
          } else {
            frames.publish(null)
            frames.pointer.publish(null)
            updatePage({
              ...pageRef.current, title: string(event.payload.title), url: string(event.payload.url), target: false,
              unavailable: string(event.payload.reason) || 'The backend did not make this screenshot available.',
            })
          }
          return
        }
        if (buffered) {
          buffered.push(event)
          if (buffered.length > FEED_LIMIT) buffered.shift()
        } else consume(event)
      }
      socket.onerror = () => { if (!closed) socket.close() }
      socket.onclose = () => {
        if (socketRef.current !== socket) return
        socketRef.current = null
        disconnected()
      }
    }

    function consume(event: AgentMessage) {
      const prior = taskRef.current
      if (!prior || prior.id !== id || event.sequence <= cursor.current) return
      cursor.current = event.sequence
      attempts = 0
      healthReconciled = false
      // Keep the status snapshot race guard independent of screenshot traffic.
      if (event.type === 'task.status' || event.type === 'task.result' || event.type === 'task.error') revision.current++
      const next = reduceMessage(prior, event)
      updateTask(next)
      if (event.type === 'approval.resolved' && lockedApprovals.current.has(string(event.payload.approvalId))) setNotice('The backend resolved the approval request.')
      acknowledge(next.status)
      if (event.type === 'task.error' && !terminalLive(next.status)) void reconcile()
    }

    if (reconnectCount) setConnection('reconnecting')
    connect()
    return () => {
      closed = true
      clearTimeout(retry)
      clearTimeout(handshake)
      clearTimeout(finish)
      snapshot?.abort()
      const socket = socketRef.current
      socketRef.current = null
      socket?.close()
    }
  }, [taskId, frames, reconnectCount])

  function send(kind: CommandType, approvalId?: string) {
    const active = taskRef.current
    if (!active || terminalLive(active.status)) { setNotice('There is no live task to control.'); return false }
    const socket = socketRef.current
    if (!socket || socket.readyState !== WebSocket.OPEN) { setNotice('Command not sent. The live connection is unavailable.'); return false }
    const message = command(kind, approvalId)
    if (!message) return false
    if (kind === 'approve' || kind === 'reject') {
      if (!approvalId || lockedApprovals.current.has(approvalId) || !active.approvals.some(item => item.id === approvalId && !approvalExpired(item))
        || active.status === 'stopping' || control.current?.kind === 'stop') return false
    } else {
      if (kind === 'pause' && active.status !== 'running' || kind === 'resume' && active.status !== 'paused') return false
      const pending = control.current
      if (active.status === 'stopping' || (pending?.kind === 'stop' && (kind !== 'stop' || !pending.retry)) || (pending?.kind === kind && !pending.retry)) return false
    }
    try { socket.send(JSON.stringify(message)) }
    catch { setNotice('Command could not be sent. Reconnect and try again.'); return false }
    revision.current++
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

  function reconnect() {
    if (!taskRef.current || terminalLive(taskRef.current.status) || connection === 'connected') return
    setReconnectCount(value => value + 1)
  }

  return { task, connection, readiness, refreshHealth, starting, uncertain, error, notice, request, submitted, page, stale, frames, start, send, reconnect }
}
export type LiveSession = ReturnType<typeof useLiveSession>

import { useEffect, useRef, useState } from 'react'
import { motion } from 'motion/react'
import { Activity, AlertTriangle, Check, CircleAlert, Globe2, Maximize, Minimize, Pause, Play, Shield, Square } from 'lucide-react'
import { OperationIcon } from './route'
import { BrowserViewport } from './live-viewport'
import { approvalExpired, statusLabel, terminalLive, type Connection, type LiveAction, type LiveEntry, type LiveTask, type SafetyLevel } from './live-protocol'
import type { LiveSession } from './live-session'

type Panel = 'activity' | 'safety'
const safetyStyle: Record<SafetyLevel, string> = {
  Informational: 'info', Allowed: 'allowed', 'Attention required': 'attention',
  'Approval required': 'attention', Blocked: 'blocked', Failed: 'blocked',
}
const actionStyle = { Pending: 'pending', 'In progress': 'active', Completed: 'done', Failed: 'failed', Blocked: 'failed' }
const connectionText: Record<Connection, string> = { connected: 'Connected', closed: 'Stream ended', connecting: 'Connecting', 'connection lost': 'Connection lost', reconnecting: 'Reconnecting', 'protocol mismatch': 'Protocol mismatch' }

function domain(url: string) {
  try { return new URL(url).hostname || url } catch { return url }
}
function readableTime(timestamp: string) {
  return new Intl.DateTimeFormat(undefined, { hour: '2-digit', minute: '2-digit', second: '2-digit' }).format(new Date(timestamp))
}

function BrowserPanel({ session, still }: { session: LiveSession; still: boolean }) {
  const windowRef = useRef<HTMLElement>(null)
  const [fullscreen, setFullscreen] = useState(false)
  const [feedback, setFeedback] = useState('')
  useEffect(() => {
    const update = () => setFullscreen(document.fullscreenElement === windowRef.current)
    document.addEventListener('fullscreenchange', update)
    return () => document.removeEventListener('fullscreenchange', update)
  }, [])
  async function toggleFullscreen() {
    try {
      if (document.fullscreenElement === windowRef.current) await document.exitFullscreen()
      else if (windowRef.current?.requestFullscreen) await windowRef.current.requestFullscreen()
      else setFeedback('Fullscreen is unavailable in this browser.')
    } catch { setFeedback('Fullscreen could not open.') }
  }

  const page = session.page
  return <section ref={windowRef} id="observe-panel" className="live-window" aria-label="Live Browser">
    {page.tabs.length > 0 && <ul className="remote-tabs" aria-label="Remote browser tabs">
      {page.tabs.map(tab => <li key={tab.id} aria-current={tab.id === page.activeTabId ? 'true' : undefined} title={tab.url || undefined}>
        {tab.title || tab.url || 'Untitled tab'}{tab.id === page.activeTabId && <span className="sr-only"> · Active tab</span>}
      </li>)}
    </ul>}
    <div className="live-window-bar">
      <div className="remote-location">
        <h2>{page.title || 'Live Browser'}</h2>
        <p><Globe2 size={15} aria-hidden="true" /> {page.url || 'No browser URL reported yet'}</p>
      </div>
      <button className="chip" type="button" onClick={() => { void toggleFullscreen() }}>{fullscreen ? <Minimize size={16} /> : <Maximize size={16} />}{fullscreen ? 'Exit fullscreen' : 'Fullscreen'}</button>
    </div>
    <div className="live-window-facts">
      <span className={'watch-connection ' + (session.connection === 'connected' ? 'online' : '')}>{session.connection === 'connected' ? 'Live' : connectionText[session.connection]}</span>
      <span>{page.transport === 'screencast' ? 'Continuous stream' : 'Reduced-rate observation'}</span>
      {!page.pointer && <span>Cursor tracking unavailable</span>}
      {page.target && <span>Target element highlighted</span>}
      {page.loading === true && <span>Loading page</span>}
      {(session.stale || session.connection !== 'connected') && !page.unavailable && (page.title || page.url) && <span>Last received frame</span>}
    </div>
    {feedback && <p role="status" className="live-explanation">{feedback}</p>}
    <BrowserViewport frames={session.frames} unavailable={page.unavailable} viewportId={page.viewportId} tabId={page.activeTabId || page.tabId} connected={session.connection === 'connected'} still={still} />
    {fullscreen && <div className="live-window-bar live-window-foot"><LiveControls session={session} /></div>}
  </section>
}
const currentAction = (actions: LiveAction[]) => [...actions].reverse().find(action => action.state === 'In progress') ?? actions.at(-1)

function LiveControls({ session }: { session: LiveSession }) {
  const status = session.task?.status
  const available = session.connection === 'connected' && Boolean(status && !terminalLive(status))
  const pending = session.request
  const paused = status === 'paused'
  return <div className="inline-actions live-controls">
    <button className="chip" type="button" disabled={!available || !['running', 'paused'].includes(status ?? '') || Boolean(pending)} onClick={() => session.send(paused ? 'resume' : 'pause')}>
      {paused ? <Play size={16} /> : <Pause size={16} />}{paused ? 'Resume' : 'Pause'}
    </button>
    <button className="chip emergency-stop" type="button" disabled={!available || status === 'stopping' || pending?.kind === 'stop' && !pending.retry}
      onClick={() => session.send('stop')}><Square size={15} /> {pending?.retry ? 'Retry Emergency Stop' : 'Emergency Stop'}</button>
  </div>
}

function Entry({ entry }: { entry: LiveEntry }) {
  return <>
    {entry.operation && <p><strong>Operation</strong> {entry.operation}</p>}
    {entry.destination && <p><strong>Destination</strong> <span className="live-address">{entry.destination}</span></p>}
    {entry.description && <p>{entry.description}</p>}
    {entry.result && <p><strong>Observed result</strong> {entry.result}</p>}
    {entry.evidence && <blockquote><strong>Evidence</strong><br />{entry.evidence}</blockquote>}
  </>
}
function Feed({ entries, selected, omitted }: { entries: LiveEntry[]; selected: LiveAction | null; omitted: number }) {
  useEffect(() => {
    if (selected === null) return
    document.getElementById('live-event-' + selected.sequence)?.querySelector('summary')?.focus()
  }, [selected])
  return <section id="observe-panel" className="tool-panel live-panel" aria-labelledby="feed-heading">
    <h2 id="feed-heading">Activity Feed</h2>
    {omitted > 0 && <p>Showing recent activity. {omitted} older events are outside this view.</p>}
    {selected && !entries.some(entry => entry.sequence === selected.sequence) && <details id={'live-event-' + selected.sequence} open><summary>{selected.label} · {selected.status}</summary><Entry entry={selected} /></details>}
    {entries.length === 0 ? <p>Waiting for events from the live backend.</p> : <ol className="live-feed" role="list">
      {entries.map(entry => <li key={entry.sequence}><details id={'live-event-' + entry.sequence} open={selected?.sequence === entry.sequence || undefined}>
        <summary><time dateTime={entry.timestamp}>{readableTime(entry.timestamp)}</time><strong>{entry.label}</strong><span className="status-pill">{entry.status}</span></summary>
        <div className="live-event-details"><Entry entry={entry} /></div>
      </details></li>)}
    </ol>}
  </section>
}

function Safety({ session, read, focus, partial }: { session: LiveSession; read: (text: string) => void; focus: number; partial: boolean }) {
  const heading = useRef<HTMLHeadingElement>(null)
  useEffect(() => { if (focus) heading.current?.focus() }, [focus])
  const approvals = session.task?.approvals ?? []
  const [expiryTick, setExpiryTick] = useState(0)
  useEffect(() => {
    const now = Date.now()
    const next = Math.min(...approvals.map(item => Date.parse(item.expiresAt ?? '')).filter(value => value > now))
    if (Number.isFinite(next)) {
      const timer = setTimeout(() => setExpiryTick(value => value + 1), Math.min(next - now + 25, 2_147_483_647))
      return () => clearTimeout(timer)
    }
  }, [approvals, expiryTick])
  const alerts = session.task?.entries.filter(entry => entry.safety) ?? []
  const blocked = session.connection !== 'connected' || session.task?.status === 'stopping' || session.request?.kind === 'stop'
  return <section id="observe-panel" className="tool-panel live-panel" aria-labelledby="safety-heading">
    <h2 ref={heading} tabIndex={-1} id="safety-heading">Safety Monitor</h2>
    {session.request?.kind === 'stop' && <p>{session.request.retry ? 'Stop unconfirmed.' : 'Stop requested. Waiting for the backend.'}</p>}
    {session.task?.status === 'awaiting_approval' && approvals.length === 0 && <p>Waiting for the backend to confirm the outstanding approval.</p>}
    {partial && <p>Older safety events may be outside this view.</p>}
    <p>Safety decisions and approval requests are reported by the live backend.</p>
    {approvals.map(item => {
      const sent = Object.hasOwn(session.submitted, item.id) ? session.submitted[item.id] : undefined
      const expired = approvalExpired(item)
      const explanation = item.description + ' Destination: ' + (item.destination || 'not provided') + '. Information: ' + (item.dataSummary || 'not provided') + '. Consequence: ' + (item.consequence || 'not provided') + '. Reason: ' + (item.reason || 'not provided') + '.'
      return <section key={item.id} className="checkpoint live-approval" aria-label={'Approval required · ' + item.description}>
        <span className="status-pill safety-attention"><AlertTriangle size={15} /> Approval required</span>
        <h3>{item.description}</h3>
        <dl className="inspection">
          <div><dt>Destination</dt><dd className="live-address">{item.destination || 'Not provided'}</dd></div>
          <div><dt>Information involved</dt><dd>{item.dataSummary || 'Not provided'}</dd></div>
          <div><dt>Possible consequence</dt><dd>{item.consequence || 'Not provided'}</dd></div>
          <div><dt>Reason for confirmation</dt><dd>{item.reason || 'Not provided'}</dd></div>
          {item.expiresAt && <div><dt>Approval deadline</dt><dd><time dateTime={item.expiresAt}>{new Date(item.expiresAt).toLocaleTimeString()}</time>{expired && ' · Expired'}</dd></div>}
        </dl>
        <div className="inline-actions">
          <button className="solid" type="button" disabled={blocked || expired || Boolean(sent) || !item.destination || !item.dataSummary || !item.consequence || !item.reason} onClick={() => session.send('approve', item.id)}>Approve</button>
          <button className="chip" type="button" disabled={blocked || expired || Boolean(sent)} onClick={() => session.send('reject', item.id)}>Reject</button>
          <button className="chip" type="button" onClick={() => read(explanation)}>Read proposed action</button>
        </div>
        {sent ? <p>{sent === 'approve' ? 'Approval' : 'Rejection'} sent. Waiting for the backend decision.</p>
          : !item.destination || !item.dataSummary || !item.consequence || !item.reason ? <p>Approval is unavailable until the backend provides the decision details.</p> : null}
      </section>
    })}
    {alerts.length === 0 ? <p>No safety events have been received.</p> : <ol className="live-feed" role="list">
      {alerts.map(entry => <li key={entry.sequence}><details>
        <summary><time dateTime={entry.timestamp}>{readableTime(entry.timestamp)}</time><strong>{entry.label}</strong><span className={'status-pill safety-' + safetyStyle[entry.safety!]}>{entry.safety}</span></summary>
        <div className="live-event-details"><Entry entry={entry} /></div>
      </details></li>)}
    </ol>}
  </section>
}

type ChartPoint = { action: LiveAction; column: number; lane: number }
function routePoints(actions: LiveAction[]) {
  const nextLane = new Map<number, number>()
  const points: ChartPoint[] = []
  const used = new Map<string, ChartPoint>()
  for (const action of actions) {
    const parent = used.get(action.parent)
    const column = parent ? parent.column + 1 : (points.at(-1)?.column ?? -1) + 1
    const lane = Math.max(parent?.lane ?? 0, nextLane.get(column) ?? 0)
    const point = { action, column, lane }
    nextLane.set(column, lane + 1)
    points.push(point)
    used.set(action.id, point)
  }
  return { points, used }
}

function LiveRoute({ actions, approvals, still, inspect }: { actions: LiveAction[]; approvals: string[]; still: boolean; inspect: (entry: LiveAction) => void }) {
  if (!actions.length) return <p className="live-explanation">The route appears when the backend reports actions.</p>
  const { points, used } = routePoints(actions)
  const width = Math.max(...points.map(point => point.column)) + 1
  const height = Math.max(...points.map(point => point.lane)) + 1
  const active = currentAction(actions)
  return <details className="live-route" open>
    <summary>Live execution route</summary>
    <div className="live-route-scroll">
      <div className="live-route-map" style={{ '--columns': width, '--lanes': height } as React.CSSProperties}>
        <svg className="live-edges route-lines" viewBox={'0 0 ' + width * 140 + ' ' + height * 102} preserveAspectRatio="none" aria-hidden="true">
          {points.map(point => {
            const parent = used.get(point.action.parent)
            if (!parent || parent.column >= point.column) return null
            const x = parent.column * 140 + 70
            const y = parent.lane * 102 + 30
            const endX = point.column * 140 + 70
            const endY = point.lane * 102 + 30
            const mid = (x + endX) / 2
            return <motion.path key={point.action.id} d={`M${x},${y} C${mid},${y} ${mid},${endY} ${endX},${endY}`}
              className={point.action.state === 'Pending' ? 'route-pending' : 'route-drawn'}
              initial={still || point.action.state === 'Pending' ? false : { pathLength: 0 }} animate={point.action.state === 'Pending' ? undefined : { pathLength: 1 }} transition={{ duration: still ? 0 : .55 }} />
          })}
        </svg>
        <ol className="live-route-list route" role="list" aria-label="Live route steps">
          {points.map(({ action, column, lane }) => {
            const Icon = OperationIcon(action.operation)
            const approval = approvals.includes(action.id)
            return <li key={action.id} className={approval ? 'gate' : actionStyle[action.state]} style={{ gridColumn: column + 1, gridRow: lane + 1 }}>
              <button className="route-node" type="button" aria-current={action.id === active?.id ? 'step' : undefined} onClick={() => inspect(action)}>
                <span className="node-disc"><Icon size={18} />{action.state === 'Failed' ? <CircleAlert className="node-mark" size={12} /> : action.state === 'Completed' ? <Check className="node-mark" size={12} /> : null}</span>
                <span className="node-label">{action.label}</span><span className="node-state">{approval ? 'Approval required' : action.state}</span>
              </button>
            </li>
          })}
        </ol>
      </div>
    </div>
  </details>
}

function Result({ task, read }: { task: LiveTask; read: (text: string) => void }) {
  const result = task.result
  if (!result) return null
  const completed = task.actions.filter(action => action.state === 'Completed')
  const interventions = task.entries.filter(entry => ['Blocked', 'Approved', 'Rejected', 'approved', 'rejected'].includes(entry.status))
  const summary = [result.outcome, result.summary, result.limitations].filter(Boolean).join('. ')
  return <section className="tool-panel live-result" aria-labelledby="live-result-heading">
    <h2 id="live-result-heading">Task result</h2>
    <p className="status-pill">{result.outcome}</p>
    <p>{result.summary || 'The backend supplied no result summary.'}</p>
    {result.evidence && <blockquote><strong>Backend evidence</strong><br />{result.evidence}</blockquote>}
    {result.limitations && <p><strong>Limitations</strong> {result.limitations}</p>}
    {result.sources.length > 0 && <div><h3>Sources</h3><ul>{result.sources.map((source, index) => <li key={source.url + index}><a className="live-address" href={source.url} target="_blank" rel="noreferrer">{source.title} · {source.url}</a></li>)}</ul></div>}
    {(completed.length > 0 || interventions.length > 0) && <details><summary>Recorded actions and safety decisions</summary>
      <ul>{completed.map(action => <li key={action.id}>{action.label} · Completed</li>)}{interventions.map(entry => <li key={entry.sequence}>{entry.label} · {entry.status}{entry.destination && ' · ' + entry.destination}</li>)}</ul>
    </details>}
    <button className="text-button" type="button" onClick={() => read(summary)}>Read result summary</button>
  </section>
}

export function LiveObserve({ session, still, read }: { session: LiveSession; still: boolean; read: (text: string) => void }) {
  const [watching, setWatching] = useState(true)
  const [panel, setPanel] = useState<Panel | null>(null)
  const [selected, setSelected] = useState<LiveAction | null>(null)
  const [reviewFocus, setReviewFocus] = useState(0)
  const task = session.task
  if (!task) return null
  const approval = task.approvals[0]
  const action = currentAction(task.actions)
  function select(next: Panel) { setSelected(null); setPanel(previous => previous === next ? null : next) }
  const status = session.request?.kind === 'stop' && task.status !== 'stopping' && !terminalLive(task.status)
    ? session.connection !== 'connected' || session.request.retry ? 'Stop unconfirmed' : 'Stop requested'
    : statusLabel[task.status]
  const reconnect = !terminalLive(task.status) && ['connection lost', 'protocol mismatch'].includes(session.connection)
  return <section className="execution live-observe" aria-labelledby="live-heading">
    <div className="execution-lead">
      <div><p className="eyebrow">Live execution</p><h1 id="live-heading">{task.instruction}</h1></div>
      <div className="inline-actions"><span className="status-pill">{status}</span><span className="status-pill">{connectionText[session.connection]}</span></div>
    </div>
    <div className="live-command-strip">
      <button className={watching ? 'chip' : 'solid'} type="button" aria-expanded={watching} aria-controls={watching ? 'observe-panel' : undefined} onClick={() => setWatching(!watching)}><Globe2 size={17} />{watching ? 'Minimise Observe' : 'Watch Agent'}</button>
      <LiveControls session={session} />{reconnect && <button className="chip" type="button" onClick={session.reconnect}>Reconnect</button>}
      <p>Emergency Stop cannot undo completed actions.</p>
    </div>
    {session.notice && <p className="live-explanation" role="status">{session.notice}</p>}
    {task.error && <p className="live-explanation" role="alert">{task.error}</p>}
    <div className={'observe-workspace' + (watching ? '' : ' watch-hidden')}>
      {watching && <BrowserPanel session={session} still={still} />}
      <aside className="observe-sidebar" aria-label="Execution details">
        <section className="current-operation">
          <p className="eyebrow">Current action</p>
          <h2>{approval ? 'Waiting for approval' : action?.label || 'Waiting for browser actions'}</h2>
          <p>{approval?.description || action?.description || action?.state || status}</p>
          {approval && <button className="chip" type="button" aria-expanded={true} onClick={() => { setPanel('safety'); setReviewFocus(value => value + 1) }}>Review action</button>}
        </section>
        <div className="detail-tools" aria-label="Live Observe details">
          <button className="chip" type="button" aria-expanded={panel === 'activity'} onClick={() => select('activity')}><Activity size={17} /> Activity Feed</button>
          <button className="chip" type="button" aria-expanded={panel === 'safety' || Boolean(approval)} disabled={Boolean(approval) && panel === 'safety'} onClick={() => select('safety')}><Shield size={17} /> Safety Monitor</button>
        </div>
        {(approval || panel === 'safety') && <Safety session={session} read={read} focus={reviewFocus} partial={task.omittedEntries > 0} />}
        {panel === 'activity' && <Feed entries={task.entries} selected={selected} omitted={task.omittedEntries} />}
        <LiveRoute actions={task.actions} approvals={task.approvals.map(item => item.actionId)} still={still} inspect={entry => { setSelected(entry); setPanel('activity') }} />
        {task.omittedActions > 0 && <p className="live-explanation">The route shows the latest {task.actions.length} actions.</p>}
      </aside>
    </div>
    {task.result && <Result task={task} read={read} />}
  </section>
}

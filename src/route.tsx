import { motion } from 'motion/react'
import {
  ArrowUpRight, BadgeCheck, Check, CircleAlert, ClipboardList, Compass, FileSearch, GitBranch,
  List, ListFilter, CalendarDays, Package, ScanText, Search, Send, ShieldCheck, SlidersHorizontal,
  Square, Waypoints, type LucideIcon,
} from 'lucide-react'
import type { AgentEvent, Run } from './engine'

const icons: Record<string, LucideIcon> = {
  understand: ScanText, explore: Compass, calendar: CalendarDays, compare: SlidersHorizontal,
  form: ClipboardList, approve: ShieldCheck, verify: BadgeCheck, search: Search, filter: ListFilter,
  package: Package, fileSearch: FileSearch, summary: List, input: ClipboardList, send: Send, branch: GitBranch,
}

export function OperationIcon(operation: string): LucideIcon {
  if (operation === 'navigate' || operation === 'open') return Compass
  if (operation === 'submit') return Send
  if (operation === 'inspect') return FileSearch
  if (operation === 'fill') return ClipboardList
  return icons[operation] ?? Waypoints
}

const stateClass: Record<AgentEvent['status'], string> = {
  Pending: 'pending', 'In progress': 'active', Completed: 'done', 'Approval required': 'gate',
  'Input required': 'gate', Failed: 'failed', Verified: 'verified', Stopped: 'stopped',
}

export function Route({ run, inspect, still }: { run: Run; inspect: (event: AgentEvent) => void; still: boolean }) {
  const events = run.events
  const branchIndex = events.findIndex(event => event.branch)
  const hasBranch = branchIndex !== -1 && branchIndex <= run.index
  const drawn = events.filter((event, i) => i !== branchIndex || hasBranch)
  const x = (i: number) => (i + .5) * 1000 / events.length
  const segments = drawn.slice(1).map((end, i) => {
    const start = drawn[i]
    const from = events.indexOf(start)
    const to = events.indexOf(end)
    const startY = start.branch ? 96 : 34
    const endY = end.branch ? 96 : 34
    const middle = (x(from) + x(to)) / 2
    return { end, to, d: 'M ' + x(from) + ' ' + startY + ' C ' + middle + ' ' + startY + ', ' + middle + ' ' + endY + ', ' + x(to) + ' ' + endY }
  })
  const active = segments.find(segment => segment.to === run.index)
  return (
    <div className={'route' + (hasBranch ? ' branched' : '')}>
      <svg className="route-lines" width="100%" height={hasBranch ? 120 : 64} viewBox={hasBranch ? '0 0 1000 120' : '0 0 1000 64'} preserveAspectRatio="none" aria-hidden="true">
        {hasBranch && <path d={'M ' + x(branchIndex - 1) + ' 34 H ' + x(branchIndex + 1)} className="route-bypass" />}
        {segments.map(({ end, d }) => <path key={end.id} d={d} className="route-pending" />)}
        {segments.filter(({ to }) => to <= run.index).map(({ end, to, d }) => (
          <motion.path key={end.id + d} d={d} className="route-drawn"
            initial={still || to < run.index ? false : { pathLength: 0 }}
            animate={{ pathLength: 1 }} transition={{ duration: still ? 0 : .78, ease: 'easeOut' }} />
        ))}
        {active && !still && run.status === 'Running' && (
          <circle className="route-spark" r="3"><animateMotion key={active.d} dur="1.12s" path={active.d} fill="freeze" /></circle>
        )}
      </svg>
      <ol className="route-steps" aria-label="Execution steps" style={{ gridTemplateColumns: 'repeat(' + events.length + ', minmax(0, 1fr))' }}>
        {events.map((event, i) => {
          if (event.branch && !hasBranch) return null
          const Icon = OperationIcon(event.operation)
          const Marker = event.status === 'Completed' ? Check : event.status === 'Failed' ? CircleAlert : event.status === 'Stopped' ? Square : null
          return (
            <li key={event.id} className={stateClass[event.status] + (event.branch ? ' branch-node' : '')} style={{ gridColumn: i + 1 }}>
              <button className="route-node" type="button" onClick={() => inspect(event)} aria-current={run.index === i ? 'step' : undefined}>
                <span className="node-disc"><Icon size={19} />{Marker && <Marker className="node-mark" size={13} />}</span>
                <span className="node-label">{event.label}</span>
                <span className="node-state">{event.status}</span>
              </button>
            </li>
          )
        })}
      </ol>
    </div>
  )
}

export function Evidence({ event }: { event: AgentEvent }) {
  if (event.status === 'Pending' || event.status === 'In progress' || event.status === 'Stopped') {
    return <p>Evidence appears once this step has an outcome.</p>
  }
  return <blockquote>{event.evidence}</blockquote>
}

export function Inspector({ event }: { event: AgentEvent }) {
  const resolved = !['Pending', 'In progress', 'Stopped'].includes(event.status)
  return <>
    <span className={'status-pill ' + stateClass[event.status]}>{event.status}</span>
    <dl className="inspection">
      <div><dt>{resolved ? 'Action' : 'Planned operation'}</dt><dd>{resolved ? event.action : event.label}</dd></div>
      <div><dt>Why this step</dt><dd>{event.reason}</dd></div>
      <div><dt>Preview destination</dt><dd className="address"><ArrowUpRight size={15} />{event.websiteUrl}</dd></div>
      {event.duration !== undefined && <div><dt>Elapsed</dt><dd>{(event.duration / 1000).toFixed(1)} seconds</dd></div>}
    </dl>
    <h3>Sample evidence</h3>
    <Evidence event={event} />
  </>
}




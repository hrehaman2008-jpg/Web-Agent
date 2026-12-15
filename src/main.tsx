import { useEffect, useRef, useState, type FormEvent } from 'react'
import { createRoot } from 'react-dom/client'
import { AnimatePresence, motion, MotionConfig, useReducedMotion } from 'motion/react'
import { Activity, ArrowRight, ArrowUpRight, ClipboardList, FileText, House, Info, Link2, Mic, Search, Settings, UserRoundCheck, X } from 'lucide-react'
import { classify, createRun, examples, stopRun, transition, type AgentEvent, type Run } from './engine'
import { Inspector, Route } from './route'
import { commandFor, context, inputOptions, review } from './agent-assist'
import { useSpeaker, useVoice } from './speech'
import { defaults, Environment, Modal, readStored, Settings as PreferencesForm, Waymark, writeStored, type Preferences } from './chrome'
import { Access, announcement, Execution, Help, History, terminal, tools, type Tool } from './workspaces'
import { LiveObserve } from './live-observe'
import { readinessBlocker } from './backend-client'
import { useLiveSession } from './live-session'
import { statusLabel, terminalLive } from './live-protocol'
import './style.css'
import './live-observe.css'

type View = 'home' | 'run' | 'live' | 'activity' | 'help' | 'access'
type DialogState = { key: 'settings' } | { key: 'inspect'; run: Run; eventId: string }
const navItems = [{ label: 'Home', view: 'home', Icon: House }, { label: 'Activity', view: 'activity', Icon: Activity }, { label: 'Help', view: 'help', Icon: Info }] as const
const shortcutIcons = [Search, FileText, UserRoundCheck, ClipboardList]

const interruptedMode = (value: string) => ['connection lost', 'reconnecting', 'protocol mismatch'].includes(value)

function App() {
  const [prefs, setPrefs] = useState<Preferences>(() => ({ ...defaults, ...readStored('wayfarer.preferences', defaults) }))
  const [history, setHistory] = useState<Run[]>(() => readStored('wayfarer.history', []))
  const [view, setView] = useState<View>('home')
  const [executionMode, setExecutionMode] = useState<'demo' | 'live'>('demo')
  const live = useLiveSession()
  const [tool, setTool] = useState<Tool | null>(null)
  const [task, setTask] = useState(examples[2].instruction)
  const [target, setTarget] = useState('')
  const [targetOpen, setTargetOpen] = useState(false)
  const [formError, setFormError] = useState('')
  const [run, setRun] = useState<Run | null>(null)
  const [archived, setArchived] = useState<Run | null>(null)
  const [dialog, setDialog] = useState<DialogState | null>(null)
  const [reading, setReading] = useState('')
  const taskRef = useRef<HTMLTextAreaElement>(null)
  const mainRef = useRef<HTMLElement>(null)
  const dialogTrigger = useRef<HTMLElement | null>(null)
  const changeFocus = useRef(false)
  const [commandNotice, setCommandNotice] = useState('')
  const approvalIntent = useRef<{ eventId: string; expires: number; spoken: boolean } | null>(null)
  const voiceAction = useRef<(text: string, confidence?: number, spoken?: boolean) => void>(() => {})
  const speaker = useSpeaker(prefs.rate, prefs.voiceURI)
  const voice = useVoice((text, final, confidence, commands) => {
    if (commands) {
      if (final) { setTask(text); voiceAction.current(text, confidence, true) }
    } else { setTask(text); setFormError('') }
  }, speaker.state !== 'idle')
  const systemStill = useReducedMotion()
  const still = prefs.motion || Boolean(systemStill)
  const shown = archived ?? run
  const route = view === 'run' ? shown : null
  const activeRun = Boolean(run && !terminal(run))
  const activeLive = Boolean(live.task && !terminalLive(live.task.status))
  const modeLocked = activeLive || activeRun || live.starting || live.uncertain
  const backendLabel = live.connection === 'connected' ? 'Live connected' : interruptedMode(live.connection) ? 'Live connection interrupted' : ({ unchecked: 'Backend unchecked', checking: 'Checking backend', reachable: 'Backend reachable', starting: 'Backend starting', unavailable: 'Backend unavailable' })[live.readiness.transport]
  const liveContext = Boolean(live.task && (activeLive || view === 'live' || view === 'access' && executionMode === 'live'))
  const liveTask = liveContext ? live.task : null
  const interrupted = interruptedMode(live.connection)
  const latest = liveTask ? (interrupted ? live.notice + ' ' : '') + liveTask.announcement : announcement(run)
  const backendBlocker = executionMode === 'live' ? readinessBlocker(live.readiness) : ''
  const inspected = dialog?.key === 'inspect'
    ? (dialog.run.id === run?.id ? run : dialog.run)?.events.find(event => event.id === dialog.eventId) : undefined
  const spring = still ? { duration: 0 } : { type: 'spring' as const, duration: .52, bounce: .06 }

  useEffect(() => {
    if (view === 'home' && executionMode === 'live' && !activeLive && !live.starting) void live.refreshHealth()
  }, [executionMode, view])
  useEffect(() => { writeStored('wayfarer.preferences', prefs) }, [prefs])
  useEffect(() => { writeStored('wayfarer.history', history) }, [history])
  useEffect(() => {
    if (run?.status !== 'Running') return
    const timer = window.setTimeout(() => setRun(previous => previous === run ? transition(run) : previous), 1200)
    return () => window.clearTimeout(timer)
  }, [run])
  useEffect(() => {
    if (run && terminal(run)) setHistory(previous => previous.some(item => item.id === run.id) ? previous : [run, ...previous].slice(0, 40))
  }, [run])
  const lastSpoken = useRef('')
  useEffect(() => {
    if ((!run && !liveTask) || !prefs.spoken || lastSpoken.current === latest) return
    const priority = liveTask
      ? interrupted || liveTask.status === 'stopping' || terminalLive(liveTask.status) || /^(Approval required|Blocked|Task error|Attention required)\./.test(liveTask.announcement)
      : Boolean(run && ['Approval required', 'Input required', 'Stopped', 'Verified'].includes(run.status))
    lastSpoken.current = latest
    if (speaker.state === 'idle' || priority) play(latest)
  }, [latest, prefs.spoken])
  useEffect(() => {
    if (!changeFocus.current) return
    mainRef.current?.focus()
    changeFocus.current = false
  }, [view])
  useEffect(() => {
    const composer = taskRef.current
    if (!composer) return
    composer.style.height = '0px'
    const minimum = parseFloat(getComputedStyle(composer).lineHeight)
    composer.style.height = Math.max(minimum, composer.scrollHeight) + 'px'
  }, [task, view, prefs.scale, prefs.line, prefs.letter, prefs.readable])

  function navigate(next: View) {
    if (next === view) return
    changeFocus.current = true
    setView(next)
  }
  function openAccess(selected: Tool | null = null) {
    setTool(selected)
    navigate('access')
  }
  function openDialog(next: DialogState) {
    dialogTrigger.current = document.activeElement instanceof HTMLElement ? document.activeElement : null
    setDialog(next)
  }
  function closeDialog(restoreFocus = true) {
    setDialog(null)
    if (restoreFocus) requestAnimationFrame(() => dialogTrigger.current?.focus())
  }
  function openRun(item?: Run) {
    setArchived(item ?? null)
    navigate('run')
  }
  function selectHome() {
    setArchived(null)
    navigate('home')
  }
  function pickExample(instruction: string) {
    setTask(instruction)
    setFormError('')
    navigate('home')
    requestAnimationFrame(() => taskRef.current?.focus())
  }
  function start(event?: FormEvent) {
    event?.preventDefault()
    launch(task)
  }
  function launch(value: string, guided = false) {
    if (activeLive) { navigate('live'); return }
    if (activeRun) { openRun(); return }
    if (live.starting || live.uncertain || executionMode === 'live' && !guided && backendBlocker) return
    const instruction = value.trim()
    if (!instruction) { setFormError('Enter an instruction to start a preview.'); taskRef.current?.focus(); return }
    let destination = ''
    if (target.trim()) {
      try {
        const url = new URL(target.trim())
        if (!['http:', 'https:'].includes(url.protocol) || url.username || url.password) throw Error()
        destination = url.href
      } catch {
        setFormError('Enter an HTTP or HTTPS website address, such as https://example.org.')
        setTargetOpen(true)
        requestAnimationFrame(() => document.getElementById('target')?.focus())
        return
      }
    }
    if (executionMode === 'live' && !guided) {
      setFormError('')
      setCommandNotice('')
      void live.start(instruction, destination || null).then(started => { if (started) navigate('live') })
      return
    }
    const category = classify(instruction)
    if (!category) {
      setFormError('This instruction is outside the preview. Try Search, Compare, Register, Fill a form or the recovery example in Help.')
      return
    }
    setFormError('')
    approvalIntent.current = null
    if (guided) setExecutionMode('demo')
    setRun(createRun(instruction, category, destination))
    setArchived(null)
    if (!guided) openRun()
  }

  function respond(text: string, announce = true) {
    setCommandNotice(text)
    if (announce) play(text)
  }

  voiceAction.current = (text, confidence, spoken = false) => {
    const { key, index } = commandFor(text)
    const intent = approvalIntent.current
    if (key !== 'confirm' && key !== 'repeat') approvalIntent.current = null
    if (dialog) { respond('Close the dialog before running another command.', false); return }
    if (key === 'home') { selectHome(); return }
    if (key === 'silent') { speaker.stop(); return }
    if (key === 'repeat') { respond(reading || latest); return }
    if (liveTask) {
      const action = [...liveTask.actions].reverse().find(item => item.state === 'In progress') ?? liveTask.actions.at(-1)
      const approval = liveTask.approvals[0]
      if (key === 'pause' || key === 'resume' || key === 'stop') {
        const sent = live.send(key)
        respond(sent ? 'Live ' + key + ' requested. Waiting for the backend.' : 'The command is unavailable. Check the live connection and task status.')
        return
      }
      if (key === 'review' || key === 'approval' || key === 'confirm' || key === 'reject') {
        respond(approval ? approval.description + '. Destination: ' + approval.destination + '. Information: ' + approval.dataSummary + '. ' + approval.consequence + '. ' + approval.reason + '. Open the Safety Monitor to make your decision.' : 'The backend has not reported an approval request.')
        return
      }
      if (key === 'page') {
        respond(live.page.title || live.page.url ? 'Live browser. ' + (live.page.title || 'Page title unavailable.') + ' ' + live.page.url + (live.page.target ? '. A target element is highlighted.' : '') : 'The backend has not sent a browser frame.')
        return
      }
      if (key === 'location' || key === 'inspect' || key === 'next' || key === 'options' || key === 'errors') {
        const overview = 'Live task ' + statusLabel[liveTask.status].toLowerCase() + '. ' + (action ? action.label + '. ' + action.description : 'Waiting for browser operations.')
        respond(key === 'errors' && liveTask.error ? liveTask.error : key === 'next' ? 'Waiting for the backend to report the next action. ' + overview : overview)
        return
      }
      if (activeLive) { respond('A live task is already active. Open Live execution to follow it.'); return }
    }
    if (key === 'location' || key === 'next' || key === 'options' || key === 'page' || key === 'errors' || key === 'review') {
      const action = { location: 'Where am I?', next: 'What happens next?', options: 'Explain choices', page: 'Describe page', errors: 'Error recovery', review: 'Review before submitting' }[key]
      respond(context(run, action)); return
    }
    if (!activeRun && (key === 'start' || classify(text) || executionMode === 'live' && /^(find|search|open|go to|compare|register|read|navigate|summari[sz]e)\b/i.test(text))) { launch(key === 'start' ? task : text); return }
    if (!run || !activeRun) { respond('There is no active task. Try a sample instruction such as “Find a free AI workshop.”'); return }
    if (key === 'inspect') { inspect(run, run.events[run.index]); return }
    if (key === 'pause' && run.status === 'Running') { setRun({ ...run, status: 'Paused' }); respond('Task paused.'); return }
    if (key === 'resume' && run.status === 'Paused') { setRun({ ...run, status: 'Running' }); respond('Task resumed.'); return }
    if (key === 'stop' || key === 'reject' && run.status === 'Approval required') {
      const stopped = stopRun(run, key === 'reject')
      setRun(stopped); respond(stopped.summary); return
    }
    if (key === 'select' && run.status === 'Input required') {
      const choice = inputOptions(run)[index]
      if (!choice) { respond('That option is unavailable. Ask me to read your options.'); return }
      if (run.events[run.index].operation === 'choose' && choice.value !== 'practical') { respond('That workshop is full or has a fee. Ask me to read your options.'); return }
      setRun(transition(run, choice.value)); respond('Selected ' + choice.label + '.'); return
    }
    if (run.status === 'Approval required' && (key === 'approval' || key === 'confirm')) {
      const eventId = run.events[run.index].id
      const reliable = !spoken || (confidence !== undefined && confidence >= .78)
      if (!reliable) {
        approvalIntent.current = null
        respond(review(run) + ' Voice confidence was too low. Say “Approve” clearly to restart confirmation, or use the Approve button.')
        return
      }
      if (key === 'confirm' && intent?.eventId === eventId && intent.expires >= Date.now() && intent.spoken === spoken) {
        approvalIntent.current = null
        setRun(transition(run, 'approve')); respond('Approved. Simulated submission is in progress.'); return
      }
      approvalIntent.current = key === 'approval' ? { eventId, expires: Date.now() + 60000, spoken } : null
      respond(review(run) + (key === 'approval' ? ' To explicitly approve, ' + (spoken ? 'say' : 'enter') + ' “Confirm simulated submission”.' : ' Start by saying or entering “Approve”.'))
      return
    }
    respond('That command is unavailable at this step. Ask “Where am I?” or “Read my options”.')
  }

  useEffect(() => {
    function keys(event: KeyboardEvent) {
      if (!prefs.keyboard || dialog || event.defaultPrevented || !event.altKey || event.ctrlKey || event.metaKey) return
      if (event.code === 'KeyH') { event.preventDefault(); selectHome() }
      if (event.code === 'KeyA') { event.preventDefault(); navigate('activity') }
      if (event.code === 'KeyV') { event.preventDefault(); openAccess('Voice') }
    }
    window.addEventListener('keydown', keys)
    return () => window.removeEventListener('keydown', keys)
  })

  function play(value: string) {
    setReading(value)
    if (speaker.supported) voice.suspend()
    speaker.speak(value)
  }
  function editAnswer() {
    if (!run || run.status !== 'Approval required') return
    const index = run.events.map((event, i) => i < run.index && event.gate === 'input').lastIndexOf(true)
    if (index < 0) return
    approvalIntent.current = null
    const events = run.events.map((item, i) => i < index ? item : { ...item, status: i === index ? 'Input required' as const : 'Pending' as const, timestamp: undefined, duration: undefined, startedAt: i === index ? Date.now() : undefined })
    setRun({ ...run, index, status: 'Input required', events })
  }
  function inspect(currentRun: Run, event: AgentEvent) { openDialog({ key: 'inspect', run: currentRun, eventId: event.id }) }
  function updatePref<K extends keyof Preferences>(key: K, value: Preferences[K]) {
    setPrefs(previous => ({ ...previous, [key]: value }))
  }
  function changeRun(update: (taskRun: Run) => Run) {
    if (run && (view !== 'run' || !archived) && !terminal(run)) setRun(previous => previous === run ? update(run) : previous)
  }

  const preferenceClasses = [prefs.contrast && 'contrast', prefs.opaque && 'opaque', prefs.readable && 'readable', prefs.targets && 'large-targets', still && 'still'].filter(Boolean).join(' ')
  return <MotionConfig reducedMotion={still ? 'always' : 'never'} transition={spring}>
    <div className={'app view-' + view + ' ' + preferenceClasses} style={{ fontSize: prefs.scale + '%', '--line-spacing': prefs.line, '--letter-spacing': prefs.letter + 'em' } as React.CSSProperties}>
      <a className="skip-link" href="#main">Skip to main content</a>
      <Environment />
      <header className={'topbar' + (route ? ' route-open' : '')}>
        <button className="wordmark" type="button" onClick={selectHome}><Waymark /><span>Web Agent</span></button>
        <motion.div className={'nav-shell' + (route ? ' expanded' : '')} layout={!still} transition={spring}>
          <nav className="primary-nav" aria-label="Primary">
            {navItems.map(({ label, view: page, Icon }) => {
              const current = view === page || (page === 'home' && (Boolean(route) && !archived || view === 'live')) || (page === 'activity' && Boolean(route && archived))
              return <button key={page} type="button" className={current ? 'selected' : ''} aria-current={current ? 'page' : undefined}
                onClick={page === 'home' ? selectHome : () => navigate(page)}><Icon size={19} /><span>{label}</span></button>
            })}
          </nav>
          <AnimatePresence initial={false}>
            {route && <motion.section key={route.id} className="route-deck" aria-label="Adaptive navigation canvas"
              initial={still ? false : { opacity: 0, y: -6 }} animate={{ opacity: 1, y: 0 }} exit={{ opacity: 0 }} transition={{ duration: still ? 0 : .3 }}>
              <div className="deck-head"><span className="eyebrow"><Waymark /> Execution route</span><span className="preview-tag"><span /> Simulated preview</span></div>
              <Route run={route} still={still} inspect={event => inspect(route, event)} />
            </motion.section>}
          </AnimatePresence>
        </motion.div>
        <div className="utility">
          <fieldset className={'header-mode mode-' + executionMode} aria-describedby="execution-mode-status">
            <legend className="sr-only">Execution mode</legend>
            <div className="mode-track">
              {(['demo', 'live'] as const).map(mode => <label key={mode} className="mode-option">
                <input className="sr-only" type="radio" name="execution-mode" value={mode} checked={executionMode === mode}
                  disabled={modeLocked && executionMode !== mode} onChange={() => { if (!modeLocked) setExecutionMode(mode) }} />
                <span>{mode === 'demo' ? 'Demo' : <>Live{live.connection === 'connected' && <i className="mode-live-dot" aria-hidden="true" />}</>}</span>
              </label>)}
            </div>
            <span id="execution-mode-status" className="mode-status" title={modeLocked ? 'Mode stays fixed while an active task is running.' : undefined}>{modeLocked ? (executionMode === 'live' ? backendLabel : 'Demo task active') : executionMode === 'live' ? backendLabel : 'Simulated execution'}</span>
          </fieldset>
          <button className="access-control" type="button" aria-label="Assist accessibility workspace" aria-current={view === 'access' ? 'page' : undefined} title="Assist · Accessibility" onClick={() => openAccess()}><Waymark person /></button>
          <span aria-hidden="true" />
          <button className="icon-button settings-control" type="button" aria-label="Preferences" title="Preferences" onClick={() => openDialog({ key: 'settings' })}><Settings size={25} /></button>
        </div>
      </header>
      <p className="sr-only" role="status" aria-live="polite" aria-atomic="true">{latest}</p>
      <main id="main" ref={mainRef} tabIndex={-1} className={view === 'home' ? 'home-main' : 'workspace'}>
        {live.task && view !== 'live' && <div className="live-return"><button className="chip" type="button" onClick={() => navigate('live')}><Activity size={16} />{activeLive ? 'Return to live execution' : 'View last live execution'}</button></div>}
        {view === 'access' && liveTask && <section className="live-return live-assist-summary" aria-label="Live execution summary"><h2>Live execution summary</h2><p>{latest}</p><button className="text-button" type="button" onClick={() => play(reading || latest)}>Repeat announcement</button></section>}
        {view === 'live' && live.task && <LiveObserve key={live.task.id} session={live} still={still} read={play} />}
        {view === 'home' && <section className="hero" aria-labelledby="hero-heading">
          <h1 id="hero-heading">The web, by intention.</h1>
          <p className="eyebrow hero-kicker">Autonomous web task agent</p>
          <p className="hero-intro">Describe what you want to do. Web Agent navigates, interacts<br className="desktop-break" /> and completes web tasks with you in control.</p>
          <form className="task-form" onSubmit={start} noValidate>
            <div className="composer">
              <span className="composer-tick" aria-hidden="true" />
              <label htmlFor="task" className="sr-only">Task instruction</label>
              <textarea id="task" ref={taskRef} value={task} rows={1} maxLength={1000} placeholder="What would you like to accomplish?"
                aria-describedby={formError ? 'task-error' : undefined} aria-invalid={Boolean(formError && !task.trim())}
                onChange={event => { setTask(event.target.value); setFormError('') }}
                onKeyDown={event => { if (event.key === 'Enter' && !event.shiftKey && !event.nativeEvent.isComposing) { event.preventDefault(); start() } }} />
              <div className="composer-controls">
                {task && <button className="icon-button clear-task" type="button" aria-label="Clear instruction" title="Clear instruction" onClick={() => { setTask(''); setFormError(''); taskRef.current?.focus() }}><X size={18} /></button>}
                <button className={'mic-button' + (voice.listening ? ' listening' : '')} type="button" aria-label={voice.listening ? 'Stop listening' : 'Dictate instruction'} aria-pressed={voice.listening} title="Voice input" onClick={() => voice.toggle(false)}><Mic size={26} /></button>
                <button className="submit" type="submit" disabled={live.starting || executionMode === 'live' && (live.uncertain || Boolean(backendBlocker))} aria-label={executionMode === 'live' ? 'Start live task' : 'Start task preview'} title="Start task"><ArrowRight size={31} strokeWidth={1.65} /></button>
              </div>
            </div>
            <div className="composer-meta">
              {executionMode === 'demo' && <button className="text-button" type="button" aria-expanded={targetOpen} aria-controls="target-field" onClick={() => setTargetOpen(!targetOpen)}><Link2 size={14} /> {target ? 'Target website' : 'Add a website'}</button>}
              {activeRun && <button className="text-button" type="button" onClick={() => openRun()}>Return to active task <ArrowUpRight size={14} /></button>}
            </div>
            <div id="target-field" hidden={!targetOpen && executionMode !== 'live'}><label className="target-label" htmlFor="target">{executionMode === 'live' ? 'Starting website' : 'Target website'} <small>{executionMode === 'live' ? 'Optional · HTTPS or HTTP' : 'Optional · preview label'}</small></label><input id="target" type="url" autoComplete="url" maxLength={2048} value={target} placeholder="https://example.org" onChange={event => { setTarget(event.target.value); setFormError('') }} /></div>
            {executionMode === 'live' && <section className="live-onboarding" aria-label="Live readiness">
              <p>Live tasks use the connected browser agent. Review sensitive steps in Safety Monitor. Pause and Emergency Stop remain available during execution.</p>
              <div role="status" aria-live="polite">
                <p>{({ unchecked: 'Backend status unknown', checking: 'Checking backend', reachable: 'Backend reachable', starting: 'Backend starting or temporarily unavailable', unavailable: 'Backend unavailable' })[live.readiness.transport]}</p>
                <p>Browser {live.readiness.browser} · {({ unknown: 'AI planning unknown', configured: 'AI planning configured', unconfigured: 'AI provider unconfigured', scripted: 'Scripted browser test mode' })[live.readiness.planning]}</p>
                {live.readiness.message && <p>{live.readiness.message}</p>}
              </div>
              {live.readiness.demo && <button className="text-button" type="button" onClick={() => { setTarget(live.readiness.demo!.url); setFormError(''); document.getElementById('target')?.focus() }}>Use {live.readiness.demo.name}</button>}
              <button className="text-button" type="button" disabled={live.starting || live.readiness.transport === 'checking'} onClick={() => { void live.refreshHealth() }}>Check backend again</button>
            </section>}
            {executionMode === 'live' && live.starting && <p className="feedback" role="status">Connecting to the live backend…</p>}
            {executionMode === 'live' && live.error && <p className="feedback error" role="alert">{live.error}</p>}
            {formError && <p id="task-error" className="feedback error" role="alert">{formError}</p>}
            {voice.notice && <p className="feedback" role="status">{voice.notice}</p>}
          </form>
          <div className="shortcuts" aria-label="Example tasks">{examples.slice(0, 4).map(({ label, instruction }, i) => {
            const Icon = shortcutIcons[i]
            return <button className="chip" type="button" key={label} onClick={() => pickExample(instruction)}><Icon size={21} />{label}</button>
          })}</div>
        </section>}
        {route && commandNotice && <p className="command-feedback" role="status">{commandNotice}</p>}
        {route && <Execution key={route.id} run={route} archived={Boolean(archived)} notices={prefs.notices}
          pause={() => changeRun(item => ({ ...item, status: item.status === 'Paused' ? 'Running' : 'Paused' }))}
          stop={reject => changeRun(item => stopRun(item, reject))} proceed={input => changeRun(item => transition(item, input))}
          inspect={event => inspect(route, event)} back={() => { setArchived(null); navigate(archived ? 'activity' : 'home') }}
          listen={() => { setReading(announcement(route)); openAccess('Listen') }} read={play} edit={editAnswer} />}
        {view === 'activity' && <History history={history} active={activeRun} open={openRun} home={selectHome} />}
        {view === 'help' && <Help example={pickExample} />}
        {view === 'access' && <Access tool={tool} select={setTool} task={task} setTask={setTask} toComposer={pickExample} voice={voice}
          speaker={speaker} rate={prefs.rate} setRate={value => updatePref('rate', value)} reading={reading} latest={latest}
          play={play} run={liveContext ? null : run} openRun={() => activeLive ? navigate('live') : openRun()} settings={() => openDialog({ key: 'settings' })}
          runCommand={value => voiceAction.current(value)} commandNotice={commandNotice} level={prefs.detail} setLevel={value => updatePref('detail', value)}
          voiceURI={prefs.voiceURI} setVoice={value => updatePref('voiceURI', value)} launch={value => launch(value, true)}
          proceed={input => changeRun(item => transition(item, input))} stop={reject => changeRun(item => stopRun(item, reject))} edit={editAnswer} />}
      </main>
      <footer className="footer">
        <button className="footer-access" type="button" onClick={() => openAccess()}><Waymark person /> <span>Assist · Accessibility</span></button>
        <span className="footer-divider" aria-hidden="true" />
        <nav aria-label="Accessibility shortcuts">{tools.map(({ name }) => <button key={name} type="button" onClick={() => openAccess(name)}>{name}</button>)}</nav>
      </footer>
      {dialog?.key === 'settings' && <Modal title="Preferences" close={closeDialog}><PreferencesForm prefs={prefs} change={updatePref} reset={() => setPrefs(defaults)} voices={speaker.voices} help={() => { closeDialog(false); navigate('help') }} /></Modal>}
      {inspected && <Modal title={inspected.label} close={closeDialog}><Inspector event={inspected} /></Modal>}
    </div>
  </MotionConfig>
}

createRoot(document.getElementById('root')!).render(<App />)

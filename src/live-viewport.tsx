import { useEffect, useRef } from 'react'
import { projectPointer, sameSurface, type Pointer, type Surface } from './browser-stream'
import type { FrameChannel, ObservedFrame } from './live-session'

export function BrowserViewport({ frames, unavailable, viewportId, tabId, connected, still }: {
  frames: FrameChannel; unavailable: string; viewportId: string; tabId: string; connected: boolean; still: boolean
}) {
  const stage = useRef<HTMLDivElement>(null)
  const canvas = useRef<HTMLCanvasElement>(null)
  const overlay = useRef<SVGSVGElement>(null)
  const target = useRef<SVGRectElement>(null)
  const cursor = useRef<HTMLSpanElement>(null)
  const clickFeedback = useRef<HTMLSpanElement>(null)
  const stats = useRef<HTMLSpanElement>(null)
  const syncView = useRef<() => void>(() => {})
  const view = useRef<Surface & { connected: boolean; still: boolean }>({ viewportId, tabId, connected, still })
  view.current = { viewportId, tabId, connected, still }

  useEffect(() => {
    const element = stage.current
    const bitmap = canvas.current
    const evidence = overlay.current
    const rect = target.current
    const pointerElement = cursor.current
    const clickElement = clickFeedback.current
    const metrics = stats.current
    const ctx = bitmap?.getContext('2d')
    if (!element || !bitmap || !evidence || !rect || !ctx || !pointerElement || !clickElement || !metrics) return

    let queued: ObservedFrame | null = null
    let drawn: ObservedFrame | null = null
    let pointer: Pointer | null = null
    let click: Pointer | null = null
    let scheduled = 0
    let pointerTick = 0
    let image: HTMLImageElement | null = null
    let version = 0
    let disposed = false
    let painted = 0
    let lastSample = performance.now()
    let lastClick = NaN

    const currentSurface = (frame: ObservedFrame) =>
      (!view.current.tabId || frame.tabId === view.current.tabId)
      && (!view.current.viewportId || frame.viewportId === view.current.viewportId)

    function updatePointer() {
      pointerTick = 0
      if (!drawn || !view.current.connected || !currentSurface(drawn)) { pointerElement!.hidden = true; return }
      const position = pointer && projectPointer(pointer, drawn)
      pointerElement!.hidden = !position
      if (position) {
        pointerElement!.style.left = position.left + '%'
        pointerElement!.style.top = position.top + '%'
        pointerElement!.dataset.held = String(pointer?.phase === 'down')
      }
      const clickPosition = click && projectPointer(click, drawn)
      if (click && clickPosition && lastClick !== click.at) {
        lastClick = click.at
        if (!view.current.still) {
          clickElement!.style.left = clickPosition.left + '%'
          clickElement!.style.top = clickPosition.top + '%'
          clickElement!.animate(
            [{ opacity: .9, transform: 'scale(.45)' }, { opacity: 0, transform: 'scale(1.7)' }],
            { duration: 260 },
          )
        }
      }
    }

    function schedulePointer() {
      if (!pointerTick) pointerTick = requestAnimationFrame(updatePointer)
    }

    syncView.current = () => {
      if (drawn && currentSurface(drawn)) element.dataset.frame = 'ready'
      else if (drawn) element.dataset.frame = 'switching'
      schedulePointer()
    }
    function enqueue() {
      if (!disposed && !image && !scheduled && queued) scheduled = requestAnimationFrame(paint)
    }

    function paint() {
      scheduled = 0
      if (!queued || disposed) return
      const frame = queued
      queued = null
      const generation = version
      const decoder = new Image()
      decoder.decoding = 'async'
      image = decoder
      decoder.onload = () => {
        if (!disposed && generation === version && currentSurface(frame)) {
          const cssWidth = bitmap!.clientWidth || element!.clientWidth
          const resolution = Math.min(1, cssWidth * Math.min(2, devicePixelRatio) / frame.width, Math.sqrt(2000000 / (frame.width * frame.height)))
          const width = Math.max(1, Math.round(frame.width * resolution))
          const height = Math.max(1, Math.round(frame.height * resolution))
          if (bitmap!.width !== width || bitmap!.height !== height) {
            bitmap!.width = width
            bitmap!.height = height
          }
          ctx!.drawImage(decoder, 0, 0, width, height)
          element!.style.setProperty('--frame-ratio', String(frame.width / frame.height))
          evidence!.setAttribute('viewBox', '0 0 ' + frame.width + ' ' + frame.height)
          if (frame.target) {
            for (const [key, value] of Object.entries(frame.target)) rect!.setAttribute(key, String(value))
          }
          evidence!.style.visibility = frame.target ? 'visible' : 'hidden'
          if (drawn && !sameSurface(drawn, frame)) pointerElement!.hidden = true
          drawn = frame
          element!.dataset.frame = 'ready'
          painted++
          schedulePointer()
        }
        image = null
        enqueue()
      }
      decoder.onerror = () => { image = null; enqueue() }
      decoder.src = 'data:' + frame.mimeType + ';base64,' + frame.image
    }

    const stopFrames = frames.subscribe(frame => {
      queued = frame
      if (!frame) {
        version++
        drawn = null
        delete element.dataset.frame
        evidence.style.visibility = 'hidden'
        pointerElement.hidden = true
      } else enqueue()
    })
    const stopPointer = frames.pointer.subscribe(value => {
      pointer = value
      if (value?.phase === 'click' || !value) click = value
      schedulePointer()
    })
    const timer = setInterval(() => {
      const now = performance.now()
      const fps = (painted * 1000 / (now - lastSample)).toFixed(1)
      const age = drawn ? Date.now() - drawn.capturedAt : NaN
      const timing = age >= 0 && age < 60000 ? ' · frame age ' + (age < 1000 ? Math.round(age) + ' ms' : (age / 1000).toFixed(1) + ' s') : ''
      metrics.textContent = drawn && view.current.connected && currentSurface(drawn) ? fps + ' rendered FPS' + timing : 'Stream metrics unavailable'
      painted = 0
      lastSample = now
      schedulePointer()
    }, 1000)
    return () => {
      disposed = true
      stopFrames()
      stopPointer()
      clearInterval(timer)
      cancelAnimationFrame(scheduled)
      cancelAnimationFrame(pointerTick)
      if (image) { image.onload = null; image.onerror = null }
      syncView.current = () => {}
    }
  }, [frames])
  useEffect(() => { syncView.current() }, [viewportId, tabId, connected])

  return <div className="viewport-shell">
    <div className="live-frame" ref={stage}>
      <p className="frame-placeholder">{unavailable || 'Waiting for the browser stream.'}</p>
      <p className="frame-switching">Waiting for a frame from the active tab.</p>
      <div className="frame-image" aria-hidden="true">
        <canvas ref={canvas} />
        <svg className="target-overlay" ref={overlay} preserveAspectRatio="none"><rect ref={target} rx="4" vectorEffect="non-scaling-stroke" /></svg>
        <span ref={clickFeedback} className="agent-click-feedback" />
        <span ref={cursor} className="agent-pointer" hidden>
          <svg viewBox="0 0 24 27" width="24" height="27"><path d="M3 2v20l5-5 5 8 3-2-5-8h8z" /></svg>
        </span>
      </div>
    </div>
    <div className="viewport-foot"><span>Read-only browser view</span><span ref={stats}>Stream metrics unavailable</span></div>
  </div>
}


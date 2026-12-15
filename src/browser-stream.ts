import { record, string } from './live-protocol'

export type Surface = { viewportId: string; tabId: string }
export type Pointer = Surface & { x: number; y: number; visible: boolean; phase: 'move' | 'down' | 'up' | 'click'; at: number }
export type BrowserTab = { id: string; title: string; url: string }
export type BrowserView = Surface & { title: string; url: string; activeTabId: string; tabs: BrowserTab[]; loading: boolean | null }
export type StreamInfo = Surface & { transport: 'screencast' | 'screenshots'; capturedAt: number }

export function timestamp(value: unknown): number {
  if (typeof value === 'string') return Date.parse(value)
  if (typeof value === 'number' && Number.isFinite(value) && value >= 1e12) return value
  return NaN
}
export function surfaceOf(data: Record<string, unknown>): Surface {
  return { viewportId: string(data.viewportId), tabId: string(data.tabId) || string(data.activeTabId) }
}
export function readPointer(data: unknown, fallback: Surface, time: number): Pointer | undefined {
  const value = record(data)
  if (!value || typeof value.visible !== 'boolean') return
  const at = timestamp(value.timestamp)
  if (!Number.isFinite(at) && !Number.isFinite(time)) return
  const own = surfaceOf(value)
  const { x, y } = value
  if (value.visible && (typeof x !== 'number' || typeof y !== 'number' || !Number.isFinite(x) || !Number.isFinite(y) || x < 0 || y < 0)) return
  const phase = value.phase
  return {
    viewportId: own.viewportId || fallback.viewportId, tabId: own.tabId || fallback.tabId, visible: value.visible,
    x: typeof x === 'number' ? x : 0, y: typeof y === 'number' ? y : 0,
    phase: phase === 'down' || phase === 'up' || phase === 'click' ? phase : 'move',
    at: Number.isFinite(at) ? at : time,
  }
}
export function sameSurface(a: Surface, b: Surface) {
  return a.viewportId === b.viewportId && a.tabId === b.tabId
}
export function projectPointer(pointer: Pointer, frame: Surface & { width: number; height: number; capturedAt: number }) {
  if (!pointer.visible || !sameSurface(pointer, frame) || pointer.x >= frame.width || pointer.y >= frame.height
      || Math.abs(pointer.at - frame.capturedAt) > 1500) return
  return { left: pointer.x / frame.width * 100, top: pointer.y / frame.height * 100 }
}
export function readBrowserView(data: Record<string, unknown>): BrowserView {
  const surface = surfaceOf(data)
  const tabs: BrowserTab[] = []
  if (Array.isArray(data.tabs)) for (const candidate of data.tabs.slice(0, 20)) {
    const tab = record(candidate)
    const id = string(tab?.id)
    if (id && !tabs.some(item => item.id === id)) tabs.push({ id, title: string(tab?.title), url: string(tab?.url) })
  }
  return {
    ...surface, title: string(data.title), url: string(data.url), activeTabId: string(data.activeTabId) || surface.tabId, tabs,
    loading: typeof data.loading === 'boolean' ? data.loading : null,
  }
}

type Subscriber<T> = (value: T | null) => void
export function latestValue<T>() {
  let latest: T | null = null
  const subscribers = new Set<Subscriber<T>>()
  return {
    publish(next: T | null) {
      latest = next
      subscribers.forEach(subscriber => subscriber(next))
    },
    subscribe(subscriber: Subscriber<T>) {
      subscribers.add(subscriber)
      subscriber(latest)
      return () => { subscribers.delete(subscriber) }
    },
  }
}


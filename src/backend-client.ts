import { record, string } from './live-protocol'

type Environment = { VITE_BACKEND_URL?: string; VITE_AGENT_BASE_URL?: string }
export type Readiness = {
  transport: 'unchecked' | 'checking' | 'reachable' | 'starting' | 'unavailable'
  browser: 'unknown' | 'available' | 'unavailable'
  planning: 'unknown' | 'configured' | 'unconfigured' | 'scripted'
  message: string
  demo: { name: string; url: string } | null
}
export const initialReadiness: Readiness = { transport: 'unchecked', browser: 'unknown', planning: 'unknown', message: '', demo: null }

export function backendAddress(base: string, path: string, socket = false) {
  const origin = new URL(base)
  if (!['http:', 'https:'].includes(origin.protocol) || origin.username || origin.password || origin.search || origin.hash) {
    throw Error('Use an HTTP or HTTPS backend URL without credentials, query, or fragment.')
  }
  origin.pathname = origin.pathname.replace(/\/+$/, '') + path
  if (socket) origin.protocol = origin.protocol === 'https:' ? 'wss:' : 'ws:'
  return origin
}

function configuredBase() {
  const env = (import.meta as ImportMeta & { env?: Environment }).env
  return env?.VITE_BACKEND_URL?.trim() || env?.VITE_AGENT_BASE_URL?.trim() || 'http://127.0.0.1:8000'
}

export function taskSocketUrl(id: string) {
  return backendAddress(configuredBase(), '/ws/tasks/' + encodeURIComponent(id), true)
}

export class BackendHttpError extends Error {
  constructor(readonly status: number, readonly detail: string) {
    super(detail || 'Backend returned HTTP ' + status + '.')
  }
}

function errorDetail(payload: unknown) {
  const data = record(payload)
  const detail = record(data?.detail)
  return string(data?.detail) || string(detail?.message) || string(data?.message)
}

export async function backendApi(path: string, init: RequestInit = {}, timeout = 8000) {
  const timeoutSignal = AbortSignal.timeout(timeout)
  const response = await fetch(backendAddress(configuredBase(), path), {
    ...init,
    cache: 'no-store',
    signal: init.signal ? AbortSignal.any([init.signal, timeoutSignal]) : timeoutSignal,
  })
  if (!response.ok) {
    let detail = ''
    try { detail = errorDetail(await response.json()) } catch { /* The status is still usable. */ }
    throw new BackendHttpError(response.status, detail)
  }
  return response
}

export function readHealth(payload: unknown): Readiness {
  const data = record(payload)
  const planner = record(data?.ai) ?? record(data?.planner)
  const browser = record(data?.browser)
  const demo = record(data?.demo)
  let controlledDemo: Readiness['demo'] = null
  try {
    const url = new URL(string(demo?.url))
    if (['http:', 'https:'].includes(url.protocol) && !url.username && !url.password) {
      controlledDemo = { name: string(demo?.name) || 'Controlled demo', url: url.href }
    }
  } catch { /* No demo was advertised. */ }
  const scripted = planner?.testPlannerActive === true || planner?.provider === 'test' || planner?.mode === 'scripted'
  const planning = scripted ? 'scripted' : planner?.configured === false
    ? 'unconfigured' : planner?.configured === true && planner?.autonomousPlanning === true ? 'configured' : 'unknown'
  return {
    transport: 'reachable',
    browser: browser?.available === false ? 'unavailable' : browser?.available === true ? 'available' : 'unknown',
    planning,
    message: string(planner?.reason) || string(browser?.error) || string(browser?.reason),
    demo: controlledDemo,
  }
}

export async function health(signal: AbortSignal): Promise<Readiness> {
  try {
    const response = await backendApi('/api/health', { signal }, 4000)
    let payload: unknown
    try { payload = await response.json() } catch { /* A successful HTTP check establishes reachability only. */ }
    return readHealth(payload)
  } catch (error) {
    if (signal.aborted) throw error
    const starting = error instanceof BackendHttpError && error.status === 503
    return {
      ...initialReadiness,
      transport: starting ? 'starting' : 'unavailable',
      message: starting ? error.detail || 'The backend is starting or temporarily unavailable.' : 'Could not reach the backend health endpoint. Demo mode is available.',
    }
  }
}

export function readinessBlocker(value: Readiness): string {
  if (value.transport === 'unavailable' || value.transport === 'starting') return value.message
  if (value.browser === 'unavailable') return 'The backend reports that its browser engine is unavailable.'
  if (value.planning === 'unconfigured') return 'The backend reports that its AI planner is not configured.'
  return ''
}

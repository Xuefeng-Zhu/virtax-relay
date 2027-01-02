import { createContext, useContext, useEffect, useRef, useState } from 'react'

export const sections = ['overview', 'services', 'tasks', 'incidents', 'environments', 'deployments', 'settings'] as const
export type Section = typeof sections[number]
export type Collection = Exclude<Section, 'overview' | 'settings'>
export type Role = 'owner' | 'developer' | 'viewer'
export interface Workspace { id: string; name: string; role: Role }
export interface Project extends Workspace {
  workspace_id: string
  base_status?: string
  base_version?: string
  monitoring?: boolean
}
export interface Review {
  id: string
  project_id: string
  target_id: string
  kind: 'task' | 'deployment' | 'compensation'
  version: number
  title: string
  status: string
  href: string
}
export interface Directory {
  user: { id: string; name: string }
  workspaces: Workspace[]
  projects: Project[]
  reviews: Review[]
}
export interface Source {
  type: 'github' | 'image' | 'managed'
  repo?: string
  branch?: string
  path?: string
  image?: string
  mode?: string
}
export interface SnapshotCoverage {
  mode: 'incident' | 'normal' | 'slow' | 'pause' | 'unknown'
  reason: string | null
  interval_seconds: number | null
  observed_at: number
  planned: number
  covered: number
  gaps: { start: number; end: number }[]
  gap_count: number
  stale: boolean
}
type Freshness = 'missing' | 'current' | 'stale'
export interface ServiceTelemetry {
  latest_at?: number | null
  recovery_at?: number | null
  status: Freshness
  recovery_status: Freshness
  logs: number
  spans: number
  traces: number
  recovery_indexes: number
}
export interface Item {
  id: string
  name: string
  status: string
  version: string | number
  kind?: string
  severity?: string
  project_id?: string
  environment_id?: string
  service_id?: string
  candidate_id?: string
  description?: string
  reason?: string
  snapshot?: SnapshotCoverage
  telemetry?: ServiceTelemetry
  source?: Source
  source_blocked?: boolean
  repository_access?: {
    state: 'unverified' | 'pending' | 'active' | 'expired' | 'changed' | 'revoked' | 'unavailable'
    version: number
    tip?: string | null
    checked_at?: string
    expires_at?: string
  }
  source_ref?: string
  from_version?: string
  updated_at?: string
  expires_at?: string
  endpoint?: string
  health?: string
  build_status?: string
  base_build?: { sha: string; status: string }
  dependencies?: { service_id: string; kind: 'declared' | 'observed' }[]
  config?: { build?: string; start?: string; port?: number; domain?: string; health_path?: string; variables?: string[] }
}
export interface Items {
  items: Item[]
  environment_id?: string
  monitoring?: boolean
}
export interface Logs {
  items: { timestamp: string; version: string | number; message: string }[]
  service_id: string
  environment_id: string
}

export interface CandidateQA {
  state: 'pending' | 'passed' | 'failed' | 'unverified'
  source_point: string
  service_version: number | null
  checks: Partial<Record<'original_reproduced' | 'postgres' | 'redis' | 'worker' | 'page' | 'migration' | 'tests', boolean>>
}
export interface Candidate {
  id: string
  version: number
  status: string
  digest: string
  reason?: string
  preview?: string
  shared?: boolean
  comments?: { name: string; timestamp: string; message: string }[]
  tests?: string[]
  qa?: CandidateQA
  diff?: string
}
export interface Detail extends Item {
  version: number
  service_name?: string
  environment_name?: string
  archives?: { environment_id: string; name: string; kind: 'task' | 'preview'; expires_at: string }[]
  restores?: { id: string; status: string; environment_id: string; name: string; archive_source: string }[]
  actions?: string[]
  events?: { message: string; timestamp: string }[]
  candidates?: Candidate[]
  run_id?: string
  branch_id?: string
  plan?: string
  base_version?: string
  live_preview?: string
  pr_url?: string
  pr_status?: string
  integration?: {
    status: 'pending' | 'passed' | 'failed' | 'conflict'
    base_sha: string
    head_sha: string
    checked_at: string
  } | null
  recovery?: string
  evidence?: string[]
  linked_task?: string
  next_incident?: string
  next_deployment?: string
  compensation_count?: number
  compensation_status?: string
  resolved?: boolean
  production_version?: string
  incident_version?: string
  revision_id?: string
}

export function label(value: string) {
  return (value.charAt(0).toUpperCase() + value.slice(1).replaceAll('_', ' ')).replace(/^Pr /, 'PR ')
}
export function version(value?: string | number) {
  return value == null || value === '' ? 'Unversioned' : /^\d+$/.test(String(value)) ? 'v' + value : String(value)
}
const validId = /^[a-z0-9_-]{1,128}$/i
const workspacePages = ['fleet', 'projects', 'tasks', 'approvals', 'compute', 'settings']
export function route(hash: string) {
  const history = /^#\/(?:tasks|projects\/workstreams)\/(ws_[a-f0-9]{32})(?:\?v=([1-9]\d*))?$/.exec(hash)
  if (history) return {
    page: 'tasks', section: 'tasks' as const, pid: undefined, id: undefined, legacy: history[1],
    params: new URLSearchParams(history[2] ? { v: history[2] } : {}),
  }
  const [path, query = '', extra] = (hash || '#/projects').split('?')
  const parts = path.split('/')
  const [prefix, page, pid, tab = 'overview', id] = parts
  const params = new URLSearchParams(query)
  const allowed = page === 'p'
    ? tab === 'services' ? ['env', 'view', ...(id ? ['detail'] : [])]
      : tab === 'deployments' ? ['env', ...(id ? ['version', 'review'] : [])]
      : tab === 'tasks' && id ? ['candidate', 'version', 'review']
      : tab === 'incidents' && id ? ['version', 'review'] : []
    : page === 'approvals' ? ['project', 'kind'] : page === 'tasks' ? ['project'] : []
  if (prefix !== '#' || extra !== undefined ||
      Array.from(params).some(([key, value]) =>
        !allowed.includes(key) || params.getAll(key).length > 1 || !validId.test(value))) return
  if ((params.has('version') && !/^[1-9]\d*$/.test(params.get('version')!)) ||
      (params.has('view') && !['map', 'list'].includes(params.get('view')!)) ||
      (params.has('detail') && params.get('detail') !== 'full')) return
  if (page === 'p') {
    if (!pid || !validId.test(pid) || !sections.includes(tab as Section) || parts.length > 5 ||
        (id !== undefined && (!validId.test(id) || ['overview', 'settings'].includes(tab)))) return
  } else if (!workspacePages.includes(page) || parts.length !== 2) return
  return { page, pid, section: tab as Section, id, params, legacy: undefined }
}
export type Route = NonNullable<ReturnType<typeof route>>
export function query(path: string, params: Record<string, string | undefined>) {
  const out = new URLSearchParams()
  for (const [key, value] of Object.entries(params)) if (value) out.set(key, value)
  return path + (out.size ? '?' + out.toString() : '')
}
export function link(pid: string, section: Section = 'overview', id?: string) {
  return '#/p/' + pid + (section === 'overview' ? '' : '/' + section) + (id ? '/' + id : '')
}
export function reviewLink(review: Review) {
  const target = route(review.href)
  const section = { task: 'tasks', deployment: 'deployments', compensation: 'incidents' }[review.kind]
  if (!target || review.status !== 'pending' || !Number.isSafeInteger(review.version) || review.version < 1 ||
      (target.params.has('version') && target.params.get('version') !== String(review.version)) ||
      (target.params.has('review') && target.params.get('review') !== review.id) ||
      target.pid !== review.project_id || target.section !== section ||
      target.id !== review.target_id || !validId.test(review.id)) return
  target.params.set('review', review.id)
  target.params.set('version', String(review.version))
  return link(target.pid, target.section, target.id) + '?' + target.params.toString()
}
export function api(project: Project, collection: Collection, environment?: string) {
  return query('/projects/' + project.id + '/' + collection, { environment_id: environment })
}

export function guestMode() {
  return typeof document !== 'undefined' && document.documentElement.dataset.showcase === 'true'
}

class Failure extends Error {
  constructor(message: string, readonly status: number) { super(message) }
}
type Write = { key: string; data: unknown }
async function reply(token: string, path: string, signal: AbortSignal, write?: Write) {
  const response = await fetch('/api/hub' + path, {
    headers: {
      ...(guestMode() ? { 'X-Relay-Demo': '1' } : { Authorization: 'Bearer ' + token }),
      ...(write && { 'Content-Type': 'application/json', 'Idempotency-Key': write.key }),
    },
    method: write ? 'POST' : 'GET',
    body: write ? JSON.stringify(write.data) : undefined,
    signal: AbortSignal.any([signal, AbortSignal.timeout(15000)]),
    cache: 'no-store', credentials: guestMode() ? 'same-origin' : 'omit', redirect: 'error', referrerPolicy: 'no-referrer',
  })
  const body = await response.json()
  if (!response.ok) throw new Failure(body.error?.message || 'Request failed.', response.status)
  return { status: response.status, body }
}
export async function request<T>(token: string, path: string, signal: AbortSignal, write?: Write) {
  return (await reply(token, path, signal, write)).body as T
}

function waitForPreview(ms: number, signal: AbortSignal) {
  return new Promise<void>((resolve, reject) => {
    signal.throwIfAborted()
    const cancel = () => { clearTimeout(timer); reject(signal.reason) }
    const timer = setTimeout(() => {
      signal.removeEventListener('abort', cancel)
      resolve()
    }, ms)
    signal.addEventListener('abort', cancel, { once: true })
  })
}

export async function previewTicket(token: string, projectId: string, id: string, digest: string | undefined,
  signal: AbortSignal, waking: () => void): Promise<{ origin: string; ticket: string }> {
  const fixed = digest !== undefined
  const path = '/projects/' + projectId + '/preview/' + (fixed ? 'fixed/' : 'live/') + id + '/ticket'
  const write = { key: crypto.randomUUID(), data: { digest } }
  const limit = 90_000
  const deadline = AbortSignal.timeout(limit)
  const bounded = AbortSignal.any([signal, deadline])
  try {
    // A 202 reserves the request key for this build. Reuse it until the ticket is issued.
    for (;;) {
      bounded.throwIfAborted()
      const { status, body } = await reply(token, path, bounded, write)
      bounded.throwIfAborted()
      if (status === 200 && typeof body?.origin === 'string' && typeof body.ticket === 'string' &&
        /^[-_a-zA-Z0-9]{43}$/.test(body.ticket)) return body
      if (!fixed || status !== 202 || body?.status !== 'waking' || !Number.isSafeInteger(body.retry_after_ms) ||
        body.retry_after_ms <= 0 || body.retry_after_ms > limit) throw new Failure('Preview unavailable.', 409)
      waking()
      await waitForPreview(Math.max(body.retry_after_ms, 250), bounded)
    }
  } catch (e) {
    if (deadline.aborted) throw new Failure('Preview is still starting. Try opening it again.', 408)
    throw e
  }
}
export function accessLost(e: unknown) {
  return e instanceof Failure && (e.status === 401 || e.status === 403)
}
export function errorMessage(e: unknown) {
  return e instanceof Failure ? e.message : 'Relay could not reach the controller. Check your connection and retry.'
}
export interface Session {
  token: string
  directory: Directory
  workspace: Workspace
  projects: Project[]
  reviews: Review[]
  route: Route
  environment?: string
  signOut: (reason?: string) => void
  refresh: () => void
  online: boolean
  drafts: Map<string, string>
  writeKeys: Map<string, string>
}
export const SessionContext = createContext<Session>(null!)
export const useHub = () => useContext(SessionContext)

// One-shot focus destination for closing the non-modal inspector.
export const returnFocus = { href: '' }

export function useRead<T = Items>(path?: string, poll = false) {
  const { token, signOut } = useHub()
  const [attempt, setAttempt] = useState(0)
  const [result, setResult] = useState<{ path: string; attempt: number; data?: T; error?: string }>()
  useEffect(() => {
    if (!path) return
    const controller = new AbortController()
    const { signal } = controller
    let timer: number | undefined
    async function read(target: string) {
      try {
        const data = await request<T>(token, target, signal)
        if (signal.aborted) return
        setResult({ path: target, attempt, data })
        if (poll) timer = window.setTimeout(() => void read(target), 10000)
      } catch (error) {
        if (signal.aborted) return
        if (accessLost(error)) return signOut('Your access changed. Sign in again.')
        setResult({ path: target, attempt, error: errorMessage(error) })
      }
    }
    void read(path)
    return () => { controller.abort(); clearTimeout(timer) }
  }, [path, token, signOut, attempt, poll])
  const current = result?.path === path && result?.attempt === attempt ? result : undefined
  return { ...current, refresh: () => setAttempt((n) => n + 1) }
}

export function useCreate(path: string) {
  const { token, online, signOut, writeKeys } = useHub()
  const inflight = useRef<AbortController | null>(null)
  const [pending, setPending] = useState(false)
  const [error, setError] = useState('')
  const [unknown, setUnknown] = useState(false)
  useEffect(() => () => inflight.current?.abort(), [])
  async function submit(data: unknown, done: (id: string) => void) {
    if (inflight.current || !online || unknown) return
    const controller = new AbortController()
    // If a reply is lost, an explicit retry in this session must use the
    // original operation key, even after visiting another page.
    const intent = JSON.stringify([path, data])
    const key = writeKeys.get(intent) || crypto.randomUUID()
    writeKeys.set(intent, key)
    inflight.current = controller
    setPending(true)
    setError('')
    try {
      const result = await request<Item>(token, path, controller.signal, { key, data })
      if (!result.id || !validId.test(result.id)) throw new Error()
      writeKeys.delete(intent)
      if (!controller.signal.aborted) done(result.id)
    } catch (e) {
      if (controller.signal.aborted) return
      if (accessLost(e)) return signOut('Your access changed. Sign in again.')
      if (!(e instanceof Failure) || e.status >= 500 || e.status === 408) {
        setUnknown(true)
        setError('Result unconfirmed. Check the list before submitting another request.')
      } else {
        writeKeys.delete(intent)
        setError(errorMessage(e))
      }
    } finally {
      inflight.current = null
      if (!controller.signal.aborted) setPending(false)
    }
  }
  return { submit, disabled: !online || pending || unknown, pending, error, unknown }
}

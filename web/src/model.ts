import { singleBase } from './links'
import type { Profile } from './workspace'

export type State = {
  strategy: string
  marker: string
  progress: number
  sha256: string
  source: string
  diff: string
  passed: number
  total: number
  tests: {
    name: string
    input: string
    expected: string | number
    actual: string | number
    passed: boolean
  }[]
}
export type Branch = {
  id: string
  name: string
  generation: number
  machine_id: string
  worker_id: string | null
  phase: 'running' | 'hibernated' | 'uncertain'
  state: State
  checkpoint_id: string | null
}
export type Point = {
  id: string
  branch_id: string
  generation: number
  state: State
  point_id: string
  created_at: string
}
export type Command = Record<string, string | number | boolean>
export type Operation = {
  id: string
  run_id: string
  kind: string
  status: string
  allocation?: Record<string, string | boolean> | null
  params: Command
  result: {
    machine_id?: string
    branch_id?: string
    checkpoint_id?: string
    approval_id?: string
    lookup?: boolean
    effect_id?: string
    revision?: string
    replay_gap?: number
    previous_worker_id?: string
    worker_id?: string
    generation?: number
    lost_work?: { strategy: string; progress: number }[]
    safe_to_drain?: boolean
    reused?: boolean
    receipt_id?: string
    policy_version?: number
    state?: State
    allowed?: boolean
    budget?: Run['budget']
    receipt_count?: number
  } | null
  error: string | null
  created_at: string
  attempts: number
  elapsed_ms: number | null
}
export type Provider = 'emulator' | 'virtax'
export type Role = 'operator' | 'read' | 'agent'
export type Task = 'duration' | 'fee'
export type Listing = {
  provider: Provider
  tenant?: string
  role?: Role
  runs: { id: string; task?: Task; created_at: string; selected: string | null; branches: number }[]
}
export type Run = {
  ci?: { synthetic: true; base_revision: string | null }
  task?: Task
  single_server?: boolean
  id: string
  created_at: string
  provider: Provider
  operations: Operation[]
  branches: Branch[]
  checkpoints: Point[]
  policy: { version: number; allowed: boolean }
  budget: { limit: number; spent: number; held: number }
  selected: { branch_id: string; generation: number; sha256: string } | null
  receipts: {
    id: string
    operation_id: string
    version: number
    effect_key: string
    created_at: string
  }[]
  reservations: {
    operation_id: string
    effect_key: string
    status: 'held' | 'sent' | 'spent' | 'released'
  }[]
  resources: { id: string; destroyed: boolean; removing: boolean; kind: string }[]
}
export const short = (id: string) => id.slice(id.lastIndexOf('_') + 1, id.lastIndexOf('_') + 9)
export const time = (s: string) => new Date(s).toLocaleTimeString('en-GB', { hour12: false })
export const pending = (op: Operation) => ['running', 'queued', 'pending'].includes(op.status)
export const removed = (run: Run, id: string) =>
  run.resources.some((r) => r.id === id && r.destroyed)
export const removing = (run: Run, id: string) =>
  run.resources.some((r) => r.id === id && r.removing)
export const usablePoint = (run: Run, c: Point) =>
  !removed(run, c.point_id) && !removing(run, c.point_id)
export const pointName = (run: Run, id: string) =>
  'CP ' + String(1 + run.checkpoints.findIndex((c) => c.id === id)).padStart(2, '0')
export const owner = (run: Run, id: unknown) => run.branches.find((b) => b.id === id)?.name
export const palette = ['#b4abff', '#ffaf6b', '#55dbbe', '#79c8ff', '#fea0ce', '#daeb82']
export const color = (run: Run, b: Branch) => palette[run.branches.indexOf(b) % palette.length]
export const filename = (task?: Task) => (task === 'fee' ? 'fee.py' : 'duration.py')
export const feeExpression = (text: string) =>
  text.length <= 160 && text === text.trim() && /^[a-z0-9 ,()+*/%<>=!-]+$/.test(text)

// A successful lookup imports the original receipt. The publication itself may
// still read "review" in the immutable history, even after a branch rewind.
export function ciPublication(run: Run) {
  const receipt = run.receipts.find((r) => r.effect_key === 'ci/publish')
  const publications = run.operations.filter((o) => o.kind === 'publish')
  if (receipt) {
    const original = publications.find((o) => o.id === receipt.operation_id)
    const lookup = run.operations.findLast(
      (o) =>
        o.kind === 'reconcile_ci' &&
        o.status === 'succeeded' &&
        o.params.publication_id === receipt.operation_id &&
        o.result?.lookup &&
        o.result.receipt_id === receipt.id,
    )
    const proof = lookup || (original?.result?.receipt_id === receipt.id ? original : undefined)
    return { receipt, original, proof }
  }
  const reviews = publications.filter((o) => o.status === 'review')
  const sent = reviews.find((op) =>
    run.reservations.some(
      (r) => r.operation_id === op.id && r.effect_key === 'ci/publish' && r.status === 'sent',
    ),
  )
  const reconcile = sent && {
    kind: 'reconcile_ci',
    publication_id: sent.id,
    branch_id: sent.params.branch_id,
    generation: sent.params.generation,
  }
  return {
    review: sent || reviews[0] || publications.find((o) => o.status === 'succeeded'),
    reconcile,
  }
}

export type Intent = { key: string; path: string; data: Command; provider: Provider }
const storageKey = 'relay:unresolved'

export function unresolved(scoped: boolean): Intent[] {
  if (scoped) return []
  try {
    const entries: Intent[] = JSON.parse(sessionStorage.getItem(storageKey) || '[]')
    return entries.filter(
      ({ key, path, data }) =>
        typeof key === 'string' &&
        (path === ''
          ? !!data.provider
          : /^\/run_[a-f0-9]{32}\/operations$/.test(path) && !!data.kind),
    )
  } catch {
    return []
  }
}

// Persist before dispatch. A new intent is never deduplicated by its payload.
export function saveIntents(entries: Intent[], scoped: boolean) {
  if (scoped) return
  if (entries.length) sessionStorage.setItem(storageKey, JSON.stringify(entries))
  else sessionStorage.removeItem(storageKey)
}

export class Rejected extends Error {}
export class Unauthorized extends Error {}

export function accessHeaders(token: string, profile?: Profile) {
  const headers: Record<string, string> = {}
  if (profile) headers['X-Relay-Profile'] = profile
  else if (token) headers.Authorization = 'Bearer ' + token
  return headers
}

async function request(path: string, token: string, intent?: Intent, profile?: Profile) {
  const headers = accessHeaders(token, profile)
  if (intent) {
    headers['Content-Type'] = 'application/json'
    headers['Idempotency-Key'] = intent.key
  }
  const res = await fetch(singleBase() + '/api/runs' + path, {
    method: intent ? 'POST' : 'GET',
    headers,
    body: intent && JSON.stringify(intent.data),
    credentials: 'omit',
    mode: 'same-origin',
    redirect: 'error',
    cache: 'no-store',
    referrerPolicy: 'no-referrer',
  })
  if (res.status === 401) throw new Unauthorized()
  if (!res.ok) {
    const body = await res.json().catch(() => null)
    const ErrorType = [403, 404, 409, 422].includes(res.status) ? Rejected : Error
    const message = typeof body?.detail === 'string' ? body.detail : body?.detail?.[0]?.msg
    throw new ErrorType(
      typeof message === 'string' && !(token && message.includes(token))
        ? message
        : 'Request failed (' + res.status + ')',
    )
  }
  return res
}

export async function api<T>(path: string, token: string, intent?: Intent): Promise<T> {
  return (await request(path, token, intent)).json()
}

export async function downloadFile(run: Run, artifact: boolean, token: string, profile?: Profile) {
  const res = await request('/' + run.id + (artifact ? '/artifact' : ''), token, undefined, profile)
  const url = URL.createObjectURL(await res.blob())
  const link = document.createElement('a')
  link.href = url
  link.download = artifact ? filename(run.task) : 'relay-' + short(run.id) + '.json'
  link.click()
  setTimeout(() => URL.revokeObjectURL(url), 1000)
}

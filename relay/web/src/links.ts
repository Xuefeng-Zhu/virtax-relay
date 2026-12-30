// This file declares the three private, owner-enabled transports. No URLs,
// sign-in material or addresses are derived from a query parameter.
import type { PairState } from './PairRun'

export const targets = ['single', 'pair', 'priority'] as const
export type Target = (typeof targets)[number]
export type Dedicated = Exclude<Target, 'single'>
export const targetName = {
  single: 'Single worker',
  pair: 'Two-worker recovery',
  priority: 'Intermission',
}
export const descriptions = {
  single: 'Link one worker, compare two fixes and select a tested file.',
  pair: 'Restore the latest shared Point on a second worker after source loss.',
  priority: 'Interrupt a batch for urgent work, then check the resumed process.',
}
export const proofFile = {
  single: 'byoc-web/web.json',
  pair: 'byoc-pair/report.json',
  priority: 'intermission-window/batch1/summary.json',
}
export function connectors() {
  const attrs = typeof document !== 'undefined' ? (document.documentElement?.dataset ?? {}) : {}
  return targets.filter((t) => (attrs as DOMStringMap).links?.split(',').includes(t))
}
export function singleBase() {
  return connectors().includes('single') && location.pathname === '/connect/single/'
    ? '/connect/single'
    : ''
}
export type PriorityState = {
  stage: 'ready' | 'queued' | 'running' | 'complete' | 'blocked'
  run_id: string | null
  version: string
  worker: { id: string; cpu: number; memory_mib: number; pool_bytes: number } | null
  events: { kind: string; detail: string; ms: number }[]
  progress_mib: number
  total_mib: number
  cut_mib: number
  continuity_verified: boolean
  cleanup_verified: boolean
  metrics: {
    urgent_result_ms: number
    urgent_placement_ms: number
    release_confirmed_ms: number
    resume_ms: number
    total_ms: number
    replayed_mib: number
    low_sha256: string
    urgent_sha256: string
  } | null
  error: string | null
}
export type Snapshot = PairState | PriorityState
export type Verb = 'run' | 'link' | 'release'
export type Intent = { command: Verb; key: string; run: string | null }
const text = (value: unknown): value is string => typeof value === 'string' && !!value.trim()
const positive = (n: number) => Number.isSafeInteger(n) && n > 0
const digest = (value: string) => text(value) && /^[a-f0-9]{64}$/.test(value)
const capacity = (n: { cpu: number; memory_mib: number }) =>
  positive(n?.cpu) && positive(n.memory_mib)
type Sample = NonNullable<PairState['source']> | PairState['points'][number]
function sample(s: Sample) {
  return (
    text(s?.marker) &&
    /^[a-f0-9]{32}$/.test(s.marker) &&
    digest(s.sha256) &&
    positive(s.progress) &&
    text(s.strategy) &&
    ['baseline', 'quick', 'robust'][s.progress - 1] === s.strategy &&
    s.total === 8 &&
    Number.isInteger(s.passed) &&
    s.passed >= 0 &&
    s.passed <= s.total
  )
}

// Validate the bounded host protocol before a response can update the UI or
// settle a pending write. Capturing a Point and observing it ready are distinct.
function validPair(s: PairState) {
  const { nodes, checks, events, points, stage, source, restored, final, inventory } = s
  if (
    !Array.isArray(nodes) ||
    nodes.length !== 2 ||
    !positive(s.pool_bytes) ||
    !nodes.every((n, i) => capacity(n) && n.id === ['worker-1', 'worker-0'][i] && text(n.health)) ||
    s.safe_to_drain !== false ||
    !Array.isArray(checks) ||
    !checks.length ||
    !checks.every((c) => text(c?.label) && typeof c.ok === 'boolean' && text(c.detail)) ||
    !events.every((e) => text(e.at) && Number.isFinite(Date.parse(e.at))) ||
    events.at(-1)?.kind !== stage ||
    ![1, 2].includes(s.generation) ||
    ![null, 'worker-1', 'worker-0'].includes(s.worker)
  )
    return false
  if (
    !Array.isArray(points) ||
    points.length > 2 ||
    !points.every(
      (p, i) =>
        sample(p) &&
        p.progress === i + 1 &&
        text(p.id) &&
        p.ready === true &&
        p.marker === source?.marker,
    ) ||
    new Set(points.map((p) => p.id)).size !== points.length ||
    ![source, restored, final].every((g) => g === null || (sample(g) && text(g.machine_id))) ||
    (s.chosen !== null && (!text(s.chosen) || s.chosen !== points.at(-1)?.id))
  )
    return false
  if (
    inventory !== undefined &&
    (!inventory ||
      ![inventory.machines, inventory.points, inventory.writable, inventory.frozen].every(
        (n) => n === 0,
      ))
  )
    return false
  if (stage === 'blocked') return true // preserve the last observation for manual review
  const phases = [
    'inventory',
    'linked',
    'queued',
    'running',
    'capturing',
    'armed',
    'dead',
    'fenced',
    'restoring',
    'verified',
    'complete',
    'rejoined',
    'releasing',
    'released',
  ]
  if (!phases.includes(stage)) return false
  const reached = (phase: string) => phases.indexOf(stage) >= phases.indexOf(phase)
  // Running/capturing can repeat. The recovery milestones can only occur once.
  const recovery = phases.slice(phases.indexOf('dead'))
  const observed = events.map((e) => e.kind).filter((k) => recovery.includes(k))
  if (observed.join() !== recovery.filter(reached).join()) return false
  if (
    !!s.run_id !== reached('queued') ||
    !!source !== reached('running') ||
    !!s.chosen !== reached('fenced') ||
    !!restored !== reached('verified') ||
    !!final !== reached('complete') ||
    !!inventory !== reached('released') ||
    s.generation !== (restored ? 2 : 1) ||
    s.worker !== (restored ? 'worker-0' : source && !s.chosen ? 'worker-1' : null)
  )
    return false
  if (reached('armed') && (points.length !== 2 || source?.progress !== 3)) return false
  if (
    restored &&
    (restored.machine_id === source?.machine_id ||
      restored.sha256 !== points[1].sha256 ||
      restored.marker !== points[1].marker ||
      restored.progress !== 2 ||
      restored.passed !== points[1].passed)
  )
    return false
  if (
    final &&
    (final.machine_id !== restored?.machine_id ||
      final.sha256 !== source?.sha256 ||
      final.marker !== source.marker ||
      final.progress !== source.progress ||
      final.passed !== source.passed ||
      final.passed !== final.total)
  )
    return false
  return !reached('rejoined') || nodes.every((n) => n.health === 'alive')
}

function validPriority(s: PriorityState) {
  const { stage, worker, metrics: m } = s
  if (
    s.total_mib !== 384 ||
    s.cut_mib !== 96 ||
    ![0, 96, 384].includes(s.progress_mib) ||
    !['ready', 'queued', 'running', 'complete', 'blocked'].includes(stage) ||
    typeof s.cleanup_verified !== 'boolean' ||
    typeof s.continuity_verified !== 'boolean' ||
    (worker !== null && (!capacity(worker) || !text(worker.id) || !positive(worker.pool_bytes)))
  )
    return false
  if (
    m !== null &&
    (!m ||
      !digest(m.low_sha256) ||
      !digest(m.urgent_sha256) ||
      m.replayed_mib !== 0 ||
      ![
        m.urgent_result_ms,
        m.urgent_placement_ms,
        m.release_confirmed_ms,
        m.resume_ms,
        m.total_ms,
      ].every((n) => Number.isFinite(n) && n >= 0))
  )
    return false
  if (stage === 'blocked') return true
  if (!worker || !!s.run_id !== (stage !== 'ready')) return false
  if (stage === 'ready')
    return (
      !m && !s.events.length && !s.progress_mib && !s.cleanup_verified && !s.continuity_verified
    )
  return stage === 'complete'
    ? !!m && s.progress_mib === s.total_mib && s.continuity_verified && s.cleanup_verified
    : !m
}

function valid(t: Dedicated, s: Snapshot) {
  if (
    !s ||
    s.version !== '0.1.25' ||
    !text(s.stage) ||
    (s.run_id !== null && (!text(s.run_id) || !/^run_[a-f0-9]{32}$/.test(s.run_id))) ||
    (s.stage === 'blocked' ? !text(s.error) : s.error !== null) ||
    !Array.isArray(s.events) ||
    !s.events.every(
      (e, i) =>
        text(e?.kind) &&
        text(e.detail) &&
        Number.isFinite(e.ms) &&
        e.ms >= (i ? s.events[i - 1].ms : 0),
    )
  )
    return false
  return t === 'pair'
    ? 'nodes' in s && validPair(s)
    : 'total_mib' in s && !('nodes' in s) && validPriority(s)
}
export function validate(t: Dedicated, data: Snapshot) {
  if (!valid(t, data)) throw Error('Unexpected private worker response')
  return data
}
export function allowed(t: Dedicated, snap: Snapshot, command: Verb) {
  if (!valid(t, snap)) return false
  if (t === 'priority')
    return command === 'run' && snap.stage === 'ready' && !snap.run_id && !!snap.worker
  if (!('nodes' in snap)) return false
  if (command === 'release') return snap.stage === 'rejoined' && !!snap.run_id
  return (
    !snap.run_id &&
    snap.stage === (command === 'link' ? 'inventory' : 'linked') &&
    snap.nodes.every((n) => n.health === 'alive') &&
    snap.checks.length > 0 &&
    snap.checks.every((c) => c.ok === true)
  )
}
export function reconciled(t: Dedicated, snap: Snapshot, intent: Intent) {
  if (intent.command === 'release')
    return intent.run === snap.run_id && ['releasing', 'released'].includes(snap.stage)
  if (intent.command === 'link') return t === 'pair' && (snap.stage === 'linked' || !!snap.run_id)
  return !!snap.run_id
}
export class Denied extends Error {}
export async function exchange(t: Dedicated, signal: AbortSignal, intent?: Intent) {
  const headers: Record<string, string> = { 'X-Relay-Profile': 'atlas-owner' }
  let body
  if (intent) {
    headers['Content-Type'] = 'application/json'
    headers['Idempotency-Key'] = intent.key
    body = JSON.stringify(
      intent.command === 'run'
        ? { task: t === 'pair' ? 'duration' : 'intermission' }
        : intent.command === 'link'
          ? { nodes: ['worker-1', 'worker-0'] }
          : {},
    )
  }
  const result = await fetch('/connect/' + t + '/api/' + (intent?.command ?? 'state'), {
    method: intent ? 'POST' : 'GET',
    body,
    headers,
    signal,
    mode: 'same-origin',
    credentials: 'omit',
    redirect: 'error',
    cache: 'no-store',
    referrerPolicy: 'same-origin',
  })
  if (!result.ok) {
    if (result.status >= 400 && result.status < 500 && result.status !== 408) throw new Denied()
    throw Error('Private link offline')
  }
  return validate(t, await result.json())
}

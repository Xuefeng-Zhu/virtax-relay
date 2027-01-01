import type { Job, Queue } from './jobs'
import { connectors } from './links'
import { interruptedGeneration, needsReconnect } from './nativeGrant'
import { matchesProfile, type GrantStatus } from './workspace'

export type OwnerCheck = {
  state: 'disabled' | 'offline' | 'denied' | 'invalid' | 'available' | 'interrupted' | GrantStatus
  worker?: { cpu: number; memory_mib: number }
  checkedAt?: number
  run?: { id: string; status: string }
  generation?: number
}

function isGrantStatus(state: string): state is GrantStatus {
  return ['ready', 'stale', 'disconnected', 'unlinked'].includes(state)
}
const runStates = new Set<Job['status']>([
  'queued',
  'running',
  'pausing',
  'paused',
  'review',
  'cleaning',
  'cancelled',
  'expired',
  'completed',
  'blocked',
])
const positive = (n: number) => Number.isSafeInteger(n) && n > 0
// Match the single-server report emitted by scripts/compute_check.py.
const checkNames = [
  'Control',
  'Topology',
  'Version',
  'Worker 1',
  'Worker 1 build',
  'Worker 1 CPU',
  'Worker 1 resources',
  'Storage',
]

// GET reads the service's last SDK observation. It neither probes KVM nor renews a grant.
function observation(queue: Queue): OwnerCheck {
  const invalid = { state: 'invalid' } as const
  const ws = queue?.workspace
  if (
    queue?.tenant !== 'atlas' ||
    queue.role !== 'owner' ||
    !ws ||
    ws.tenant !== queue.tenant ||
    ws.role !== queue.role ||
    !matchesProfile('atlas-owner', ws, true) ||
    !Array.isArray(ws.catalog) ||
    ws.catalog.length !== 1 ||
    !Array.isArray(ws.pools) ||
    ws.pools.length > 1 ||
    !Array.isArray(queue.jobs) ||
    queue.jobs.length > ws.pools.length
  )
    return invalid

  const [host] = ws.catalog
  if (
    host?.id !== 'linux' ||
    host.kind !== 'host' ||
    host.version !== '0.1.25' ||
    !('build' in host) ||
    host.build !== '14b855de77d891b0' ||
    !('rules' in host) ||
    typeof host.rules !== 'number' ||
    !Number.isInteger(host.rules) ||
    host.rules < 5 ||
    host.rules > 13 ||
    host.compatible !== true ||
    !Array.isArray(host.checks) ||
    host.checks.length !== checkNames.length ||
    !host.checks.every((c, i) => c?.label === checkNames[i] && c.ok === true) ||
    !Array.isArray(host.nodes) ||
    host.nodes.length !== 1
  )
    return invalid
  const [node] = host.nodes
  if (node?.id !== 'worker-0' || !positive(node.cpu) || !positive(node.memory_mib)) return invalid
  const worker = { cpu: node.cpu, memory_mib: node.memory_mib }
  const checkedAt = Date.now()
  if (!ws.pools.length) return { state: 'available', worker, checkedAt }

  const [pool] = ws.pools
  if (
    pool?.id !== 'linux' ||
    !isGrantStatus(pool.status) ||
    !positive(pool.generation) ||
    !Array.isArray(pool.nodes) ||
    pool.nodes.length !== 1 ||
    pool.nodes[0]?.id !== node.id
  )
    return invalid
  const result: OwnerCheck = { state: pool.status, generation: pool.generation, worker, checkedAt }
  if (queue.jobs.length) {
    const [job] = queue.jobs
    if (
      typeof job?.id !== 'string' ||
      !/^run_[0-9a-f]{32}$/.test(job.id) ||
      !runStates.has(job.status) ||
      job.manifest?.task !== 'duration' ||
      job.manifest.model !== 'fixture' ||
      job.placement?.pool_id !== pool.id ||
      job.placement.status !== pool.status
    )
      return invalid
    result.run = { id: job.id, status: job.status }
  }
  if (needsReconnect(pool, interruptedGeneration())) result.state = 'interrupted'
  return result
}

export async function checkOwnerLink(signal: AbortSignal): Promise<OwnerCheck> {
  if (!connectors().includes('single')) return { state: 'disabled' }
  const bounded = AbortSignal.any([signal, AbortSignal.timeout(13000)])
  try {
    bounded.throwIfAborted()
    const response = await fetch('/connect/single/api/jobs', {
      method: 'GET',
      headers: { 'X-Relay-Profile': 'atlas-owner' },
      credentials: 'omit',
      mode: 'same-origin',
      redirect: 'error',
      cache: 'no-store',
      referrerPolicy: 'no-referrer',
      signal: bounded,
    })
    bounded.throwIfAborted()
    if (response.status === 401 || response.status === 403) return { state: 'denied' }
    if (response.status === 408 || response.status >= 500) return { state: 'offline' }
    if (
      response.status !== 200 ||
      response.redirected ||
      response.headers.get('content-type')?.split(';')[0].trim() !== 'application/json'
    )
      return { state: 'invalid' }
    const data = await response.json()
    bounded.throwIfAborted()
    return observation(data)
  } catch (error) {
    return { state: !bounded.aborted && error instanceof SyntaxError ? 'invalid' : 'offline' }
  }
}

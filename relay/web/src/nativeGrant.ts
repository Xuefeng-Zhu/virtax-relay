import type { Queue } from './jobs'
import type { Pool } from './workspace'

// Single-owner gateway only. Remember a refusal to renew, never a permission.
// A reload in the same tab must not start pulsing the interrupted grant again.
const key = 'relay.ui1:atlas:owner:single:interrupted'

export function interruptedGeneration(): number {
  try {
    const n = Number(sessionStorage.getItem(key))
    return Number.isSafeInteger(n) && n > 0 ? n : 0
  } catch {
    return 0
  }
}

export function rememberInterruption(generation: number) {
  try {
    if (generation) sessionStorage.setItem(key, String(generation))
    else sessionStorage.removeItem(key)
  } catch {
    // Storage can be disabled. The mounted dashboard still holds the generation.
  }
}

// The dedicated endpoint authorizes one worker. Never start heartbeats for a
// replacement node or a missing generation merely because a GET says ready.
export function readyGeneration(pool?: Pool) {
  if (
    pool?.id !== 'linux' ||
    pool.status !== 'ready' ||
    !Number.isSafeInteger(pool.generation) ||
    pool.generation < 1 ||
    pool.nodes?.length !== 1 ||
    pool.nodes[0].id !== 'worker-0'
  )
    return 0
  return pool.generation
}

export function needsReconnect(pool: Pool, interrupted: number) {
  return pool.status === 'ready' && readyGeneration(pool) <= interrupted
}

// Project the private link onto both the list and the task card without editing
// the server snapshot. A placement's generation is historical, not the live grant.
export function nativeView(
  queue: Queue,
  offline: boolean,
  interrupted: number,
  checking = false,
): Queue {
  const ws = queue.workspace
  if (!ws || ws.simulated) return queue
  const pools = ws.pools.map((pool): Pool => {
    if (pool.status === 'unlinked' || pool.status === 'disconnected') return pool
    if (offline) return { ...pool, status: 'offline' }
    if (needsReconnect(pool, interrupted)) return { ...pool, status: 'interrupted' }
    if (checking && pool.status === 'ready') return { ...pool, status: 'checking' }
    return pool
  })
  return withPools(queue, pools)
}

// A sample has no private lease. Hide stale readiness until the next
// authoritative list without manufacturing a revoke or renewal.
export function sampleView(queue: Queue, offline: boolean): Queue {
  const ws = queue.workspace
  if (!offline || !ws?.simulated) return queue
  return withPools(
    queue,
    ws.pools.map((pool) => (pool.status === 'ready' ? { ...pool, status: 'offline' } : pool)),
  )
}

function withPools(queue: Queue, pools: Pool[]): Queue {
  const ws = queue.workspace
  if (!ws) return queue
  return {
    ...queue,
    workspace: { ...ws, pools },
    jobs: queue.jobs.map((job) => {
      const placement = job.placement
      if (!placement || placement.status !== 'ready') return job
      const pool = pools.find((p) => p.id === placement.pool_id)
      return { ...job, placement: { ...placement, status: pool?.status ?? 'offline' } }
    }),
  }
}

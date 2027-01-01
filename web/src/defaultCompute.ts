import type { Workspace } from './workspace'

type Grant = { id: string; generation: number }

export const grantKey = (pool: Grant) => pool.id + ':' + pool.generation
const storageKey = (profile: string) => 'relay.task-compute.v1:' + profile

// A local preference is only a hint. Never use it as proof of an active grant.
export function savedCompute(profile: string) {
  try {
    return localStorage.getItem(storageKey(profile)) ?? ''
  } catch {
    return ''
  }
}

export function saveCompute(profile: string, pool?: Grant) {
  try {
    if (pool) localStorage.setItem(storageKey(profile), grantKey(pool))
    else localStorage.removeItem(storageKey(profile))
    return true
  } catch {
    return false
  }
}

export function preferredPool<T extends Grant>(profile: string, ready: readonly T[]): T | undefined {
  const saved = savedCompute(profile)
  if (saved) return ready.find((p) => grantKey(p) === saved)
  return ready.length === 1 ? ready[0] : ready.find((p) => p.id === 'linux')
}

// Only offer one-click consent for a fresh simulated workspace with exactly
// one checked Linux node. Real workers and reconnects use the full wizard.
export function firstSampleHost(ws: Workspace) {
  if (!ws.simulated || ws.role !== 'owner' || ws.pools.length) return
  const host = ws.catalog.find((c) => c.id === 'linux')
  if (!host?.compatible || host.kind !== 'host' || host.nodes.length !== 1 || !host.checks.length ||
      !host.checks.every((check) => check.ok === true)) return
  return { name: host.name, node: host.nodes[0].id }
}

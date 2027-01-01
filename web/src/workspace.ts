// The BYOC entry point has exactly six local test identities. A URL never
// supplies a bearer token, tenant ID, endpoint or free-form header value.
export const tenants = ['atlas', 'cedar'] as const
export const roles = ['owner', 'operator', 'viewer'] as const
export type Tenant = (typeof tenants)[number]
export type CloudRole = (typeof roles)[number]
export type Profile = `${Tenant}-${CloudRole}`
export const tenantName = { atlas: 'Atlas', cedar: 'Cedar' }

export function readProfile(search: string): Profile | undefined {
  const values = new URLSearchParams(search).getAll('profile')
  if (values.length !== 1) return
  for (const tenant of tenants)
    for (const role of roles) if (values[0] === tenant + '-' + role) return `${tenant}-${role}`
}

type NodeInfo = {
  id: string
  name: string
  arch: string
  cpu: number
  memory_mib: number
  in_use_mib?: number
  health?: string
  membership?: string
  placement?: string
}
type PoolId = 'cluster' | 'linux'
export type Candidate = {
  id: PoolId | 'incompatible'
  kind: 'cluster' | 'host'
  name: string
  version: string
  compatible: boolean
  checks: { label: string; ok: boolean; detail: string }[]
  capabilities: string[]
  nodes: NodeInfo[]
}
export type GrantStatus = 'ready' | 'stale' | 'disconnected' | 'unlinked'
export type Pool = {
  id: PoolId
  name: string
  generation: number
  // These extra states describe the browser's view, never a grant from the API.
  status: GrantStatus | 'offline' | 'interrupted' | 'checking'
  last_seen: string
  capacity: number
  used: number
  nodes: (NodeInfo & { capacity: number; used: number; active_run_id: string | null })[]
  active_jobs: number
}
export type Workspace = {
  profile: Profile
  tenant: Tenant
  role: CloudRole
  simulated: boolean
  operator_enabled: boolean
  catalog: Candidate[]
  pools: Pool[]
}
export type Placement = {
  pool_id: PoolId
  pool_name: string
  status: Pool['status']
  node_id: string | null
  generation: number
}
export type Change =
  | { resource: 'members'; body: { operator_enabled: boolean } }
  | {
      resource: 'compute'
      body: {
        pool_id: PoolId
        generation: number
      } & (
        | { action: 'link'; nodes: string[] }
        | { action: 'disconnect' | 'stale' | 'reconnect' | 'unlink' }
      )
    }

export function matchesProfile(profile: Profile, ws?: Workspace, native = false) {
  return (
    ws?.simulated === !native &&
    (!native || profile === 'atlas-owner') &&
    ws.profile === profile &&
    ws.tenant + '-' + ws.role === profile
  )
}

export const readyPool = (pool: Pool) => pool.status === 'ready'
export const readOnly = (role: string) => role === 'read' || role === 'viewer'
export const operates = (role: string) => role === 'owner' || role === 'operator'

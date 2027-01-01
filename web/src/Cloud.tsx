import { Badge } from './components/ui/badge'
import { DefaultTaskPool } from './DefaultTaskPool'
import { statusTone } from './status'
import { Input } from './components/ui/input'
import { Loading } from './components/ui/skeleton'
import { Button } from './components/ui/button'
import { NativeSelect, NativeSelectOption } from './components/ui/native-select'
import { WorkspaceMenu } from './WorkspaceMenu'
import { EmptyState, ErrorState, PageHeading } from './ui'
import { useState } from 'react'
import {
  ArrowRight,
  CheckCircle2,
  ChevronRight,
  ChevronDown,
  CircleX,
  Eye,
  HardDrive,
  Layers,
  Link2,
  Plus,
  RefreshCw,
  Server,
  ShieldCheck,
  UserRound,
  Users,
} from 'lucide-react'
import {
  readyPool,
  roles,
  tenantName,
  tenants,
  type Candidate,
  type Change,
  type Placement,
  type Pool,
  type Profile,
  type Workspace,
} from './workspace'
import { Modal, type Job } from './jobs'
import type { TemplateRun } from './Templates'
import { short } from './model'
import './cloud.css'
import './computeOnboarding.css'

const roleDescriptions = {
  owner: 'Link compute and manage access',
  operator: 'Queue jobs and approve results',
  viewer: 'Inspect runs and receipts',
}

export function Directory({
  current,
  denied,
  compact = false,
}: {
  current?: Profile
  denied?: boolean
  compact?: boolean
}) {
  return (
    <div className="clDirectory">
      {!current && !compact && (
        <div className="brand">
          <img src="/symbol.svg" alt="" /> Relay
        </div>
      )}
      <div className="clIntro">
        {!current && (compact ? <h2>Choose a workspace</h2> : <h1>Choose a workspace</h1>)}
        <p>Local simulation · Test profiles have no access to private workers.</p>
        {denied && (
          <ErrorState
            compact
            title="This profile is unavailable."
            description="Ask the workspace owner to restore access or choose another profile."
          />
        )}
      </div>
      <div className="clProfiles">
        {tenants.map((tenant) => (
          <section key={tenant} className="box">
            <h2>
              <span className="clMonogram" data-tenant={tenant}>
                {tenantName[tenant][0]}
              </span>
              {tenantName[tenant]}
            </h2>
            {roles.map((role) => {
              const profile = tenant + '-' + role
              return (
                <a
                  href={'/?profile=' + profile + '#/fleet'}
                  aria-label={tenantName[tenant] + ' ' + role}
                  aria-current={current === profile ? 'true' : undefined}
                  key={role}
                  onClick={(e) => {
                    // A revoked operator can reopen the same URL once access returns.
                    if (e.currentTarget.search === location.search) {
                      e.preventDefault()
                      location.reload()
                    }
                  }}
                >
                  <span>
                    <b>{role}</b>
                    <small>{roleDescriptions[role]}</small>
                  </span>
                  {current === profile ? (
                    <CheckCircle2 />
                  ) : !current && !compact && profile === 'atlas-owner' ? (
                    <span className="clTrySample">
                      Try sample <ArrowRight />
                    </span>
                  ) : (
                    <ArrowRight />
                  )}
                </a>
              )
            })}
          </section>
        ))}
      </div>
      <p className="clHint">
        Each workspace keeps its own pools, queue and receipts. Only owners can add compute.
      </p>
      {!current && !compact && (
        <p className="clHint">
          For a private Linux VM, start <code>./demo --fleet --port 8744</code> separately and open
          Compute → Single worker → Set up.
        </p>
      )}
    </div>
  )
}

export function ProfileSwitch({ ws, disabled }: { ws: Workspace; disabled: boolean }) {
  const profiles = roles.map((role) => {
    const id = ws.tenant + '-' + role
    return { id, role, description: roleDescriptions[role], href: '/?profile=' + id + '#/fleet' }
  })
  return (
    <WorkspaceMenu
      workspace={tenantName[ws.tenant]}
      profiles={profiles}
      current={ws.profile}
      disabled={disabled}
    >
      <Button variant="plain" className="clSwitch" aria-label="Switch role" disabled={disabled}>
        <span className="clMonogram">
          <Layers aria-hidden />
        </span>
        <span>
          {tenantName[ws.tenant]}
          <small>{ws.role}</small>
        </span>
        <ChevronDown />
      </Button>
    </WorkspaceMenu>
  )
}

function Health({ state }: { state: Pool['status'] }) {
  return (
    <Badge variant={statusTone(state)} className="clHealth" data-state={state} aria-live="polite">
      <i />
      {state === 'interrupted' ? 'Reconnect required' : state}
    </Badge>
  )
}

export function PlacementBanner({
  placement,
  native = false,
  liveGeneration,
}: {
  placement: Placement
  native?: boolean
  liveGeneration?: number
}) {
  const source = native ? 'Private Virtax placement' : 'Simulated placement'
  const rebound =
    native &&
    placement.status === 'ready' &&
    liveGeneration != null &&
    liveGeneration !== placement.generation
  return (
    <div className="clPlacement" aria-label={source} role="group">
      <a href="#/compute">
        <Server />
        {placement.pool_name}
      </a>
      <Health state={placement.status} />
      <span>
        {placement.node_id ? (
          <>
            Last dispatch <code>{placement.node_id}</code>
          </>
        ) : (
          'Awaiting first dispatch'
        )}
      </span>
      <span>Pool generation {placement.generation} at binding</span>
      {rebound && <span>Current grant {liveGeneration}</span>}
      <small>{source}</small>
      {placement.status !== 'ready' && <a href="#/compute">Check connection</a>}
    </div>
  )
}

type ComputeProps = { ws: Workspace; busy: boolean; add: () => void }
function AddButton({
  busy,
  add,
  secondary = false,
}: Omit<ComputeProps, 'ws'> & { secondary?: boolean }) {
  return (
    <Button
      variant={secondary ? 'outline' : 'default'}
      className={secondary ? 'outline' : 'dark'}
      disabled={busy}
      onClick={add}
    >
      <Plus /> Add compute
    </Button>
  )
}

export function PoolSummary({ ws, busy, add }: ComputeProps) {
  const linked = ws.pools.filter((p) => p.status !== 'unlinked')
  if (!linked.length)
    return (
      <section className="box clStart">
        <div className="clStartTitle">
          <span className="ovIcon">
            <Server />
          </span>
          <div>
            <h2>Set up compute for {tenantName[ws.tenant]}</h2>
            <p>
              {ws.simulated
                ? 'Connect a simulated cluster or Linux host before queuing the first job.'
                : 'Connect the dedicated Virtax worker to run one synthetic task.'}
            </p>
          </div>
          {ws.role === 'owner' && <AddButton busy={busy} add={add} />}
        </div>
        {ws.role === 'owner' ? (
          <ol>
            <li>
              <b>Inspect a target</b>Review read-only compatibility checks.
            </li>
            <li>
              <b>Choose nodes</b>Grant dispatch to selected nodes only.
            </li>
            <li>
              <b>Queue a job</b>Keep each run bound to one pool.
            </li>
          </ol>
        ) : (
          <p>Only a workspace owner can add compute.</p>
        )}
      </section>
    )
  return (
    <a className="box clPlacement" href="#/compute">
      <b>
        <Server /> Compute
      </b>
      {linked.map((p) => (
        <span key={p.id}>
          {p.name} <Health state={p.status} />
        </span>
      ))}
      <small>
        {linked.some(readyPool) ? 'View pools' : 'No ready pools'} <ChevronRight />
      </small>
    </a>
  )
}

export function PoolSelect({
  pools,
  value,
  change,
  native = false,
}: {
  pools: Pool[]
  value: string
  change: (id: string) => void
  native?: boolean
}) {
  const linked = pools.filter((p) => p.status !== 'unlinked')
  return (
    <label>
      Compute pool
      <NativeSelect
        aria-label="Compute pool"
        required
        value={value}
        onChange={(e) => change(e.target.value)}
      >
        <NativeSelectOption value="" disabled>
          Choose a ready pool
        </NativeSelectOption>
        {linked.map((p) => (
          <NativeSelectOption key={p.id} value={p.id} disabled={!readyPool(p)}>
            {p.name} · {p.status} · {p.nodes.length} {p.nodes.length === 1 ? 'node' : 'nodes'}
          </NativeSelectOption>
        ))}
      </NativeSelect>
      <small className="clHint">
        {linked.some(readyPool)
          ? native
            ? 'Private Virtax worker. Dispatch waits if the link goes stale.'
            : 'Simulated placement. If this pool goes offline, work waits here.'
          : 'No pools are ready. Check Compute before queuing.'}
      </small>
    </label>
  )
}

function memory(mib: number) {
  return mib % 1024 ? mib + ' MiB' : mib / 1024 + ' GiB'
}

function specs(node: Candidate['nodes'][number]) {
  return node.arch + ' · ' + node.cpu + ' vCPU · ' + memory(node.memory_mib)
}

type Controls = { busy: boolean; change: (request: Change) => void }
function PoolCard({
  pool,
  manage,
  native,
  busy,
  change,
  jobs,
  templates,
  historyIncomplete,
}: Controls & {
  pool: Pool
  manage: boolean
  jobs: Job[]
  native: boolean
  templates: TemplateRun[]
  historyIncomplete: boolean
}) {
  const { status, id, generation } = pool
  const unavailable =
    status === 'interrupted' ? 'Awaiting grant' : status === 'checking' ? 'Checking' : 'Offline'
  const action = (action: 'stale' | 'disconnect' | 'reconnect' | 'unlink', label: string) => (
    <Button
      variant={action === 'reconnect' ? 'default' : 'outline'}
      className={action === 'reconnect' ? 'dark' : 'outline'}
      disabled={busy || (action === 'unlink' && pool.active_jobs > 0)}
      onClick={() => change({ resource: 'compute', body: { action, pool_id: id, generation } })}
    >
      {label}
    </Button>
  )
  return (
    <section aria-label={pool.name} className="box clPool">
      <div className="clPoolHead">
        <h2>
          {id === 'cluster' ? <Layers /> : <HardDrive />}
          {pool.name}
        </h2>
        <Health state={status} />
        {status === 'ready' && pool.used >= pool.capacity && (
          <Badge variant="info" className="clHealth" data-state="busy">
            Busy · no idle slots
          </Badge>
        )}
        <small>Generation {generation}</small>
      </div>
      <div className="clPoolStats">
        <span>
          Dispatch slots{' '}
          <b>
            {pool.used} / {pool.capacity} in use
          </b>
        </span>
        <span>
          Bound jobs <b>{pool.active_jobs} unfinished</b>
        </span>
        <span>
          Last heartbeat{' '}
          <time dateTime={pool.last_seen}>{new Date(pool.last_seen).toLocaleString()}</time>
        </span>
      </div>
      {pool.nodes.map((n) => {
        const dispatched = jobs.filter(
          (j) => j.placement?.pool_id === id && j.placement.node_id === n.id,
        )
        const active = status === 'ready' && dispatched.find((j) => j.id === n.active_run_id)
        const reports = templates.filter((r) => r.pool_id === id && r.node_id === n.id)
        return (
          <details className="clNodeDetail" key={n.id}>
            <summary className="clNode" aria-label={'Inspect node ' + n.id}>
              <Server />
              <span>
                <b>{n.name}</b>
                {n.name !== n.id && <code>{n.id}</code>}
              </span>
              <small>{specs(n)}</small>
              <span className="clExpand">
                {status === 'ready' ? (n.active_run_id ? 'Busy' : 'Idle') : unavailable}{' '}
                <ChevronRight />
              </span>
            </summary>
            <div className="clNodeBody">
              <strong>
                {native ? 'Virtax dispatch' : 'Simulated dispatch'} · {n.used} of {n.capacity} slots
                in use
              </strong>
              {native && typeof n.in_use_mib === 'number' && (
                <p>
                  Last Virtax observation · {n.in_use_mib} of {n.memory_mib} MiB in use
                  {[n.health, n.membership, n.placement]
                    .filter(Boolean)
                    .map((value) => ' · ' + value)}
                </p>
              )}
              {active && (
                <a className="wkActive" href={'#/runs/' + active.id}>
                  <span>Current dispatch · {active.manifest.title}</span>
                  <small>View run and placement</small>
                  <ArrowRight />
                </a>
              )}
              <p>Last dispatch per run across pool generations</p>
              <small>
                Placement records outlive a worker lease. Open a coding run for its branch VMs and
                cleanup history.
              </small>
              {dispatched.length || reports.length ? (
                dispatched.map((j) => (
                  <div key={j.id} className="wkPlacement">
                    <a href={'#/fleet/' + j.id}>
                      <span>{j.manifest.title}</span>
                      <small>
                        {short(j.id)} · g{j.placement?.generation} · {j.status}
                      </small>
                      <ArrowRight />
                    </a>
                    {j.manifest.task !== 'invoice' && (
                      <a
                        className="wkText"
                        href={'#/compute/' + j.id}
                        aria-label={'VM records for ' + j.manifest.title}
                      >
                        VM records <ArrowRight />
                      </a>
                    )}
                  </div>
                ))
              ) : !historyIncomplete ? (
                <EmptyState compact title="No matching placements in the available records." />
              ) : null}
              {reports.map((r) => (
                <a key={r.id} href={'#/templates/' + r.id}>
                  <span>
                    {r.name} · v{r.version}
                  </span>
                  <small>
                    {r.id.slice(0, 11)} · g{r.pool_generation} · {r.status}
                  </small>
                  <ArrowRight />
                </a>
              ))}
            </div>
          </details>
        )
      })}
      {status === 'checking' ? (
        <p className="clNote">Waiting for the worker to confirm its heartbeat.</p>
      ) : status === 'interrupted' ? (
        <p className="clNote">
          The link is back. Disconnect the old grant or wait for it to expire, then choose Reconnect
          to verify this worker. Relay will not renew the old grant.
        </p>
      ) : status === 'offline' ? (
        <p className="clNote">
          Last known placement.{' '}
          {native
            ? 'Restore the private link to check access.'
            : 'Wait for the local controller to reconnect.'}
        </p>
      ) : (
        status !== 'ready' && (
          <p className="clNote">
            {status === 'stale' && 'Missed heartbeat. '}
            {status === 'unlinked'
              ? 'Unlinked. Kept for run history.'
              : 'Work waits at the next operation. Reconnecting resumes eligible jobs here. Paused jobs stay paused.'}
            {!manage && status !== 'unlinked' && ' Ask the workspace owner to reconnect.'}
            {status === 'disconnected' &&
              !!pool.active_jobs &&
              ' Finish or cancel bound jobs before unlinking.'}
          </p>
        )
      )}
      {manage && status === 'ready' && pool.active_jobs > 0 && (
        <p className="clNote">
          {native
            ? 'Disconnect stops further dispatch. Running VMs can remain allocated.'
            : 'Disconnecting or simulating a missed heartbeat invalidates prior approvals for unfinished jobs.'}
        </p>
      )}
      {manage && status !== 'unlinked' && (
        <div className="clActions">
          {!native && status === 'ready' && action('stale', 'Simulate missed heartbeat')}
          {(status === 'stale' || status === 'disconnected') && action('reconnect', 'Reconnect')}
          {status === 'disconnected'
            ? action('unlink', 'Unlink')
            : action('disconnect', 'Disconnect')}
        </div>
      )}
    </section>
  )
}

const steps = ['Prepare compute', 'Check readiness', 'Allow dispatch', 'First job']

export function ComputeSteps({ step }: { step: 1 | 2 | 3 | 4 }) {
  return (
    <ol className="clSteps" aria-label="Compute setup">
      {steps.map((label, i) => (
        <li key={label} aria-current={i + 1 === step ? 'step' : undefined} data-done={i + 1 < step}>
          {i + 1 < step ? <CheckCircle2 aria-label="Complete" /> : <span>{i + 1}</span>}
          {label}
        </li>
      ))}
    </ol>
  )
}

function WorkspaceAccess({
  ws,
  busy,
  change,
  settings = false,
}: Controls & { ws: Workspace; settings?: boolean }) {
  const owner = ws.role === 'owner'
  if (!ws.simulated) return null
  return (
    <aside className="box clAccess">
      <h2>
        <Users /> Workspace access
      </h2>
      {roles.map((role) => {
        const Icon = role === 'owner' ? ShieldCheck : role === 'operator' ? UserRound : Eye
        return (
          <div key={role}>
            <Icon />
            <span>
              <b>
                {role}
                {role === ws.role && ' · You'}
              </b>
              <small>
                {role === 'operator' && !ws.operator_enabled
                  ? 'Access revoked'
                  : roleDescriptions[role]}
              </small>
            </span>
          </div>
        )
      })}
      {owner ? (
        <>
          {ws.operator_enabled && (
            <p className="clHint">
              Revoking access invalidates existing approvals on unfinished jobs in this workspace.
            </p>
          )}
          <Button
            className="outline"
            disabled={busy}
            onClick={() =>
              change({
                resource: 'members',
                body: { operator_enabled: !ws.operator_enabled },
              })
            }
          >
            {ws.operator_enabled ? 'Revoke operator access' : 'Restore operator access'}
          </Button>
        </>
      ) : (
        <p className="clHint">Only owners manage compute and access.</p>
      )}
      {!settings && (
        <a className="wkText" href="#/settings">
          Workspace settings <ArrowRight />
        </a>
      )}
    </aside>
  )
}

export function WorkspaceSettings({ ws, busy, change }: Controls & { ws: Workspace }) {
  if (!ws.simulated) return null
  return (
    <>
      <div className="ovTitle">
        <h1>Workspace settings</h1>
        <p>{tenantName[ws.tenant]} · Local simulation</p>
      </div>
      <div className="clGrid">
        <div className="clStack">
          <section className="box wkIdentity">
            <h2>
              <UserRound /> Your test identity
            </h2>
            <p className="wkWho">
              <span className="clMonogram" data-tenant={ws.tenant}>
                {tenantName[ws.tenant][0]}
              </span>
              {tenantName[ws.tenant]} <small>{ws.role}</small>
            </p>
            <p>
              {roleDescriptions[ws.role]}. Use the workspace switcher above to try a different role.
              Each sample workspace has its own runs, approvals and compute grants.
            </p>
            <p>
              These are local test profiles on a trusted computer. Anyone here can switch profiles.
              They cannot access the private Virtax gateway.
            </p>
            <a className="wkText" href="/">
              Visit the Relay homepage <ArrowRight />
            </a>
          </section>
          <section className="box wkIdentity">
            <h2>
              <HardDrive /> Compute permissions
            </h2>
            <p>
              Only the owner can link workers or renew dispatch access. Unlinking a pool keeps the
              run history.
            </p>
            <a className="wkText" href="#/compute">
              View compute grants <ArrowRight />
            </a>
          </section>
        </div>
        <WorkspaceAccess ws={ws} busy={busy} change={change} settings />
      </div>
    </>
  )
}

export function Compute({
  ws,
  busy,
  add,
  change,
  jobs = [],
  templates = [],
  historyUnavailable,
  historyLoading,
  sampleJob,
  firstJob,
}: ComputeProps &
  Controls & {
    jobs?: Job[]
    templates?: TemplateRun[]
    historyUnavailable?: boolean
    historyLoading?: boolean
    sampleJob?: () => void
    firstJob?: () => void
  }) {
  const owner = ws.role === 'owner'
  const ready = ws.pools.filter(readyPool)
  const permitted = owner || (ws.simulated && ws.role === 'operator' && ws.operator_enabled)
  const canStart = !busy && firstJob && permitted && ready.length > 0 && !jobs.length
  const showSampleJob = ws.simulated && permitted && sampleJob && !canStart
  const idle = ready.reduce((sum, p) => sum + p.capacity - p.used, 0)
  const empty = !ws.pools.some((p) => p.status !== 'unlinked')
  const canAdd = owner && (ws.simulated || (empty && !jobs.length))
  const emptyTitle = ws.pools.length ? 'Compute unlinked' : 'No linked compute'
  return (
    <>
      <PageHeading
        className="ovTitle clTitle"
        title="Compute"
        description={
          <>
            {tenantName[ws.tenant]} ·{' '}
            {ws.simulated
              ? 'Simulated hosts, compatibility and heartbeats. No cloud connections.'
              : 'Private Virtax · One dedicated server'}
          </>
        }
        actions={
          !empty && (canAdd || showSampleJob) && (
            <>
              {showSampleJob && (
                <Button onClick={sampleJob} disabled={busy || !ready.length} aria-label="New job">
                  <Plus /> New job · Sample
                </Button>
              )}
              {canAdd && <AddButton busy={busy} add={add} secondary />}
            </>
          )
        }
      />
      {ws.simulated && permitted && (
        <DefaultTaskPool key={ws.profile} profile={ws.profile} ready={ready} busy={busy} />
      )}
      <div className="clGrid">
        <div className="clStack">
          {canStart ? (
            <section className="box clFirst">
              <ComputeSteps step={4} />
              <div className="clNextAction">
                <div>
                  <h2>
                    {ready.length === 1
                      ? ready[0].name + ' is linked'
                      : ready.length + ' pools are linked'}
                  </h2>
                  <p>
                    {ws.simulated
                      ? 'Simulated compute. No cloud costs.'
                      : 'Private worker. Cloud charges may apply.'}{' '}
                    {idle > 0
                      ? 'Review the task and confirm where to run it.'
                      : 'The next job will wait for an idle slot.'}
                  </p>
                  {ws.simulated && (
                    <a className="wkText" href="#/templates">
                      Use an inventory template <ArrowRight />
                    </a>
                  )}
                </div>
                <Button variant="default" className="dark" onClick={firstJob}>
                  Run first job <ArrowRight />
                </Button>
              </div>
            </section>
          ) : empty && canAdd ? (
            <section className="box clFirst">
              <ComputeSteps step={1} />
              <div className="clNextAction">
                <div>
                  <h2>{emptyTitle}</h2>
                  <p>
                    {ws.simulated
                      ? 'Choose a sample cluster or Linux host. Review its checks before granting access.'
                      : 'Verify the private worker and grant dispatch for one task.'}
                  </p>
                </div>
                <AddButton busy={busy} add={add} />
              </div>
            </section>
          ) : empty ? (
            <EmptyState
              icon={<Server />}
              title={emptyTitle}
              description={
                owner
                  ? 'The single job for this installation is retained in Fleet.'
                  : 'Ask the workspace owner to link a pool.'
              }
            />
          ) : (
            <div className="clMeter">
              <Server />
              <div>
                <b>{ready.length}</b> Ready pools
              </div>
              <div>
                <b>{ready.reduce((sum, p) => sum + p.nodes.length, 0)}</b> Ready nodes
              </div>
              <div>
                <b>{idle}</b> Idle node slots
              </div>
            </div>
          )}
          {ws.simulated && !empty && (
            historyLoading ? (
              <Loading rows={0}>Loading inventory history…</Loading>
            ) : (
              <p className="clHint" role="status">
                {historyUnavailable
                  ? 'Inventory history unavailable. Only built-in placements are shown.'
                  : 'Placement history includes the latest 50 inventory runs. Slot counts show current built-in dispatches.'}
              </p>
            )
          )}
          {ws.pools.map((p) => (
            <PoolCard
              key={p.id}
              pool={p}
              native={!ws.simulated}
              jobs={jobs}
              templates={templates}
              historyIncomplete={!!historyLoading || !!historyUnavailable}
              manage={owner}
              busy={busy}
              change={change}
            />
          ))}
          {!empty && (
            <p className="clHint">
              Each turn needs an idle node and a Fleet scheduler slot. A job waiting for review
              keeps its pool binding and releases its slot.
            </p>
          )}
          {ws.simulated && (
            <details className="box clGuide">
              <summary>Check your own host locally</summary>
              <p>
                Run from Relay on an authorized Linux worker. This read-only check does not install
                software or connect your host.
              </p>
              <code>python3 -I -S scripts/compute_check.py --host</code>
              <p>
                On a control host with an existing local Virtax configuration and the pinned SDK,
                inspect version, workers and storage.
              </p>
              <code>.venv/bin/python -I scripts/compute_check.py --configured</code>
              <p>
                Keep the results local. Only simulated nodes can be linked in this preview. Existing
                VMs and processes cannot be imported.
              </p>
            </details>
          )}
        </div>
        {!ws.simulated ? (
          <aside className="box clAccess clLiveGuide">
            <h2>
              <Link2 /> Worker link
            </h2>
            <p>
              Keep this browser open. Relay sends a pulse every 3 seconds and stops new dispatch
              after 8 seconds without one.
            </p>
            <p>
              After 45 seconds the pool goes stale. Reconnect to verify the worker and continue the
              same run.
            </p>
            <p className="clHint">
              Unlinking removes dispatch access. The owner must shut down the cloud host separately.
            </p>
          </aside>
        ) : (
          <WorkspaceAccess ws={ws} busy={busy} change={change} />
        )}
      </div>
    </>
  )
}

type ReportRead = { readAt?: number; refresh?: () => void }

// A changed grant, target or node inventory must require a fresh choice.
// A new heartbeat on the same worker should not discard that choice.
function scopeKey(ws: Workspace, candidate: Candidate, pool?: Pool) {
  return JSON.stringify([
    ws.profile,
    ws.simulated,
    candidate.id,
    candidate.version,
    candidate.compatible,
    candidate.checks.map((c) => [c.label, c.ok]),
    candidate.nodes.map((n) => [n.id, n.arch, n.cpu, n.memory_mib]),
    pool?.generation,
  ])
}

export function AddCompute({
  ws,
  busy,
  change,
  close,
  error,
  readAt,
  refresh,
}: Controls &
  ReportRead & {
    ws: Workspace
    close: () => void
    error: string
  }) {
  const [target, inspect] = useState<Candidate['id']>()
  const candidate = ws.catalog.find((c) => c.id === target)
  const pool = ws.pools.find((p) => p.id === target)
  if (ws.role !== 'owner') return null
  return (
    <Modal title="Add compute" close={close}>
      <div className="clWizard">
        {error && (
          <p className="fail" role="alert">
            {error}
          </p>
        )}
        {candidate ? (
          <Checks
            native={!ws.simulated}
            key={scopeKey(ws, candidate, pool)}
            candidate={candidate}
            pool={pool}
            back={() => inspect(undefined)}
            busy={busy}
            change={change}
            readAt={readAt}
            refresh={refresh}
          />
        ) : (
          <>
            <ComputeSteps step={1} />
            <h2>Choose a target</h2>
            <p>
              {ws.simulated
                ? tenantName[ws.tenant] +
                  ' sample workspace. Inspect a simulated cluster or host. No cloud resources are used.'
                : 'Inspect the dedicated Virtax host over the private link. This installation supports one worker and one job.'}
            </p>
            {ws.catalog.map((c) => {
              const linked = ws.pools.some((p) => p.id === c.id && p.status !== 'unlinked')
              return (
                <Button
                  variant="plain"
                  className="clCandidate"
                  aria-label={'Inspect ' + c.name}
                  key={c.id}
                  onClick={() => inspect(c.id)}
                >
                  {c.kind === 'cluster' ? <Layers /> : <HardDrive />}
                  <span>
                    <b>{c.name}</b>
                    <small>
                      {c.version} · {c.kind === 'cluster' ? 'Existing cluster' : 'Linux host'}
                      {c.nodes.length
                        ? ' · ' + c.nodes.length + (c.nodes.length === 1 ? ' node' : ' nodes')
                        : ''}
                    </small>
                  </span>
                  {linked ? (
                    <small>Linked</small>
                  ) : (
                    !c.compatible && <small className="clBlocked">Blocked</small>
                  )}
                  <ChevronRight />
                </Button>
              )
            })}
          </>
        )}
      </div>
    </Modal>
  )
}

export function Checks({
  candidate,
  native = false,
  pool,
  back,
  busy,
  change,
  readAt,
  refresh,
}: Controls &
  ReportRead & {
    candidate: Candidate
    native?: boolean
    pool?: Pool
    back: () => void
  }) {
  const [nodes, select] = useState<string[]>([])
  const [consent, allow] = useState(false)
  const [requested, request] = useState<number>()
  const checking = requested !== undefined && requested === readAt
  const eligible =
    candidate.id !== 'incompatible' &&
    candidate.compatible === true &&
    candidate.nodes.length > 0 &&
    candidate.checks.length > 0 &&
    candidate.checks.every((check) => check.ok === true)
  const linked = pool && pool.status !== 'unlinked'
  const selected = candidate.nodes.filter((n) => nodes.includes(n.id))
  const valid =
    eligible &&
    !linked &&
    selected.length > 0 &&
    selected.length === nodes.length &&
    consent &&
    !busy &&
    !checking
  return (
    <>
      <ComputeSteps step={!eligible || checking ? 2 : linked && pool.status === 'ready' ? 4 : 3} />
      <div className="clCheckHead">
        <h2>{candidate.name}</h2>
        <Button className="outline" onClick={back} disabled={busy}>
          Change target
        </Button>
      </div>
      <div className="clRead">
        <p>
          {candidate.version} · {native ? 'Private Virtax report' : 'Simulated report'}
          {readAt && (
            <>
              {' '}
              · Read at{' '}
              <time dateTime={new Date(readAt).toISOString()}>
                {new Date(readAt).toLocaleTimeString(undefined, { hourCycle: 'h23' })}
              </time>
            </>
          )}
        </p>
        {refresh && (
          <Button
            variant="plain"
            disabled={checking}
            onClick={() => {
              select([])
              allow(false)
              request(readAt)
              refresh()
            }}
          >
            <RefreshCw /> {checking ? 'Reading…' : 'Refresh report'}
          </Button>
        )}
      </div>
      <ul className="clChecks">
        {candidate.checks.map((check) => (
          <li key={check.label} data-ok={check.ok === true}>
            {check.ok === true ? (
              <CheckCircle2 aria-label="Passed" />
            ) : (
              <CircleX aria-label="Failed" />
            )}
            <b>{check.label}</b>
            <span>{check.detail}</span>
          </li>
        ))}
      </ul>
      {!eligible ? (
        <p className="clNote clBlocked" role="status">
          Incompatible host.{' '}
          {native
            ? 'Ask the host administrator to resolve failed or missing checks before retrying.'
            : 'Choose a different target. A simulated report cannot be repaired here.'}
        </p>
      ) : linked ? (
        <p role="status">Already linked. Manage this pool in Compute.</p>
      ) : (
        <>
          <p>
            {native
              ? 'The worker rechecks compatibility and capacity when you link it.'
              : candidate.capabilities.join(' · ')}
          </p>
          <fieldset>
            <legend>Select nodes</legend>
            {candidate.nodes.map((n) => (
              <label key={n.id}>
                <Input
                  type="checkbox"
                  aria-label={'Select ' + n.id}
                  disabled={busy || checking}
                  checked={nodes.includes(n.id)}
                  onChange={(e) => {
                    allow(false)
                    select(e.target.checked ? [...nodes, n.id] : nodes.filter((id) => id !== n.id))
                  }}
                />
                <span>
                  <b>{n.name}</b> {n.name !== n.id && <code>{n.id}</code>}
                  <small>
                    {specs(n)}
                    {native &&
                      typeof n.in_use_mib === 'number' &&
                      ' · ' + memory(n.memory_mib - n.in_use_mib) + ' free at last observation'}
                  </small>
                </span>
              </label>
            ))}
          </fieldset>
          <div className="clScope" role="status">
            {selected.length ? (
              <>
                <strong>
                  {selected.length} of {candidate.nodes.length} selected
                </strong>
                <span>
                  {selected.reduce((sum, n) => sum + n.cpu, 0)} vCPU ·{' '}
                  {memory(selected.reduce((sum, n) => sum + n.memory_mib, 0))} installed
                </span>
              </>
            ) : (
              'Select a node to review its dispatch scope.'
            )}
          </div>
          <label className="clConsent">
            <Input
              type="checkbox"
              aria-label={native ? 'Allow native dispatch' : 'Allow simulated dispatch'}
              checked={consent}
              disabled={busy || checking || !selected.length}
              onChange={(e) => allow(e.target.checked)}
            />
            {native
              ? 'Allow Relay to create test VMs on the selected worker for one synthetic job. Cloud charges may apply.'
              : 'Allow sample jobs on the selected nodes. No cloud charges.'}
          </label>
        </>
      )}
      <Button
        variant="default"
        className="dark"
        disabled={!valid}
        onClick={() => {
          if (valid && candidate.id !== 'incompatible')
            change({
              resource: 'compute',
              body: {
                action: 'link',
                pool_id: candidate.id,
                generation: pool?.generation ?? 0,
                nodes,
              },
            })
        }}
      >
        <Link2 /> Link compute
      </Button>
    </>
  )
}

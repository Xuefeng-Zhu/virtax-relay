import { Hint } from './components/ui/tooltip'
import { Badge } from './components/ui/badge'
import { statusTone } from './status'
import { Input } from './components/ui/input'
import { Button } from './components/ui/button'
import { NativeSelect, NativeSelectOption } from './components/ui/native-select'
import { PageHeading, EmptyState } from './ui'
import type { ReactNode } from 'react'
import {
  ArrowRight,
  ArrowUpRight,
  Boxes,
  Check,
  ChevronRight,
  Clock3,
  FileCode2,
  FileText,
  Filter,
  Inbox,
  Layers,
  PauseCircle,
  ReceiptText,
  Search,
  ShieldAlert,
  ShieldCheck,
  X,
} from 'lucide-react'
import { Status, publicationPlan, suggested } from './JobDetail'
import { invoicePlan } from './Invoice'
import { PriorityMark, sweepState } from './Intermission'
import { humanize, isInvoice, type Job, type Queue, type JobResponse, type FleetTask } from './jobs'
import { short, time } from './model'
import { operates, readOnly, readyPool, tenantName, type Pool } from './workspace'
import type { TemplateRun } from './Templates'
import { PoolSummary } from './Cloud'
import './overview.css'
import './overviewRuns.css'

// Library runs have their own checkpoint and report contract. They share the
// list, but never inherit job actions, reservations or approval semantics.
type Entry = Job | TemplateRun
const inventory = (run: Entry): run is TemplateRun => !('manifest' in run)

export const finished = (job: Entry) => ['completed', 'cancelled', 'expired'].includes(job.status)
// A released worker can still have an unconfirmed external effect. A request
// currently in dispatch or automatic lookup isn't a manual decision yet.
export function held(job: Job) {
  return job.unresolved && !['cleaning', 'publishing'].includes(job.status)
}
export function needsReview(job: Job) {
  return held(job) || job.status === 'review' || job.status === 'blocked'
}
const newest = (a: Entry, b: Entry) => Date.parse(b.created_at) - Date.parse(a.created_at)
export function priority(a: Entry, b: Entry) {
  const rank = (j: Entry) =>
    !inventory(j) && held(j)
      ? 0
      : j.status === 'blocked'
        ? 1
        : j.status === 'review'
          ? 2
          : finished(j)
            ? 4
            : 3
  return (
    rank(a) - rank(b) ||
    (finished(a) && finished(b)
      ? newest(a, b)
      : Date.parse(a.deadline_at) - Date.parse(b.deadline_at))
  )
}

export type Observations = Record<string, JobResponse>
type Note = {
  kind: 'hold' | 'blocked' | 'approval' | 'selection' | 'approved' | 'pending' | 'receipt' | 'idle'
  title: string
  context: string
  binding?: string
}
export function nextStep(job: Job, data?: JobResponse): Note {
  const po = job.manifest.task === 'invoice'
  const target = po ? 'PO exception' : 'Test CI'
  if (held(job))
    return {
      kind: 'hold',
      title: 'Outcome unknown',
      context: target + ' · 1 unit held. Look up the original receipt only.',
    }
  if (job.status === 'blocked')
    return { kind: 'blocked', title: 'Inspect failure', context: job.reason }
  if (job.receipt_id && job.status !== 'review')
    return {
      kind: 'receipt',
      title: job.status === 'published' ? 'Release compute' : 'Receipt verified',
      context: target,
    }
  if (
    job.placement &&
    job.placement.status !== 'ready' &&
    ['queued', 'running', 'review', 'paused'].includes(job.status)
  )
    return {
      kind: 'blocked',
      title: job.status === 'paused' ? 'Reconnect before resuming' : 'Waiting for compute',
      context: job.placement.pool_name + ' · ' + job.placement.status,
    }
  if (job.intermission) {
    const s = job.intermission
    return {
      kind: 'idle',
      title: sweepState(job) + ' · ' + s.completed + '/' + s.total,
      context: s.reason || job.reason,
    }
  }
  if (job.status === 'paused')
    return { kind: 'idle', title: 'Resume when ready', context: job.reason }
  if (job.status !== 'review') return { kind: 'idle', title: job.stage, context: job.reason }
  if (!data || data.job.id !== job.id || data.job.status !== 'review')
    return {
      kind: 'pending',
      title: 'Check run status',
      context: 'Refresh the run before deciding.',
    }
  const { run } = data
  const policy = 'Policy v' + run.policy.version
  if (isInvoice(data)) {
    const plan = invoicePlan(data)
    const { current } = plan
    if (!plan.available || !current || !data.run.invoice.alive || plan.changed || plan.unresolved)
      return {
        kind: 'blocked',
        title: 'Check current PO',
        context: 'Worker and destination need verification.',
      }
    if (!run.policy.allowed || run.budget.spent + run.budget.held >= run.budget.limit)
      return {
        kind: 'blocked',
        title: 'Check run policy',
        context: policy + ' · ' + (run.policy.allowed ? 'Budget exhausted' : 'Reporting revoked'),
      }
    const generation = plan.binding?.generation
    if (!generation)
      return { kind: 'blocked', title: 'Check worker', context: 'No current revision binding.' }
    const revision = 'R' + current.document.version
    const amount = new Intl.NumberFormat('en-US', {
      style: 'currency',
      currency: 'USD',
      signDisplay: 'exceptZero',
    }).format(current.result.variance / 100)
    return {
      kind: plan.approved ? 'approved' : 'approval',
      title: plan.approved
        ? 'Record exception'
        : (plan.stale ? 'Reapprove ' : 'Approve ') + revision,
      context:
        current.document.po_id +
        ' · ' +
        amount +
        ' variance' +
        (plan.stale ? ' · Prior approval stale' : ''),
      binding:
        'Gen ' +
        generation +
        ' · ' +
        policy +
        ' · Base ' +
        current.revision.slice(0, 10) +
        ' · Result ' +
        current.sha256.slice(0, 10),
    }
  }
  const selected = data.run.selected
  if (selected && data.run.provider === 'virtax')
    return { kind: 'idle', title: 'Result selected', context: selected.sha256 }
  const candidate = suggested(data.run)
  if (!selected)
    return {
      kind: 'selection',
      title: 'Compare candidates',
      context: candidate
        ? candidate.name +
          ' · ' +
          candidate.state.passed +
          '/' +
          candidate.state.total +
          ' tests passed'
        : 'No candidates yet',
    }
  const plan = publicationPlan(data.run)
  if (!plan.binding)
    return {
      kind: 'blocked',
      title: 'Check publication',
      context: plan.stop || 'Review the prior request.',
    }
  return {
    kind: plan.approval ? 'approved' : 'approval',
    title: plan.approval
      ? 'Publish to test CI'
      : plan.stale
        ? 'Reapprove base'
        : 'Approve revision',
    context:
      job.manifest.artifact +
      ' · ' +
      candidate?.name +
      (plan.stale ? ' · Prior approval stale' : ''),
    binding:
      'Gen ' +
      selected.generation +
      ' · ' +
      policy +
      ' · Base ' +
      plan.binding.base_revision.slice(0, 10) +
      ' · File ' +
      selected.sha256.slice(0, 10),
  }
}

const filterLabels = {
  all: 'All runs',
  review: 'Needs review',
  working: 'In progress',
  paused: 'Paused',
  finished: 'Closed',
  receipts: 'Receipts',
}
export type FilterKey = keyof typeof filterLabels
const filters: Record<FilterKey, (j: Entry) => boolean> = {
  all: () => true,
  review: (j) => (inventory(j) ? j.status === 'blocked' : needsReview(j)),
  working: (j) => ['queued', 'running', 'pausing', 'cleaning', 'publishing'].includes(j.status),
  paused: (j) => j.status === 'paused',
  finished,
  receipts: (j) => !inventory(j) && !!j.receipt_id && !j.unresolved,
}
export function match(job: Entry, key: FilterKey, query: string, poolName?: string) {
  if (!filters[key](job)) return false
  const fields = inventory(job)
    ? [
        job.name,
        'v' + job.version,
        job.id,
        'Inventory template',
        job.pool_id,
        poolName,
        job.node_id,
        job.status,
        job.artifact_hash,
        job.report && (job.report.passed ? 'Checks passed' : 'Checks failed'),
      ]
    : [
        job.manifest.title,
        job.id,
        job.manifest.artifact,
        job.manifest.task,
        job.manifest.priority,
        job.placement?.pool_name,
        job.placement?.node_id,
        job.intermission && 'Intermission',
        sweepState(job),
        job.status,
        job.receipt_id,
      ]
  return fields.join(' ').toLowerCase().includes(query.trim().toLowerCase())
}
const sources = (j: Job) =>
  j.manifest.task === 'invoice'
    ? 'Local Python'
    : j.manifest.model === 'recorded'
      ? 'Recorded replay'
      : 'Local fixture'
function RunLabel({ job, pool, showDate }: { job: Entry; pool?: string; showDate?: boolean }) {
  const placement = inventory(job)
    ? { pool_name: pool ?? job.pool_id, node_id: job.node_id }
    : job.placement
  return (
    <span className="ovName">
      <span className="ovIcon">
        {inventory(job) ? (
          <Boxes />
        ) : job.manifest.task === 'invoice' ? (
          <FileText />
        ) : (
          <FileCode2 />
        )}
      </span>
      <span>
        <b>{inventory(job) ? job.name + ' · v' + job.version : job.manifest.title}</b>
        <small>
          {!inventory(job) && job.manifest.priority && (
            <PriorityMark priority={job.manifest.priority} />
          )}
          <code>{inventory(job) ? job.id.slice(0, 11) : short(job.id)}</code> ·{' '}
          {inventory(job) ? 'Inventory' : job.manifest.artifact}
        </small>
        {placement && (
          <small>
            {placement.pool_name}
            {placement.node_id && ' · Last on ' + placement.node_id}
          </small>
        )}
        {showDate && (
          <small className="ovCreated">
            Created{' '}
            {new Date(job.created_at).toLocaleString(undefined, {
              month: 'short',
              day: 'numeric',
              hour: '2-digit',
              minute: '2-digit',
            })}
          </small>
        )}
      </span>
    </span>
  )
}
function Deadline({ job }: { job: Entry }) {
  if (finished(job)) return <span className="ovDone">Closed</span>
  return (
    <Hint label={new Date(job.deadline_at).toLocaleString()}>
      <time aria-label={new Date(job.deadline_at).toLocaleString()} dateTime={job.deadline_at}>
        {time(job.deadline_at)}
      </time>
    </Hint>
  )
}

type SummaryProps = {
  queue: Queue
  observations: Observations
  open: (id: string, receipt?: boolean) => void
}
function Summary({
  queue,
  observations,
  library,
  workPending = 0,
  workUnavailable = false,
}: Omit<SummaryProps, 'open'> & {
  library: TemplateRun[]
  workPending?: number
  workUnavailable?: boolean
}) {
  const c = queue.capacity
  const native = queue.workspace?.simulated === false
  const trial = native ? queue.jobs[0] : undefined
  // A paused inventory check is actionable, but never an effect approval.
  const activeTemplates = library.filter((t) => !finished(t)).length
  const attention =
    library.find((t) => t.status === 'blocked') ?? library.find((t) => t.status === 'paused')
  const waiting = queue.jobs.find(
    (j) =>
      j.placement &&
      j.placement.status !== 'ready' &&
      ['queued', 'paused', 'running'].includes(j.status),
  )
  const inbox = queue.jobs.filter(needsReview)
  const kinds = inbox.map((j) => nextStep(j, observations[j.id]).kind)
  const count = (kind: Note['kind']) => kinds.filter((k) => k === kind).length
  const unknown = count('hold')
  const decisions = inbox.length + workPending
  const counts = [
    workPending && workPending + (workPending === 1 ? ' task' : ' tasks'),
    count('approval') && count('approval') + ' awaiting approval',
    unknown && unknown + ' held outcome' + (unknown === 1 ? '' : 's'),
    count('selection') && count('selection') + ' to compare',
    count('approved') && count('approved') + ' approved',
    count('blocked') + count('pending') && count('blocked') + count('pending') + ' to inspect',
  ].filter(Boolean)
  return (
    <section
      className="ovSummary"
      data-task-focus={queue.workspace?.simulated && !native}
      aria-label="Operations summary"
    >
      <div className="ovAttention">
        <Inbox />
        {native ? (
          <>
            <div>
              <h2>
                {trial
                  ? humanize(nextStep(trial, observations[trial.id]).title)
                  : 'One dedicated worker'}
              </h2>
              <p>
                {trial
                  ? trial.manifest.title + ' · ' + short(trial.id)
                  : 'Private Virtax · Fixed task · No model or publish requests'}
              </p>
            </div>
            <a href={trial ? '#/fleet/' + trial.id : '#/compute'}>
              {trial ? 'View run' : 'View worker'} <ArrowRight />
            </a>
          </>
        ) : queue.workspace?.simulated && workPending && !inbox.length ? (
          <>
            <div>
              <h2>Review queue</h2>
              <p>
                {workPending === 1 ? '1 item needs review' : workPending + ' items need review'} ·
                View history and drafts
              </p>
            </div>
            <a href="#/approvals">
              Open inbox <ArrowRight />
            </a>
          </>
        ) : !decisions && waiting ? (
          <>
            <div>
              <h2>Waiting for compute</h2>
              <p>
                {waiting.manifest.title} · {waiting.placement?.pool_name} ·{' '}
                {waiting.placement?.status}
              </p>
            </div>
            <a href="#/compute">
              Check connection <ArrowRight />
            </a>
          </>
        ) : !decisions && attention ? (
          <>
            <div>
              <h2>Inventory run {attention.status}</h2>
              <p>
                {attention.name} · v{attention.version} · {attention.completed}/
                {attention.rows.length} items processed
              </p>
            </div>
            <a href={'#/templates/' + attention.id}>
              View run <ArrowRight />
            </a>
          </>
        ) : (
          <>
            <div>
              <h2>
                {decisions
                  ? decisions +
                    ' ' +
                    (workPending ? 'item' : 'run') +
                    (decisions === 1 ? ' needs' : 's need') +
                    ' review'
                  : workUnavailable
                    ? 'Review queue'
                    : 'No pending decisions'}
              </h2>
              <p>
                {counts.map((value) => (
                  <span key={value}>{value}</span>
                ))}
              </p>
            </div>
            <a href="#/approvals">
              Open inbox <ArrowRight />
            </a>
          </>
        )}
      </div>
      <div className="ovCapacity" aria-label="Capacity">
        <h2>
          <Layers /> {queue.workspace ? 'Scheduler slots' : 'Dispatch slots'}{' '}
          <b>
            {c.used} / {c.slots} in use
          </b>
        </h2>
        <div aria-hidden="true">
          {Array.from({ length: c.slots }, (_, i) => (
            <span key={i} data-used={i < c.used} />
          ))}
        </div>
        <p>
          {native
            ? c.active + ' active · Single-run trial'
            : c.active +
              '/' +
              c.queue_limit +
              ' active' +
              (queue.workspace ? ' built-in runs' : ' in tenant')}{' '}
          <i /> {c.queued} queued
          {activeTemplates > 0 && (
            <>
              {' '}
              <i /> {activeTemplates} active template {activeTemplates === 1 ? 'run' : 'runs'}
            </>
          )}
        </p>
      </div>
    </section>
  )
}

const templates: Record<FleetTask, string> = {
  fee: 'Compare two fixes for the daily fee cap, then send one tested file to synthetic CI.',
  invoice: 'Pause the local worker, change the purchase order and review the revised variance.',
  duration: 'Compare two timeout fixes or try priority scheduling with Intermission.',
}
export function FirstRun({
  queue,
  start,
  busy,
}: {
  queue: Queue
  start: (task: FleetTask) => void
  busy: boolean
}) {
  if (readOnly(queue.role)) {
    return (
      <EmptyState
        icon={<Layers />}
        title="No runs yet"
        description="Runs in this workspace will appear here."
      />
    )
  }
  const native = queue.workspace?.simulated === false
  return (
    <section className="ovEmpty box">
      <h2>Choose a first job</h2>
      <p>
        {native
          ? 'One synthetic task on Private Virtax. No model requests or external writes.'
          : 'Synthetic inputs only. No model requests, external writes or payments.'}
      </p>
      {(Object.keys(templates) as FleetTask[])
        .filter((k) => (native ? k === 'duration' : queue.role !== 'agent' || k === 'fee'))
        .map((k) => (
          <Button variant="plain" key={k} disabled={busy} onClick={() => start(k)}>
            <span className="ovIcon">{k === 'invoice' ? <FileText /> : <FileCode2 />}</span>
            <span>
              <b>
                {
                  {
                    fee: 'Parking fee',
                    invoice: 'Invoice reconciliation',
                    duration: 'Duration parser',
                  }[k]
                }
              </b>
              <small>
                {native
                  ? 'Compare two timeout fixes on the dedicated worker and keep a tested file.'
                  : templates[k]}
              </small>
            </span>
            <ChevronRight />
          </Button>
        ))}
    </section>
  )
}

function templateStep(run: TemplateRun, pool?: Pool) {
  if (run.status === 'completed')
    return !run.report || !run.artifact_hash
      ? 'Check report'
      : run.report.passed
        ? 'Checks passed'
        : 'Checks failed'
  if (finished(run)) return 'No report'
  if (!pool || !readyPool(pool)) return 'Check compute'
  if (pool.generation !== run.pool_generation) return 'Review new grant'
  if (run.status === 'blocked') return 'Inspect failure'
  if (run.status === 'paused') return 'Review checkpoint'
  return run.completed + ' / ' + run.rows.length + ' items'
}

function RunRow({
  job,
  queue,
  observations,
  open,
  showDate,
}: SummaryProps & { job: Entry; showDate: boolean }) {
  const template = inventory(job)
  const pool = template ? queue.workspace?.pools.find((p) => p.id === job.pool_id) : undefined
  const step = template
    ? { title: templateStep(job, pool), kind: 'inventory' }
    : nextStep(job, observations[job.id])
  return (
    <div className="ovCols ovRow">
      {template ? (
        <a
          className="ovOpen"
          aria-label={'Open ' + job.name + ' v' + job.version}
          href={'#/templates/' + job.id}
        >
          <RunLabel job={job} pool={pool?.name} showDate={showDate} />
        </a>
      ) : (
        <Button
          variant="plain"
          className="ovOpen"
          aria-label={'Open ' + job.manifest.title}
          onClick={() => open(job.id)}
        >
          <RunLabel job={job} showDate={showDate} />
        </Button>
      )}
      <span className="ovSource">
        {template
          ? 'Local template'
          : queue.workspace?.simulated === false
            ? 'Private Virtax'
            : sources(job)}
      </span>
      {template ? (
        <Badge variant={statusTone(job.status)} className={'flStatus ' + job.status}>
          <i />
          {job.status}
        </Badge>
      ) : (
        <Status job={job} />
      )}
      <span className="ovStep" data-kind={step.kind}>
        {humanize(step.title || job.status)}
      </span>
      <span className="ovTime">
        <Clock3 />
        <Deadline job={job} />
      </span>
      {!template && job.receipt_id && !job.unresolved ? (
        <Button
          variant="plain"
          className="ovReceipt"
          onClick={() => open(job.id, true)}
          aria-label={'Receipt for ' + job.manifest.title}
        >
          <ReceiptText />
          {short(job.receipt_id)}
        </Button>
      ) : (
        <span className="ovEffect" data-held={!template && job.unresolved}>
          {!template && job.unresolved ? '1 held' : '—'}
        </span>
      )}
      <ChevronRight className="ovArrow" />
    </div>
  )
}

export type SearchView = { key: FilterKey; query: string }
type WithWork = {
  work?: ReactNode
  hasWork?: boolean
  workPending?: number
  workUnavailable?: boolean
}
export function Overview({
  work,
  hasWork,
  workPending,
  workUnavailable,
  queue,
  observations,
  open,
  busy,
  start,
  add,
  view,
  filter,
  mode = 'overview',
  templates: recent = [],
  templatesUnavailable = false,
}: SummaryProps &
  WithWork & {
    mode?: 'runs' | 'overview'
    templates?: TemplateRun[]
    templatesUnavailable?: boolean
    busy: boolean
    start: (task: FleetTask) => void
    add: () => void
    view: SearchView
    filter: (v: SearchView) => void
  }) {
  const overview = mode === 'overview'
  const ws = queue.workspace
  const simulated = ws?.simulated === true
  const missing =
    simulated &&
    (templatesUnavailable ||
      recent.some((run) => run.tenant !== queue.tenant || run.role !== queue.role))
  const library = simulated && !missing ? recent : []
  const entries: Entry[] = [...queue.jobs, ...library]
  const matches = entries
    .filter((j) =>
      match(
        j,
        view.key,
        view.query,
        inventory(j) ? ws?.pools.find((p) => p.id === j.pool_id)?.name : undefined,
      ),
    )
    .sort(overview ? priority : newest)
  const jobs = overview && view.key === 'all' && !view.query.trim() ? matches.slice(0, 6) : matches
  return (
    <>
      <div className="ovTitle ovRunTitle">
        <div>
          <h1>
            {simulated ? (overview ? 'Home' : 'Tasks') : overview ? 'Fleet overview' : 'Runs'}
          </h1>
          <p>
            {ws ? tenantName[ws.tenant] : queue.tenant} workspace <span>·</span> {queue.role}{' '}
            <span>·</span>{' '}
            {overview
              ? 'Synthetic workloads only'
              : ws?.simulated === false
                ? 'Single worker · Duration parser only'
                : simulated && !missing
                  ? 'Project tasks, built-in runs and the latest 50 inventory runs'
                  : 'Built-in runs'}
          </p>
        </div>
        {overview && entries.length > 0 && (
          <a href="#/runs">
            View all runs <ArrowRight />
          </a>
        )}
      </div>
      {work}
      {overview && (
        <>
          <Summary
            workPending={workPending}
            workUnavailable={workUnavailable}
            queue={queue}
            observations={observations}
            library={library}
          />
          {ws && <PoolSummary ws={ws} busy={busy} add={add} />}
        </>
      )}
      {missing && (
        <p role="status" className="ovMissing">
          Inventory runs unavailable. Showing built-in runs only.{' '}
          <a href="#/templates">
            Open Templates <ArrowUpRight />
          </a>
        </p>
      )}
      {!entries.length ? (
        !hasWork && !workUnavailable && !missing && (
          overview ? (
            (!ws || ws.pools.some(readyPool)) && <FirstRun queue={queue} start={start} busy={busy} />
          ) : (
            <EmptyState
              icon={<Layers />}
              title="No runs yet"
              action={
                <Button asChild>
                  {ws && !ws.pools.some(readyPool) ? (
                    <a href="#/compute" className="button outline">
                      {ws.role === 'owner' ? 'Connect compute' : 'Check compute'} <ArrowRight />
                    </a>
                  ) : (
                    <a href="#/fleet" className="button outline">
                      Back to fleet <ArrowRight />
                    </a>
                  )}
                </Button>
              }
            />
          )
        )
      ) : (
        <section className="box ovList" aria-label="Runs">
          <div className="ovControls">
            <div role="group" aria-label="Filter runs">
              {(Object.keys(filters) as FilterKey[]).map((key) => (
                <Button
                  variant="plain"
                  key={key}
                  aria-pressed={key === view.key}
                  onClick={() => filter({ ...view, key })}
                >
                  {filterLabels[key]} <span>{entries.filter(filters[key]).length}</span>
                </Button>
              ))}
            </div>
            <div className="ovSearch">
              <Search />
              <Input
                type="search"
                value={view.query}
                onChange={(e) => filter({ ...view, query: e.target.value })}
                aria-label="Find a job"
                placeholder="Search runs"
              />
              {view.query && (
                <Button
                  variant="plain"
                  aria-label="Clear search"
                  onClick={() => filter({ ...view, query: '' })}
                >
                  <X />
                </Button>
              )}
            </div>
            <label className="ovSelect">
              <Filter />
              <NativeSelect
                aria-label="Run filter"
                value={view.key}
                onChange={(e) => filter({ ...view, key: e.target.value as FilterKey })}
              >
                {(Object.keys(filters) as FilterKey[]).map((k) => (
                  <NativeSelectOption key={k} value={k}>
                    {filterLabels[k]} ({entries.filter(filters[k]).length})
                  </NativeSelectOption>
                ))}
              </NativeSelect>
            </label>
          </div>
          {jobs.length > 0 ? (
            <div className="ovRows">
              <div className="ovCols" aria-hidden="true">
                <span>Run / ID</span>
                <span>Source</span>
                <span>Status</span>
                <span>Next step</span>
                <span>Deadline</span>
                <span>Receipt / hold</span>
              </div>
              {jobs.map((job) => (
                <RunRow
                  key={job.id}
                  job={job}
                  open={open}
                  observations={observations}
                  queue={queue}
                  showDate={!overview}
                />
              ))}
            </div>
          ) : (
            <EmptyState
              compact
              icon={<Search />}
              title="No matching runs"
              action={
                <Button className="outline" onClick={() => filter({ key: 'all', query: '' })}>
                  Clear filters
                </Button>
              }
            />
          )}
          <div className="ovFoot">
            <span role="status">
              {jobs.length} of {entries.length} runs
            </span>{' '}
            <span>{overview ? 'Held outcomes first' : 'Newest first'} · Times are local</span>
          </div>
        </section>
      )}
      <div className="ovLimits">
        <span>
          {queue.workspace
            ? 'Each dispatch needs a scheduler slot and a ready node.'
            : 'Tenant slots ' +
              queue.capacity.tenant_used +
              '/' +
              queue.capacity.tenant_slots +
              ' · ' +
              queue.capacity.per_run +
              ' slot per run'}
        </span>
        {queue.workspace?.simulated === false ? (
          <span>
            Single host ·{' '}
            <a href="#/compute">
              Check heartbeat <ArrowUpRight />
            </a>
          </span>
        ) : (
          <span>
            {simulated
              ? 'Local workspace · Simulated compute'
              : 'Live Virtax worker data unavailable'}{' '}
            <a href="#/evidence">
              View recorded evidence <ArrowUpRight />
            </a>
          </span>
        )}
      </div>
    </>
  )
}

const sections = [
  { title: 'Held outcomes', kinds: ['hold'], Icon: ShieldAlert },
  { title: 'Needs investigation', kinds: ['blocked', 'pending'], Icon: PauseCircle },
  { title: 'Awaiting approval', kinds: ['approval'], Icon: ShieldCheck },
  { title: 'Choose a result', kinds: ['selection'], Icon: FileCode2 },
  { title: 'Approved · awaiting action', kinds: ['approved'], Icon: Check },
]
export function InboxView({ queue, observations, open, work, hasWork }: SummaryProps & WithWork) {
  // Only a receipt from this list can establish an accepted effect. The
  // originating approval and exact binding are read inside the linked run.
  const confirmed = queue.jobs.filter((job) => filters.receipts(job)).sort(newest)
  const pending = queue.jobs
    .filter(needsReview)
    .sort(priority)
    .map((job) => ({ job, note: nextStep(job, observations[job.id]) }))
  return (
    <>
      <PageHeading
        className="ovTitle"
        title={queue.workspace?.simulated ? 'Reviews' : 'Approval inbox'}
        description={
          queue.workspace?.simulated
            ? 'Owners approve specs and select verified patches. PR drafts download locally.'
            : operates(queue.role)
              ? 'Check the exact revision and policy. Approval and submission are separate steps.'
              : 'Open a run to inspect its revision and policy. Only operators can act.'
        }
      />
      {work}
      {!hasWork && pending.length === 0 && (
        <EmptyState
          title="Nothing waiting for review"
          action={
            <Button asChild>
              <a href="#/fleet" className="outline button">
                Back to fleet
              </a>
            </Button>
          }
        />
      )}
      {sections.map(({ title, kinds, Icon }) => {
        const rows = pending.filter(({ note }) => kinds.includes(note.kind))
        if (!rows.length) return null
        return (
          <section key={title} className="box ovInbox" aria-label={title} data-kind={kinds[0]}>
            <h2>
              <Icon />
              {title}
              <span>{rows.length}</span>
            </h2>
            {rows.map(({ job, note }) => (
              <Button
                variant="plain"
                key={job.id}
                aria-label={'Review ' + job.manifest.title}
                onClick={() => open(job.id)}
              >
                <RunLabel job={job} />
                <span className="ovReason">
                  <b>{note.title}</b>
                  <span>{note.context}</span>
                  {note.binding && <code>{note.binding}</code>}
                </span>
                <span className="ovReview">
                  <span>
                    Review run <ArrowRight />
                  </span>
                  <small>
                    {job.status} · <Deadline job={job} />
                  </small>
                </span>
              </Button>
            ))}
          </section>
        )
      })}
      {!!confirmed.length && (
        <section className="box ovInbox ovHistory" aria-label="Approval history">
          <h2>
            <ReceiptText /> Approval history <span>{confirmed.length}</span>
          </h2>
          <p>Confirmed synthetic effects only. Open a receipt to inspect the approved revision.</p>
          {confirmed.map((job) => (
            <Button
              variant="plain"
              key={job.id}
              aria-label={'Receipt for ' + job.manifest.title}
              onClick={() => open(job.id, true)}
            >
              <RunLabel job={job} />
              <span className="ovReason">
                <b>
                  {job.manifest.task === 'invoice'
                    ? 'PO exception recorded'
                    : 'Published to test CI'}
                </b>
                <code>{job.receipt_id}</code>
              </span>
              <span className="ovReview">
                <span>
                  View receipt <ArrowRight />
                </span>
                <small>Run · {job.status}</small>
              </span>
            </Button>
          ))}
        </section>
      )}
    </>
  )
}

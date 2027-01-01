import { Badge } from './components/ui/badge'
import { Input } from './components/ui/input'
import { Button } from './components/ui/button'
import { ArrowUpRight, ChevronsUp, Clock3, Layers, Play, Timer } from 'lucide-react'
import { short, time, type Operation, type Run } from './model'
import type { Detail, Job, Priority } from './jobs'
import './intermission.css'

export const sweepName = { batch: 'Duration test sweep', urgent: 'Urgent duration check' }

export function PriorityField({
  value,
  change,
}: {
  value?: Priority
  change: (priority?: Priority) => void
}) {
  return (
    <fieldset className="imChoice">
      <legend>Schedule</legend>
      <div>
        {([undefined, 'batch', 'urgent'] as const).map((p) => (
          <label key={p ?? 'standard'}>
            <Input
              type="radio"
              name="schedule"
              value={p ?? 'standard'}
              checked={value === p}
              onChange={() => change(p)}
            />
            <span>
              {p === 'urgent' ? (
                <>
                  <ChevronsUp />
                  Urgent
                </>
              ) : p === 'batch' ? (
                <>
                  <Layers />
                  Batch
                </>
              ) : (
                'Standard'
              )}
            </span>
          </label>
        ))}
      </div>
      <small>Intermission runs timed tests at Batch or Urgent priority.</small>
    </fieldset>
  )
}

export function PriorityMark({ priority }: { priority: Priority }) {
  return (
    <Badge variant={priority === 'urgent' ? 'warning' : 'info'} className={'imTag ' + priority}>
      {priority === 'urgent' ? (
        <>
          <ChevronsUp />
          Urgent
        </>
      ) : (
        <>
          <Layers />
          Batch
        </>
      )}
    </Badge>
  )
}

export function sweepState(job: Job) {
  if (!job.intermission) return
  const { phase } = job.intermission
  // A scheduler interruption keeps status=running. Only an operator pause
  // can require a manual resume.
  if (job.status === 'paused') return 'Paused by operator'
  if (job.status === 'pausing') return 'Operator pause requested'
  if (job.status === 'completed') return 'Sweep complete'
  if (job.status !== 'running' && job.status !== 'queued') return job.stage
  return {
    waiting: 'Waiting for capacity',
    allocated: 'Testing',
    suspending: 'Yielding to urgent work',
    suspended: job.intermission.interruptions ? 'Preempted' : 'Awaiting allocation',
    resuming: 'Resuming',
    released: 'Allocation released',
    blocked: 'Check allocation',
  }[phase]
}

export function SweepProgress({
  job,
  queueUrgent,
  busy,
}: {
  job: Job
  queueUrgent?: () => void
  busy: boolean
}) {
  const s = job.intermission!
  const batch = job.manifest.priority === 'batch'
  const peer =
    s.peer_id && /^run_[0-9a-f]{32}$/.test(s.peer_id) && s.peer_id !== job.id
      ? s.peer_id
      : undefined
  const canRequest =
    batch &&
    queueUrgent &&
    job.status === 'running' &&
    s.phase === 'allocated' &&
    !s.interruptions &&
    s.completed > 0 &&
    s.completed < s.total
  return (
    <section className="imProgress box" aria-label="Intermission schedule">
      <div>
        <h2>
          <Timer />
          Intermission <span>·</span> {sweepState(job)}
        </h2>
        <p>
          {s.interruptions > 0 && (
            <b>
              {s.interruptions} automatic interruption{s.interruptions === 1 ? '' : 's'} ·{' '}
            </b>
          )}
          {s.reason || job.reason}
        </p>
        {peer && (
          <a href={'#/fleet/' + peer}>
            {batch ? 'Urgent run' : 'Batch run'} <code>{short(peer)}</code>
            <ArrowUpRight />
          </a>
        )}
      </div>
      <div className="imMeter">
        <div>
          <b>
            {s.completed} / {s.total} batches
          </b>
          <small>{(s.completed * 256).toLocaleString('en-US')} cases checked</small>
        </div>
        <div
          role="progressbar"
          aria-label="Test batches"
          aria-valuemin={0}
          aria-valuemax={s.total}
          aria-valuenow={s.completed}
        >
          {Array.from({ length: s.total }, (_, i) => (
            <i key={i} data-done={i < s.completed} />
          ))}
        </div>
      </div>
      {canRequest && (
        <Button variant="default" disabled={busy} className="dark" onClick={queueUrgent}>
          <ChevronsUp />
          Queue urgent job
        </Button>
      )}
    </section>
  )
}

const milestoneNames: Record<string, string> = {
  intermission_reserved: 'Allocation reserved',
  intermission_wait: 'Waiting for capacity',
  intermission_preempt: 'Urgent work requested',
  intermission_suspended: 'Preempted',
  intermission_wake: 'Wake requested',
  intermission_resumed: 'Wake verified',
  intermission_release: 'Allocation released',
  intermission_blocked: 'Allocation blocked',
  paused: 'Paused by operator',
}

// Status changes alone cannot establish why a wake occurred. A person can
// also take over an automatic suspension before capacity becomes available.
export function scheduleEvents(events: Detail['events']) {
  let cause: 'automatic' | 'manual' | undefined
  return events
    .filter((e) => Object.hasOwn(milestoneNames, e.kind))
    .map((e) => {
      let label = milestoneNames[e.kind]
      if (e.kind === 'intermission_suspended') cause = 'automatic'
      if (e.kind === 'paused') cause = 'manual'
      if (e.kind === 'intermission_resumed') {
        if (cause) label = cause === 'manual' ? 'Resumed by operator' : 'Resumed automatically'
        cause = undefined
      }
      return { ...e, label }
    })
}

// Hibernate carries identity, while guest observations live on the preceding
// inspect/patch and the subsequent wake. Match the latest pair only.
export function wakeEvidence(run: Run) {
  if (run.provider !== 'emulator') return
  const ops = run.operations
  const index = ops.findLastIndex((o) => o.kind === 'hibernate')
  const sleep = ops[index]
  if (
    !sleep ||
    sleep.status !== 'succeeded' ||
    !sleep.result?.machine_id ||
    !sleep.params.branch_id ||
    !sleep.params.generation
  )
    return
  const branch = sleep.params.branch_id
  const generation = sleep.params.generation
  const wake = ops.slice(index + 1).find((o) => o.kind === 'wake')
  if (
    !wake ||
    wake.status !== 'succeeded' ||
    wake.result?.machine_id !== sleep.result.machine_id ||
    wake.params.branch_id !== branch ||
    wake.params.generation !== generation ||
    wake.result.branch_id !== branch ||
    sleep.result.branch_id !== branch
  )
    return
  const previous = ops
    .slice(0, index)
    .findLast((o) => o.status === 'succeeded' && o.result?.state && o.result.branch_id === branch)
  const before = previous?.result?.state
  const after = wake.result.state
  if (
    !before?.marker ||
    !after?.marker ||
    !after.sha256 ||
    !before.sha256 ||
    !(before.progress > 0) ||
    (previous?.kind !== 'start' && previous?.params.generation !== generation) ||
    (previous?.result?.machine_id && previous.result.machine_id !== sleep.result.machine_id)
  )
    return
  const matched =
    before.sha256 === after.sha256 &&
    before.marker === after.marker &&
    before.progress === after.progress
  return { matched, before, after, wake }
}

export function ScheduleHistory({
  data,
  inspect,
}: {
  data: Detail
  inspect: (op: Operation) => void
}) {
  const s = data.job.intermission!
  const milestones = scheduleEvents(data.events)
  const observation = wakeEvidence(data.run)
  return (
    <section className="box flPanel imHistory" aria-label="Scheduling history">
      <h2>
        <Clock3 />
        Scheduling history
      </h2>
      <p>
        One emulated allocation · {s.cpu} vCPU · {s.mib.toLocaleString('en-US')} MiB
      </p>
      {milestones.length > 0 && (
        <ol className="jdEvents">
          {milestones.map((e, i) => (
            <li key={i}>
              <time dateTime={e.at}>{time(e.at)}</time>
              <div>
                <b>{e.label}</b>
                {[
                  'intermission_preempt',
                  'intermission_wait',
                  'intermission_suspended',
                  'intermission_blocked',
                ].includes(e.kind) && <p>{e.detail}</p>}
              </div>
            </li>
          ))}
        </ol>
      )}
      {observation && (
        <div className="imWitness">
          <b>{observation.matched ? 'Emulated wake verified' : 'State mismatch'}</b>
          <p>
            Revision {observation.before.progress} → {observation.after.progress}
          </p>
          <p>
            File <code>{short(observation.before.sha256)}</code> →{' '}
            <code>{short(observation.after.sha256)}</code>
          </p>
          <p>
            Marker <code>{short(observation.before.marker)}</code> →{' '}
            <code>{short(observation.after.marker)}</code>
          </p>
          <Button
            variant="link"
            className="link"
            onClick={() => inspect(observation.wake)}
            aria-haspopup="dialog"
          >
            <Play />
            Inspect wake
          </Button>
        </div>
      )}
      {s.digest && (
        <details>
          <summary>Cumulative test digest</summary>
          <code>{s.digest}</code>
          <small>The controller checks 256 generated cases per batch.</small>
        </details>
      )}
    </section>
  )
}

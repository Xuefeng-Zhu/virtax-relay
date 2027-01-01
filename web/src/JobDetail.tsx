import { EmptyState } from './ui'
import { Hint } from './components/ui/tooltip'
import { ExecutionDetails } from './ExecutionDetails'
import { Badge } from './components/ui/badge'
import { statusTone } from './status'
import {
  Table,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
  TableBody,
} from './components/ui/table'
import { Button } from './components/ui/button'
import { SectionTabs } from './SectionTabs'
import { NativeSelect, NativeSelectOption } from './components/ui/native-select'
import { useEffect, useRef, useState } from 'react'
import { AcceptanceReview, projectPasses } from './Factory'
import {
  ArrowLeft,
  ArrowRight,
  ArrowDownToLine,
  AlertTriangle,
  ReceiptText,
  RotateCcw,
  Check,
  CircleCheck,
  CircleX,
  ClipboardCheck,
  FileOutput,
  ListChecks,
  ScrollText,
  Clock3,
  Diamond,
  GitBranch,
  GitPullRequest,
  Layers,
  Pause,
  Play,
  ServerCrash,
  ShieldCheck,
} from 'lucide-react'
import { Graph } from './Graph'
import { LocalHandoff } from './LocalHandoff'
import { PriorityMark, SweepProgress, ScheduleHistory } from './Intermission'
import {
  ciPublication,
  owner,
  pointName,
  removed,
  removing,
  short,
  time,
  type Point,
  type Branch,
  type Operation,
  type Run,
} from './model'
import Invoice, { invoicePlan } from './Invoice'
import './detail.css'
import './runDetailNav.css'
import {
  Modal,
  humanize,
  isInvoice,
  taskName,
  type Controls,
  type Detail,
  type Job,
  type JobResponse,
} from './jobs'

export function Status({ job, label }: { job: Job; label?: string }) {
  const badge = (
    <Badge
      variant={statusTone(job.status)}
      className={'flStatus ' + job.status}
      aria-label={label && label + ' · ' + job.status}
    >
      <i />
      {label ?? job.status}
    </Badge>
  )
  return label ? <Hint label={'Job state · ' + job.status}>{badge}</Hint> : badge
}

type Inspect = (op: Operation) => void
type CaptureResult = NonNullable<Operation['result']> & {
  evidence?: string
  shared_ready?: boolean
  simulated?: boolean
  point_id?: string
}
type Captured = Point & { shared_ready?: boolean; simulated?: boolean }

function sourcePoint(op: Operation) {
  if (op.kind === 'worker_loss' || op.kind === 'checkpoint') return op.result?.checkpoint_id
  if (op.kind === 'restore' || op.kind === 'fork') return op.params.checkpoint_id
}

// Link history by the committed Point and its owning operation. A queued
// request, an allocation or a later branch head cannot prove readiness.
export function pointTrail(run: Run, op: Operation) {
  const id = sourcePoint(op)
  const point: Captured | undefined = run.checkpoints.find((cp) => cp.id === id)
  const capture =
    op.kind === 'checkpoint'
      ? op
      : point &&
        run.operations.find(
          (item) => item.kind === 'checkpoint' && item.result?.checkpoint_id === point.id,
        )
  if (!capture) return
  const observed = capture.result as CaptureResult | null
  const resource = run.resources.find((r) => r.kind === 'point' && r.id === point?.point_id)
  const linked =
    point &&
    capture.status === 'succeeded' &&
    capture.params.branch_id === point.branch_id &&
    capture.params.generation === point.generation &&
    point.point_id === observed?.point_id &&
    observed.evidence === 'verified before capture' &&
    resource &&
    'operation_id' in resource &&
    resource.operation_id === capture.id
  const ready =
    linked &&
    run.provider === 'emulator' &&
    point.simulated === true &&
    point.shared_ready === true &&
    observed?.simulated === true &&
    observed.shared_ready === true
  const uses = linked
    ? run.operations
        .slice(run.operations.findIndex((item) => item.id === capture.id) + 1)
        .filter((item) => {
          if (item.kind === 'checkpoint' || item.status !== 'succeeded' || sourcePoint(item) !== id)
            return false
          // Manual restores may target another branch. Fork and loss requests
          // must reference the branch that owns the Point.
          if (item.kind !== 'restore' && item.params.branch_id !== point.branch_id) return false
          const result = item.result as CaptureResult | null
          return (
            (item.kind !== 'worker_loss' || result?.point_id === point.point_id) &&
            result?.state?.sha256 === point.state.sha256 &&
            result?.state?.marker === point.state.marker &&
            result?.state?.progress === point.state.progress
          )
        })
    : []
  return {
    capture,
    point: linked ? point : undefined,
    uses,
    state: ready
      ? 'Ready · simulated'
      : linked
        ? 'Captured · readiness unverified'
        : capture.status === 'succeeded'
          ? 'Capture link unverified'
          : humanize(capture.status),
    resource: resource?.destroyed ? 'Removed' : resource?.removing ? 'Removing' : undefined,
  }
}

function History({ data, inspect }: { data: Detail; inspect: Inspect }) {
  const { run } = data
  if (data.job.intermission)
    return (
      <div className="flHistory">
        <JobEvents events={data.events} />
      </div>
    )
  const requests = run.operations.filter((op) => op.kind === 'checkpoint')
  return (
    <div className="flHistory">
      <h2>
        <Diamond />
        Checkpoints
      </h2>
      {requests.map((op, i) => {
        const trail = pointTrail(run, op)!
        const label = trail.point ? pointName(run, trail.point.id) : 'Request ' + (i + 1)
        return (
          <Button
            variant="plain"
            key={op.id}
            className="jdPoint"
            aria-label={'Inspect ' + label}
            aria-haspopup="dialog"
            onClick={() => inspect(op)}
          >
            <span>
              <b>
                {label} · {owner(run, op.params.branch_id)}
              </b>
              <small>
                Gen {op.params.generation} · {time(op.created_at)} · {trail.state}
                {trail.resource && ' · ' + trail.resource}
              </small>
            </span>
            <ArrowRight />
          </Button>
        )
      })}
      {!requests.length && <EmptyState compact title="No checkpoint requested." />}
      <JobEvents events={data.events} />
    </div>
  )
}

function JobEvents({ events }: { events: Detail['events'] }) {
  return (
    <>
      <h2>Job events</h2>
      {events.length ? (
        <ol className="jdEvents" reversed>
          {events
            .slice()
            .reverse()
            .map((ev, i) => (
              <li key={events.length - i}>
                <time dateTime={ev.at}>{time(ev.at)}</time>
                <div>
                  <b>{humanize(ev.kind)}</b>
                  {ev.detail && <p>{ev.detail}</p>}
                </div>
              </li>
            ))}
        </ol>
      ) : (
        <p>Waiting for the first event.</p>
      )}
    </>
  )
}

export function OperationInspection({
  run,
  op,
  inspect,
}: {
  run: Run
  op: Operation
  inspect: Inspect
}) {
  const index = run.operations.findIndex((o) => o.id === op.id)
  const trail = pointTrail(run, op)
  const point = trail?.point
  const state = op.result?.state || point?.state
  const name = owner(run, op.result?.branch_id || op.params.branch_id)
  return (
    <div className="jdInspector">
      <div aria-live="polite">
        <h2>
          {humanize(op.kind).replace(/^./, (c) => c.toUpperCase())}
          {name && ' · ' + name}
        </h2>
        <p>
          {op.status}
          {op.elapsed_ms != null && ' · ' + op.elapsed_ms + ' ms'} · {time(op.created_at)}
        </p>
      </div>
      {op.error && <p className="fail">{op.error}</p>}
      {trail && (
        <section className="jdPath" aria-label="Point history">
          <b>
            {point
              ? pointName(run, point.id) + ' · ' + owner(run, point.branch_id)
              : 'Checkpoint request'}
          </b>
          <ol className="jdEvents">
            <li>
              <time>{time(trail.capture.created_at)}</time>
              <div>
                Requested · Gen {trail.capture.params.generation}
                {op.id !== trail.capture.id && (
                  <Button variant="link" className="link" onClick={() => inspect(trail.capture)}>
                    Inspect capture
                  </Button>
                )}
              </div>
            </li>
            <li>
              {point ? <time>{time(point.created_at)}</time> : <span />}
              <div>
                {trail.state}
                {trail.resource && <p>Point now {trail.resource.toLowerCase()}</p>}
              </div>
            </li>
            {trail.uses.map((use) => (
              <li key={use.id}>
                <time>{time(use.created_at)}</time>
                <div>
                  {use.kind === 'fork' ? 'Forked' : 'Restored'} ·{' '}
                  {owner(run, use.result?.branch_id || use.params.branch_id)}
                  {use.result?.generation && ' · Gen ' + use.result.generation}
                  {op.id !== use.id && (
                    <Button variant="link" className="link" onClick={() => inspect(use)}>
                      Inspect {use.kind === 'fork' ? 'fork' : 'restore'}
                    </Button>
                  )}
                </div>
              </li>
            ))}
          </ol>
          <small>
            Times show request creation and the recorded capture. Readiness is a controller
            observation.
          </small>
        </section>
      )}
      {state && (
        <p>
          Progress {state.progress} · {state.passed}/{state.total} tests passed
        </p>
      )}
      <RecordPanel
        obj={{
          Operation: op.id,
          Point: point?.point_id,
          Machine: op.result?.machine_id,
          'SHA-256': state?.sha256,
          'Memory marker': state?.marker,
          'Replay gap': op.result?.replay_gap,
          'Policy version': op.result?.policy_version,
          Receipt: op.result?.receipt_id,
          Requested: new Date(op.created_at).toLocaleString(),
        }}
      />
      <div className="jdNavigate">
        <Button
          className="outline"
          aria-label="Previous operation"
          disabled={index <= 0}
          onClick={() => inspect(run.operations[index - 1])}
        >
          <ArrowLeft />
          Previous
        </Button>
        <small>
          {index + 1} / {run.operations.length}
        </small>
        <Button
          className="outline"
          aria-label="Next operation"
          disabled={index < 0 || index === run.operations.length - 1}
          onClick={() => inspect(run.operations[index + 1])}
        >
          Next
          <ArrowRight />
        </Button>
      </div>
    </div>
  )
}

export function Tests({
  run,
  active,
  focus,
}: {
  run: Run
  active: Branch
  focus: (b: Branch) => void
}) {
  // Keep the inspected result visible first in the narrow, scrollable comparison.
  const branches = [active, ...run.branches.filter((b) => b.id !== active.id)]
  const scroll = useRef<HTMLDivElement>(null)
  useEffect(() => {
    if (scroll.current) scroll.current.scrollLeft = 0
  }, [active.id])
  return (
    <>
      {branches.length > 1 && <small className="flPan">Scroll across to compare branches →</small>}
      <div className="scroll" ref={scroll} tabIndex={0} role="region" aria-label="Test comparison">
        <Table>
          <TableHeader>
            <TableRow>
              <TableHead>{run.task === 'fee' ? 'Minutes' : 'Input'}</TableHead>
              <TableHead>Expected</TableHead>
              {branches.map((b) => (
                <TableHead key={b.id} className={active === b ? 'current' : ''}>
                  <Button
                    variant="plain"
                    aria-label={'Inspect ' + b.name}
                    aria-pressed={b === active}
                    onClick={() => focus(b)}
                  >
                    {b.name}
                  </Button>
                </TableHead>
              ))}
            </TableRow>
          </TableHeader>
          <TableBody>
            {active.state.tests.map((t, i) => (
              <TableRow key={t.name}>
                <TableCell>
                  <Hint label={t.name}>
                    <code aria-label={t.name}>{t.input}</code>
                  </Hint>
                </TableCell>
                <TableCell>{t.expected}</TableCell>
                {branches.map((b) => {
                  const result = b.state.tests[i]
                  return (
                    <TableCell key={b.id} className={active === b ? 'current' : ''}>
                      <span className={result.passed ? 'pass' : 'fail'}>
                        {result.passed ? <CircleCheck /> : <CircleX />}
                        <span className="sr">{result.passed ? 'Passed' : 'Failed'}</span>
                        {result.actual}
                      </span>
                    </TableCell>
                  )
                })}
              </TableRow>
            ))}
          </TableBody>
        </Table>
      </div>
    </>
  )
}

// A saved Point identifies the parent state, never the worker hosting the
// branch now. Only show a lineage shortcut when the capture and use agree.
export function branchOrigin(run: Run, branch: Branch) {
  if (!branch.checkpoint_id) return
  const use = run.operations.findLast((op) => {
    if (
      op.status !== 'succeeded' ||
      op.run_id !== run.id ||
      op.result?.branch_id !== branch.id ||
      op.result.machine_id !== branch.machine_id ||
      sourcePoint(op) !== branch.checkpoint_id
    )
      return false
    // A fork creates a branch at generation one. An explicit restore advances
    // the requested generation. Automatic recovery records its own result.
    if (op.kind === 'fork') return branch.generation === 1
    if (op.kind === 'restore') return op.params.generation === branch.generation - 1
    return op.kind === 'worker_loss' && op.result.generation === branch.generation
  })
  if (!use) return
  const trail = pointTrail(run, use)
  if (trail?.point && trail.uses.includes(use)) return use
}

function machineStatus(run: Run, branch: Branch) {
  const machine = run.resources.find(
    (r) =>
      r.kind === 'machine' && r.id === branch.machine_id && 'run_id' in r && r.run_id === run.id,
  )
  if (!machine || (machine.destroyed && machine.removing)) return 'Unconfirmed'
  if (machine.destroyed) return 'Removed'
  if (machine.removing) return 'Removal pending'
  return machine.destroyed === false && machine.removing === false
    ? 'Retained in ledger'
    : 'Unconfirmed'
}

export function BranchMachines({ run }: { run: Run }) {
  if (!run.branches.length) return null
  return (
    <>
      <h2>
        Branch machines <small>Last observed</small>
      </h2>
      {run.branches.map((branch) => (
        <details key={branch.id}>
          <summary>
            {branch.name} · Gen {branch.generation}
            <span>{machineStatus(run, branch)}</span>
          </summary>
          <RecordPanel
            obj={{
              Machine: branch.machine_id,
              'Last worker': branch.worker_id ?? 'Unassigned',
              'Last phase': branch.phase,
              Generation: branch.generation,
              'Resource ledger': machineStatus(run, branch),
            }}
          />
        </details>
      ))}
    </>
  )
}

function Evidence({
  data,
  active,
  focus,
  tab,
  setTab,
  inspect,
}: {
  inspect: Inspect
  data: Detail
  active?: Branch
  focus: (b: Branch) => void
  tab: string
  setTab: (tab: string) => void
}) {
  const { run, job } = data
  const origin = active && branchOrigin(run, active)
  return (
    <section className="box flEvidence" aria-label="Branch evidence">
      {active && (
        <div className="flRow flInspect">
          <h2>
            <GitBranch />
            {active.name}
          </h2>
          <Badge className="chip">Gen {active.generation}</Badge>
          <small>
            {removed(run, active.machine_id)
              ? 'Removed · last tests'
              : active.worker_id
                ? (run.provider === 'emulator' ? 'Emulator worker · ' : 'Last worker · ') +
                  active.worker_id
                : active.phase}
            {job.intermission && ' · ' + active.state.passed + '/' + active.state.total + ' passed'}
          </small>
          {origin && active.checkpoint_id && (
            <Button
              variant="link"
              className="link jdOrigin"
              aria-haspopup="dialog"
              onClick={() => inspect(origin)}
            >
              <Diamond /> {origin.kind === 'fork' ? 'Forked' : 'Restored'} from{' '}
              {pointName(run, active.checkpoint_id)}
            </Button>
          )}
          <code>SHA-256 {active.state.sha256.slice(0, 12)}</code>
        </div>
      )}
      <SectionTabs
        label="Branch details"
        value={tab}
        onChange={setTab}
        items={['Tests', 'Diff', 'Source', 'History'].map((id) => ({
          id,
          label: id,
          disabled: !active && id !== 'History',
        }))}
      >
        {tab === 'History' ? (
          <History data={data} inspect={inspect} />
        ) : (
          active &&
          (tab === 'Tests' ? (
            <Tests run={run} active={active} focus={focus} />
          ) : (
            <div className="flCode">
              <pre>
                {(tab === 'Diff'
                  ? active.state.diff || 'No changes from the starting file.'
                  : active.state.source
                )
                  .trimEnd()
                  .split('\n')
                  .map((line, i) => (
                    <span
                      key={i}
                      className={line.startsWith('+') ? 'pass' : line.startsWith('-') ? 'fail' : ''}
                    >
                      {line + '\n'}
                    </span>
                  ))}
              </pre>
              <code>SHA-256 {active.state.sha256}</code>
            </div>
          ))
        )}
        {tab === 'Tests' && <p className="flHint">{job.manifest.oracle}</p>}
      </SectionTabs>
    </section>
  )
}

function current(run: Run, branch: Branch) {
  return (
    branch.phase === 'running' &&
    !removed(run, branch.machine_id) &&
    !removing(run, branch.machine_id)
  )
}

function passing(run: Run, branch: Branch) {
  return (
    ['candidate-a', 'candidate-b'].includes(branch.name) &&
    current(run, branch) &&
    branch.state.total > 0 &&
    branch.state.passed === branch.state.total
  )
}

export function suggested(run: Run) {
  return (
    run.branches.find((b) => b.id === run.selected?.branch_id) ||
    run.branches.find((b) => passing(run, b)) ||
    run.branches.at(-1)
  )
}

function bindingOf(branch: Branch) {
  return {
    branch_id: branch.id,
    generation: branch.generation,
    artifact_sha256: branch.state.sha256,
  }
}

export function publicationPlan(run: Run): Decision {
  const publication: Decision = ciPublication(run)
  const branch = run.branches.find((b) => b.id === run.selected?.branch_id)
  const base = run.ci?.base_revision
  if (publication.receipt || publication.review || !run.selected) return publication
  if (
    !branch ||
    !passing(run, branch) ||
    branch.generation !== run.selected.generation ||
    branch.state.sha256 !== run.selected.sha256
  )
    return { ...publication, stop: 'The selected revision is no longer active.' }
  if (!run.policy.allowed) return { ...publication, stop: 'Reporting is revoked.' }
  if (run.budget.spent + run.budget.held >= run.budget.limit)
    return { ...publication, stop: 'The shared budget is exhausted.' }
  if (!base)
    return { ...publication, stop: 'CI target unavailable. Approval and publish are paused.' }
  const binding = { ...bindingOf(branch), base_revision: base, policy_version: run.policy.version }
  const approval = run.operations.findLast((o) => o.kind === 'approve' && o.status === 'succeeded')
  const approved = approval && Object.entries(binding).every(([k, v]) => approval.params[k] === v)
  return {
    ...publication,
    binding,
    approval: approved ? approval.id : undefined,
    stale: !!approval && approval.params.base_revision !== base,
  }
}

type Decision = Partial<ReturnType<typeof ciPublication>> & {
  binding?: ReturnType<typeof bindingOf> & { base_revision: string; policy_version: number }
  approval?: string
  stale?: boolean
  stop?: string
}

function Policy({ data, busy, send }: Controls & { data: JobResponse }) {
  const { run, job } = data
  const can = (action: string) => job.actions.includes(action)
  return (
    <section className="box flPanel jdPolicy" aria-label="Run policy">
      <h2>
        <ShieldCheck />
        Run policy <small>v{run.policy.version}</small>
      </h2>
      <p>
        Reporting {run.policy.allowed ? 'allowed' : 'revoked'} · {run.budget.limit} effect{' '}
        {run.budget.limit === 1 ? 'unit' : 'units'}
      </p>
      <div className="flBudget">
        {Array.from({ length: run.budget.limit }, (_, i) => (
          <i
            key={i}
            data-use={
              i < run.budget.spent
                ? 'spent'
                : i < run.budget.spent + run.budget.held
                  ? 'held'
                  : 'free'
            }
          />
        ))}
      </div>
      <small>
        {run.budget.spent} spent · {run.budget.held} held ·{' '}
        {run.budget.limit - run.budget.spent - run.budget.held} available
      </small>
      {can('revoke') && (
        <Button
          variant="destructive"
          className="outline"
          disabled={busy}
          onClick={() => send({ action: 'revoke' })}
        >
          Revoke reporting
        </Button>
      )}
      {can('grant') && (
        <Button className="outline" disabled={busy} onClick={() => send({ action: 'grant' })}>
          Grant reporting
        </Button>
      )}
    </section>
  )
}

export function Receipt({ run, item }: { run: JobResponse['run']; item: Run['receipts'][number] }) {
  const original = run.operations.find((o) => o.id === item.operation_id && o.kind === 'publish')
  const proof = run.operations.findLast(
    (o) =>
      o.status === 'succeeded' &&
      o.result?.receipt_id === item.id &&
      ((o.kind === 'publish' && o.id === item.operation_id) ||
        (o.kind === 'reconcile_ci' &&
          o.params.publication_id === item.operation_id &&
          o.result.lookup)),
  )
  return (
    <div className="jdReceipt">
      <strong className="pass">
        <CircleCheck />
        {item.effect_key === 'po/exception' ? 'Exception recorded once' : 'Accepted once'}
      </strong>
      <p>{proof?.result?.lookup ? 'Receipt recovered by lookup' : 'Receipt recorded'}</p>
      <small>
        {short(item.id)}
        {item.created_at && ' · ' + time(item.created_at)}
      </small>
      <details id="receipt">
        <summary>Receipt details</summary>
        <code>Receipt {item.id}</code>
        <code>Request {item.operation_id}</code>
        {original?.params && (
          <>
            <code>Approval {original.params.approval_id}</code>
            <code>Base {original.params.base_revision}</code>
            <code>SHA-256 {original.params.artifact_sha256}</code>
            <code>
              Policy v{original.params.policy_version} · Gen {original.params.generation}
            </code>
          </>
        )}
        {proof?.result?.revision && <code>Commit {proof.result.revision}</code>}
        {proof?.result?.effect_id && <code>Effect {proof.result.effect_id}</code>}
      </details>
    </div>
  )
}

function SyntheticCI({ data, send, busy }: Controls & { data: Detail }) {
  const { run, job } = data
  const can = (action: string) => job.actions.includes(action)
  const [simulate, setSimulation] = useState('lost_ack')
  const { binding, stop, approval, stale, receipt, review } = publicationPlan(run)
  if (!run.selected && !receipt && !review) return null
  return (
    <section className={'box flPanel' + (review ? ' jdDecision' : '')} aria-label="Synthetic CI">
      <h2>
        {receipt ? <ReceiptText /> : review ? <AlertTriangle /> : <GitPullRequest />}
        {review && !receipt ? 'Check delivery' : 'Synthetic CI'}
      </h2>
      {receipt ? (
        <Receipt run={run} item={receipt} />
      ) : review ? (
        <>
          <p>Outcome unknown. Check the original request before any further action.</p>
          {can('reconcile') && (
            <Button
              className="outline"
              disabled={busy}
              onClick={() => send({ action: 'reconcile' })}
            >
              Look up receipt
            </Button>
          )}
        </>
      ) : ['completed', 'expired', 'cancelled', 'cleaning'].includes(job.status) ? (
        <p>No test CI receipt recorded. The file remains in the job ledger.</p>
      ) : job.status === 'publishing' ? (
        <p>Waiting for the original request. Check its receipt before taking further action.</p>
      ) : stop ? (
        <p>{stop}</p>
      ) : (
        binding && (
          <>
            <p>
              {approval
                ? 'Revision approved. Sending the report is a separate action.'
                : 'Optional exercise. Sending a test report requires separate approval.'}
            </p>
            {stale && <p className="fail">CI base changed. Review the new revision.</p>}
            <details>
              <summary>
                Base {binding.base_revision.slice(0, 10)} · Policy v{binding.policy_version}
              </summary>
              <code>Base {binding.base_revision}</code>
              <code>File {binding.artifact_sha256}</code>
            </details>
            {approval && can('publish') ? (
              <>
                <label>
                  CI response
                  <NativeSelect value={simulate} onChange={(e) => setSimulation(e.target.value)}>
                    <NativeSelectOption value="normal">Normal response</NativeSelectOption>
                    <NativeSelectOption value="lost_ack">Drop response · lookup</NativeSelectOption>
                    <NativeSelectOption value="unknown">
                      Drop response · no lookup
                    </NativeSelectOption>
                  </NativeSelect>
                </label>
                <Button
                  className="outline"
                  disabled={busy}
                  onClick={() =>
                    send({ action: 'publish', ...binding, approval_id: approval, simulate })
                  }
                >
                  Publish to test CI
                </Button>
              </>
            ) : can('approve') && !approval ? (
              <Button
                className="outline"
                disabled={busy}
                onClick={() => send({ action: 'approve', ...binding })}
              >
                {stale ? 'Approve new revision' : 'Approve exact revision'}
              </Button>
            ) : (
              <p>Reporting controls are unavailable.</p>
            )}
          </>
        )
      )}
    </section>
  )
}

// Only the resource ledger can confirm release. Saving a file, a CI receipt
// and cancelling the job are all independent of retiring the host itself.
function ResourceNote({ data: { run, job } }: { data: Detail }) {
  const remaining = run.resources.filter((r) => !r.destroyed || r.removing)
  const native = run.provider === 'virtax'
  if (!run.resources.length) return null
  if (!remaining.length)
    return (
      <p>
        Job resources released. File retained.{native && ' Check host inventory before shutdown.'}
      </p>
    )
  if (job.status === 'cleaning') return <p>Releasing job resources. Waiting for confirmation.</p>
  if (
    remaining.some((r) => r.removing) ||
    ['blocked', 'completed', 'cancelled', 'expired'].includes(job.status)
  )
    return <p>Release unconfirmed. Check the resource ledger.</p>
  const machines = remaining.filter((r) => r.kind === 'machine').length
  const points = remaining.filter((r) => r.kind === 'point').length
  const action = job.actions.includes('cleanup')
    ? 'Clean up'
    : job.actions.includes('cancel')
      ? 'Cancel job'
      : undefined
  return (
    <p>
      <b>
        {machines} {machines === 1 ? 'VM' : 'VMs'} · {points} {points === 1 ? 'Point' : 'Points'}{' '}
        retained
      </b>
      {action && (
        <>
          {' '}
          · Choose <b>{action}</b> to release them and keep the file.
        </>
      )}
      {native && ' Host shutdown is separate.'}
    </p>
  )
}

function Result({
  data,
  active,
  send,
  busy,
  download,
}: Controls & {
  data: Detail
  active?: Branch
  download: () => void
}) {
  const { run, job } = data
  const pinned = run.selected
  const brief = job.manifest.brief
  const policyOk = !brief || run.policy.allowed
  const source =
    pinned &&
    run.branches.find(
      (branch) =>
        branch.id === pinned.branch_id &&
        branch.generation === pinned.generation &&
        branch.state.sha256 === pinned.sha256,
    )
  return (
    <section className="box flPanel jdDecision" aria-label="Job result">
      <h2>
        {pinned ? <CircleCheck className="pass" /> : <ClipboardCheck />}
        {pinned ? 'Selected result' : 'Review result'}
      </h2>
      {pinned ? (
        <>
          <p>
            <b>
              {owner(run, pinned.branch_id)} · Gen {pinned.generation}
            </b>
            {source && (
              <>
                {' '}
                · {source.state.passed}/{source.state.total} tests passed
              </>
            )}
          </p>
          <Button variant="default" className="dark" onClick={download}>
            <ArrowDownToLine />
            Download {job.manifest.artifact}
          </Button>
          <details>
            <summary>SHA-256 {pinned.sha256.slice(0, 10)}</summary>
            <code>{pinned.sha256}</code>
          </details>
          <ResourceNote data={data} />
        </>
      ) : active && job.actions.includes('select') ? (
        <>
          <p>
            {passing(run, active) && projectPasses(data, active.id) && policyOk ? (
              <>
                <b>{active.name}</b> passed {active.state.passed}/{active.state.total} tests. Keep{' '}
                {job.manifest.artifact} from generation {active.generation}.
              </>
            ) : passing(run, active) && !policyOk ? (
              'Selection is blocked by the current policy. Ask the owner to review access.'
            ) : passing(run, active) ? (
              'This branch misses your examples. Compare the other branch or revise your requirements in Projects.'
            ) : (
              'Inspect a running branch with all tests passing.'
            )}
          </p>
          <Button
            variant="default"
            className="dark"
            disabled={busy || !passing(run, active) || !projectPasses(data, active.id) || !policyOk}
            onClick={() => send({ action: 'select', ...bindingOf(active) })}
          >
            <Check />
            Select result
          </Button>
        </>
      ) : (
        <p>
          {job.status === 'review'
            ? 'Waiting for operator selection.'
            : job.status === 'running' && job.stage === 'Select'
              ? 'Verifying the file and branch generation…'
              : 'No file selected.'}
        </p>
      )}
    </section>
  )
}

const warnings = {
  worker_loss: [
    'Test worker loss',
    'Stop the simulated worker. Recovery needs a usable checkpoint. Later edits may be lost.',
  ],
  cancel: ['Cancel job', 'Stop further job work. Cancellation cannot undo an accepted CI effect.'],
  cleanup: [
    'Clean up',
    'Remove the job’s simulated machines and checkpoints. This cannot be undone.',
  ],
}
type Dangerous = keyof typeof warnings

function RecordPanel({ obj }: { obj: Record<string, unknown> }) {
  return (
    <dl>
      {Object.entries(obj)
        .filter(([, v]) => v !== undefined && v !== null)
        .map(([k, v]) => (
          <div key={k}>
            <dt>{k}</dt>
            <dd>{String(v)}</dd>
          </div>
        ))}
    </dl>
  )
}

// Only fields already exposed to this run's reader are shown. Never render a
// raw operation payload, file contents, session data or an inferred approval.
export function RunAudit({ data, native }: { data: JobResponse; native: boolean }) {
  const { job, run } = data
  const { budget, policy } = run
  const placement = job.placement
  return (
    <div className="jdAudit">
      <h2>{job.manifest.title}</h2>
      <RecordPanel
        obj={{
          Run: job.id,
          'Pool at binding': placement && placement.pool_name + ' · Gen ' + placement.generation,
          'Last dispatch': placement?.node_id,
          'Current policy': native
            ? undefined
            : 'v' + policy.version + ' · Reporting ' + (policy.allowed ? 'allowed' : 'revoked'),
          'Effect units': native
            ? undefined
            : budget.spent + ' spent · ' + budget.held + ' held · ' + budget.limit + ' limit',
          Receipts: native ? undefined : run.receipts.length,
        }}
      />
      <p>
        {native
          ? 'A reconnected link does not prove that a VM was restored. Check Point history for the recorded capture and use.'
          : 'Policy and budget stay outside the worker. Approval covers only the exact revision, artifact, policy and generation recorded.'}
      </p>
      {run.receipts.map((receipt) => (
        <details key={receipt.id}>
          <summary>Receipt · {receipt.effect_key}</summary>
          <RecordPanel obj={{ Receipt: receipt.id, Request: receipt.operation_id }} />
        </details>
      ))}
      {!isInvoice(data) && <BranchMachines run={data.run} />}
      <h2>
        Operations <small>Newest first</small>
      </h2>
      {!run.operations.length && <EmptyState compact title="No operations recorded yet." />}
      {run.operations
        .slice()
        .reverse()
        .map((op) => {
          const branch = run.branches.find(
            (b) => b.id === (op.result?.branch_id ?? op.params.branch_id),
          )
          return (
            <details key={op.id}>
              <summary>
                <time dateTime={op.created_at}>{time(op.created_at)}</time>
                <b>{humanize(op.kind)}</b>
                <span>{humanize(op.status)}</span>
              </summary>
              <RecordPanel
                obj={{
                  Operation: op.id,
                  Requested: new Date(op.created_at).toLocaleString(),
                  Branch: branch?.name,
                  'Source branch':
                    op.params.branch_id && op.params.branch_id !== branch?.id
                      ? run.branches.find((b) => b.id === op.params.branch_id)?.name
                      : undefined,
                  'Requested gen': op.params.generation,
                  'Result gen': op.result?.generation,
                  'Policy version': op.params.policy_version ?? op.result?.policy_version,
                  'Base revision': op.params.base_revision,
                  'SHA-256': op.params.artifact_sha256 ?? op.result?.state?.sha256,
                  Approval: op.params.approval_id,
                  'Original request': op.params.publication_id,
                  Receipt: op.result?.receipt_id,
                  Machine: op.result?.machine_id,
                  Worker: op.result?.worker_id,
                  'Source drain': op.result?.safe_to_drain === false ? 'Unverified' : undefined,
                  Checkpoint: op.result?.checkpoint_id ?? op.params.checkpoint_id,
                }}
              />
            </details>
          )
        })}
    </div>
  )
}

export function JobView({
  data,
  native = false,
  handoffGeneration = 0,
  busy,
  send,
  download,
  queueUrgent,
}: Controls & {
  data: JobResponse
  native?: boolean
  handoffGeneration?: number
  download: () => void
  queueUrgent?: () => void
}) {
  const { job } = data
  const [confirm, ask] = useState<{ action: Dangerous; branch?: Branch }>()
  const [audit, setAudit] = useState(false)
  const [tab, setTab] = useState('Tests')
  const scope = useRef<HTMLElement>(null)
  // Keep the deep link intact and move keyboard focus to the same evidence
  // already on this page, including the mobile layout's reordered result.
  function jump(selector: string, view?: string) {
    const panel = scope.current?.querySelector<HTMLElement>(selector)
    if (!panel) return
    if (view) setTab(view)
    panel.tabIndex = -1
    panel.focus({ preventScroll: true })
    panel.scrollIntoView({ block: 'start' })
  }
  const can = (action: string) => job.actions.includes(action)
  const manifest = job.manifest
  const active =
    !isInvoice(data) && confirm?.branch
      ? data.run.branches.find((b) => b.id === confirm.branch?.id)
      : undefined
  const canStop =
    confirm &&
    can(confirm.action) &&
    (!confirm.branch ||
      (confirm.branch.id === active?.id &&
        confirm.branch.generation === active?.generation &&
        !isInvoice(data) &&
        current(data.run, active)))
  const coding = !isInvoice(data) && !job.intermission
  // The artifact transaction can commit a poll before the scheduler leaves Select.
  const selecting = coding && job.status === 'running' && job.stage === 'Select'
  const saving = selecting && !data.run.selected
  const checking = coding && job.status === 'running' && job.stage === 'Approve'
  const selected =
    coding &&
    !!data.run.selected &&
    !job.unresolved &&
    (selecting || (job.status === 'review' && job.stage === 'Review artifacts'))
  const label = saving
    ? 'Saving file'
    : checking
      ? 'Checking approval'
      : selected
        ? 'File selected'
        : undefined
  const waitingForPO =
    isInvoice(data) &&
    (!data.run.invoice?.alive || !data.run.invoice.revision || !data.run.invoice.document)
  const invoice = isInvoice(data) ? invoicePlan(data) : undefined
  const branches = invoice ? 0 : data.run.branches.length
  return (
    <section className="flWork" aria-label="Selected job" ref={scope}>
      <div className="between flLead">
        <div>
          <div className="flRow">
            <h1>{manifest.title}</h1>
            {manifest.priority && <PriorityMark priority={manifest.priority} />}
            <Status job={job} label={label} />
          </div>
          <p>
            {isInvoice(data) ? (
              'Local simulation · no payments'
            ) : (
              <>
                <code>{manifest.artifact}</code> ·{' '}
                {native
                  ? 'Private Virtax · Synthetic task'
                  : manifest.model === 'recorded'
                    ? 'Recorded replay'
                    : 'Local fixture'}
              </>
            )}{' '}
            {!label && <> · {humanize(job.stage)}</>}
          </p>
          <small className="flDeadline">
            <Clock3 /> Deadline <time dateTime={job.deadline_at}>{time(job.deadline_at)}</time> ·{' '}
            {short(job.id)}
          </small>
        </div>
        <div className="toolbar">
          {can('pause') && (
            <Button className="outline" disabled={busy} onClick={() => send({ action: 'pause' })}>
              <Pause />
              Pause
            </Button>
          )}
          {can('resume') && (
            <Button
              variant="default"
              className="dark"
              disabled={busy || waitingForPO}
              onClick={() => send({ action: 'resume' })}
            >
              <Play />
              Resume
            </Button>
          )}
          {can('cancel') && (
            <Button
              variant="destructive"
              className="outline"
              disabled={busy}
              onClick={() => ask({ action: 'cancel' })}
            >
              Cancel job
            </Button>
          )}
          {!native && can('cleanup') && (
            <Button className="outline" disabled={busy} onClick={() => ask({ action: 'cleanup' })}>
              Clean up
            </Button>
          )}
        </div>
      </div>
      {job.intermission && <SweepProgress job={job} busy={busy} queueUrgent={queueUrgent} />}
      {job.reason &&
        (!job.intermission || job.status === 'blocked' || job.status === 'expired') && (
          <p className={'jdReason ' + job.status} role="status">
            {job.status === 'blocked' || job.status === 'expired' ? (
              <AlertTriangle />
            ) : job.status === 'published' || job.status === 'completed' || selected ? (
              <CircleCheck />
            ) : (
              <ArrowRight />
            )}
            {selected
              ? native
                ? 'Download your file before retiring the worker.'
                : 'Your file is ready to download. Test CI is optional.'
              : job.reason}
          </p>
        )}
      <div className="jdRunNav" role="group" aria-label="Explore run">
        <Button
          variant="plain"
          onClick={() => (invoice ? jump('.invEvents') : jump('.flEvidence', 'History'))}
        >
          <Clock3 /> Timeline
        </Button>
        {branches > 0 && (
          <Button variant="plain" onClick={() => jump('.flEvidence', 'Tests')}>
            <GitBranch /> {branches > 1 ? 'Compare' : 'Branch'}
          </Button>
        )}
        {invoice && (
          <Button variant="plain" onClick={() => jump('.invDecision')}>
            <ListChecks /> Review
          </Button>
        )}
        {(invoice?.current || (coding && (branches > 0 || data.run.selected))) && (
          <Button
            variant="plain"
            onClick={() => jump(invoice ? '.invSummary' : '.flPanel.jdDecision')}
          >
            <FileOutput /> Outputs
          </Button>
        )}
        <Button variant="plain" aria-haspopup="dialog" onClick={() => setAudit(true)}>
          <ScrollText /> Audit
        </Button>
      </div>
      {audit && (
        <Modal title="Run audit" close={() => setAudit(false)}>
          <ExecutionDetails execution={data.execution} />
          <RunAudit data={data} native={native} />
        </Modal>
      )}
      {isInvoice(data) ? (
        <Invoice
          data={data}
          send={send}
          busy={busy}
          policy={<Policy data={data} send={send} busy={busy} />}
          renderReceipt={(item) => <Receipt run={data.run} item={item} />}
        >
          <JobEvents events={data.events} />
        </Invoice>
      ) : (
        <CodingJob
          tab={tab}
          setTab={setTab}
          data={data}
          native={native}
          handoffGeneration={native ? handoffGeneration : 0}
          busy={busy}
          send={send}
          download={download}
          ask={ask}
        />
      )}
      {confirm && (
        <Modal title={warnings[confirm.action][0]} close={() => ask(undefined)}>
          <p>
            <b>{manifest.title}</b>
            {confirm.branch && ' · ' + confirm.branch.name + ' · Gen ' + confirm.branch.generation}
          </p>
          <p>
            {isInvoice(data)
              ? 'Stop the local Python worker. The ledger and any accepted exception remain.'
              : native
                ? 'Release this job’s VMs and Points. Host shutdown is separate. Save your file before retiring the host.'
                : confirm.action === 'cancel' && data.run.selected
                  ? 'Release the simulated VMs and Points. The selected file and any accepted effect stay in the ledger.'
                  : warnings[confirm.action][1]}
          </p>
          {!canStop && <p>Job state changed. Review the latest job first.</p>}
          <div className="dialogActions">
            <Button className="outline" onClick={() => ask(undefined)}>
              Go back
            </Button>
            <Button
              variant="default"
              className="dark"
              disabled={busy || !canStop}
              onClick={() => {
                const { action, branch } = confirm
                ask(undefined)
                send(
                  branch
                    ? { action, branch_id: branch.id, generation: branch.generation }
                    : { action },
                )
              }}
            >
              {warnings[confirm.action][0]}
            </Button>
          </div>
        </Modal>
      )}
    </section>
  )
}

function CodingJob({
  tab,
  setTab,
  data,
  native,
  handoffGeneration,
  busy,
  send,
  download,
  ask,
}: Controls & {
  data: Detail
  native: boolean
  handoffGeneration: number
  download: () => void
  tab: string
  setTab: (tab: string) => void
  ask: (request: { action: Dangerous; branch?: Branch }) => void
}) {
  const { job, run } = data
  const [selected, select] = useState('')
  const active = run.branches.find((b) => b.id === selected) || suggested(run)
  const focus = (b: Branch) => select(b.id)
  const [inspectId, setId] = useState('')
  const op = run.operations.find((o) => o.id === inspectId)
  const inspect: Inspect = (o) => setId(o.id)
  const evidence = useRef<HTMLDivElement>(null)
  const can = (action: string) => job.actions.includes(action)
  const manifest = job.manifest
  const recovery = run.operations.findLast((o) => o.kind === 'worker_loss')
  return (
    <>
      {active ? (
        <Graph
          run={run}
          schedule={!!job.intermission}
          active={active}
          focus={focus}
          inspect={inspect}
          history={() => {
            setTab('History')
            evidence.current?.querySelector<HTMLButtonElement>('.tabs button:last-child')?.focus()
          }}
        />
      ) : (
        <EmptyState
          className="box"
          icon={<Layers />}
          title={job.queue_position == null ? 'No branch yet' : 'Queue position ' + job.queue_position}
          description={taskName[manifest.task] + ' · ' + manifest.oracle}
        />
      )}
      {manifest.brief && <AcceptanceReview data={data} />}
      {recovery && (
        <div className="jdRecovery" role="status">
          <RotateCcw />
          <div>
            {recovery.status === 'succeeded' && recovery.result?.checkpoint_id ? (
              <>
                Recovered {owner(run, recovery.params.branch_id)} from{' '}
                {pointName(run, recovery.result.checkpoint_id)}
                {' · '}
                {recovery.result.previous_worker_id} → {recovery.result.worker_id}
                {' · Gen '}
                {recovery.result.generation} · Replay gap {recovery.result.replay_gap}{' '}
                {recovery.result.replay_gap === 1 ? 'edit' : 'edits'}
                {recovery.elapsed_ms != null && ' · ' + recovery.elapsed_ms + ' ms'}
                <div>Simulated · Source drain unverified</div>
              </>
            ) : (
              recovery.error || 'Simulated worker loss · ' + recovery.status
            )}
          </div>
          <Button variant="link" className="link" onClick={() => inspect(recovery)}>
            Inspect recovery
          </Button>
        </div>
      )}
      <div className="flSplit">
        <div className="flColumn" ref={evidence}>
          <Evidence
            inspect={inspect}
            data={data}
            active={active}
            focus={focus}
            tab={active ? tab : 'History'}
            setTab={setTab}
          />
          {!native && active && can('worker_loss') && (
            <div className="box flLoss between">
              <div>
                <h2>
                  <ServerCrash />
                  Failure test
                </h2>
                <small>
                  Simulate worker loss on {active.name} · Gen {active.generation}
                </small>
              </div>
              <Button
                className="outline"
                disabled={busy || !current(run, active)}
                onClick={() => ask({ action: 'worker_loss', branch: active })}
              >
                Test worker loss
              </Button>
            </div>
          )}
        </div>
        <div className="flColumn">
          {job.intermission ? (
            <ScheduleHistory data={data} inspect={inspect} />
          ) : (
            <Result data={data} active={active} send={send} busy={busy} download={download} />
          )}
          {handoffGeneration > 0 && (
            <LocalHandoff data={data} poolGeneration={handoffGeneration} busy={busy} />
          )}
          {!native && !job.intermission && <SyntheticCI data={data} busy={busy} send={send} />}
          {!native && (!job.intermission || can('grant') || can('revoke')) && (
            <Policy data={data} send={send} busy={busy} />
          )}
          <details className="box flManifest">
            <summary>Job manifest</summary>
            <RecordPanel
              obj={{
                ID: job.id,
                Workspace: manifest.workspace,
                File: manifest.artifact,
                Oracle: manifest.oracle,
                Created: new Date(job.created_at).toLocaleString(),
                Deadline: new Date(job.deadline_at).toLocaleString(),
                Slot: job.slot,
              }}
            />
          </details>
        </div>
      </div>
      {op && (
        <Modal title="Operation details" close={() => setId('')}>
          <OperationInspection run={run} op={op} inspect={inspect} />
        </Modal>
      )}
    </>
  )
}

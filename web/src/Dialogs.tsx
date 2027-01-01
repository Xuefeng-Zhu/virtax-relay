import { EmptyState } from './ui'
import { Textarea } from './components/ui/textarea'
import { Input } from './components/ui/input'
import { Button } from './components/ui/button'
import { NativeSelect, NativeSelectOption } from './components/ui/native-select'
import { Modal } from './RelayDialog'
import { useState } from 'react'
import { ArrowRight, Check, ChevronRight } from 'lucide-react'
import { ActivityList, describe, needsReview, type DialogKind } from './Panels'
import {
  feeExpression,
  filename,
  owner,
  pointName,
  removed,
  removing,
  usablePoint,
  short,
  time,
  type Branch,
  type Command,
  type Listing,
  type Operation,
  type Run,
  type Task,
} from './model'

const labels: Record<DialogKind, string> = {
  checkpoint: 'Capture checkpoint',
  fork: 'Fork from checkpoint',
  restore: 'Restore branch',
  mutate: 'Apply patch',
  effect: 'Send mock report',
  select: 'Select result',
  move: 'Move worker',
  hibernate: 'Hibernate branch',
  wake: 'Wake branch',
  ledger: 'Effect receipts',
  history: 'Checkpoint history',
  runs: 'Run history',
  start: 'New run',
  operation: 'Operation details',
  activity: 'Run activity',
}

type Props = {
  kind: DialogKind
  run: Run
  active: Branch
  listing: Listing
  op?: Operation
  close: () => void
  open: (kind: DialogKind, op?: Operation) => void
  send: (cmd: Command) => void
  choose: (rid: string) => void
}
export function Dialogs({ kind, run, active: b, listing, op, close, open, send, choose }: Props) {
  const cps = run?.checkpoints.filter((c) => usablePoint(run, c)) || []
  const [point, pick] = useState(cps.filter((c) => c.branch_id === b?.id).at(-1) || cps.at(-1))
  const candidates =
    run?.branches.filter(
      (a) =>
        a.phase === 'running' && !removed(run, a.machine_id) && a.state.passed === a.state.total,
    ) || []
  const [candidate, setCandidate] = useState(candidates.find((a) => a === b) || candidates[0])
  const [strategy, setStrategy] = useState(b?.state.strategy === 'robust' ? 'quick' : 'robust')
  const [task, setTask] = useState<Task>(listing.role === 'agent' ? 'fee' : run?.task || 'duration')
  const fee = run?.task === 'fee'
  const [expression, setExpression] = useState(fee ? b?.state.strategy.slice(4) || '' : '')
  const invalid = kind === 'mutate' && fee && !feeExpression(expression)
  const [name, setName] = useState('')
  const [report, setReport] = useState(
    run?.receipts.findLast((r) => r.effect_key !== 'ci/publish')?.effect_key || 'build-report',
  )
  const [simulate, setSimulate] = useState('normal')
  const [target, setTarget] = useState(
    listing.provider === 'emulator' ? (b?.worker_id === 'local-02' ? 'local-01' : 'local-02') : '',
  )
  const isNative = listing.provider === 'virtax'
  function submit() {
    if (invalid) return
    let cmd: Command = { kind }
    if (kind === 'start' && task === 'fee') cmd.task = task
    if (kind === 'fork' && point) {
      const source = run.branches.find((a) => a.id === point.branch_id)!
      cmd = {
        kind,
        branch_id: source.id,
        generation: source.generation,
        checkpoint_id: point.id,
        name,
      }
    }
    if (kind === 'restore' && point) cmd.checkpoint_id = point.id
    if (kind === 'select' && !candidate) return
    if (kind === 'select') cmd = { kind, branch_id: candidate.id, generation: candidate.generation }
    if (kind === 'mutate') cmd = fee ? { kind, expression } : { kind, strategy }
    if (kind === 'effect') cmd = { kind, effect_key: report, simulate }
    if (kind === 'move') cmd.worker_id = target
    send(cmd)
  }
  function content() {
    switch (kind) {
      case 'runs':
        return (
          <div className="group">
            {listing.runs.map((a) => (
              <Button variant="plain" key={a.id} className="item" onClick={() => choose(a.id)}>
                <span>
                  <b>
                    Run {short(a.id)}
                    {listing.role && ' · ' + filename(a.task)}
                  </b>
                  <small>
                    {new Date(a.created_at).toLocaleString()} · {a.branches} branches
                    {a.selected ? ' · Selected' : ''}
                  </small>
                </span>
                {a.id === run.id ? <Check /> : <ChevronRight />}
              </Button>
            ))}
          </div>
        )
      case 'activity':
        return <ActivityList run={run} open={open} all />
      case 'operation':
        return (
          op && (
            <>
              <b>{describe(run, op).title}</b>
              <p>{op.error || 'Recorded by the Relay controller.'}</p>
              <dl>
                {Object.entries({
                  Operation: op.id,
                  Status: op.status,
                  Observed: new Date(op.created_at).toLocaleString(),
                  Attempts: op.attempts,
                  Elapsed: op.elapsed_ms != null ? op.elapsed_ms + ' ms' : 'Pending',
                }).map(([k, v]) => (
                  <div key={k}>
                    <dt>{k}</dt>
                    <dd>{v}</dd>
                  </div>
                ))}
              </dl>
              <details>
                <summary>Request and evidence</summary>
                <pre>
                  {JSON.stringify(
                    {
                      request: op.params,
                      allocation: op.allocation ?? undefined,
                      result: op.result,
                    },
                    null,
                    2,
                  )}
                </pre>
              </details>
            </>
          )
        )
      case 'history':
        return (
          <>
            <p>
              Each checkpoint captures one branch. Policy, receipts and budget stay with the run.
            </p>
            {!run.checkpoints.length ? (
              <p>Capture a checkpoint to fork or restore.</p>
            ) : (
              run.checkpoints
                .slice()
                .reverse()
                .map((c) => (
                  <div key={c.id} className="item">
                    <span>
                      <b>
                        {pointName(run, c.id)} · {owner(run, c.branch_id)} · Gen {c.generation}
                      </b>
                      <small>
                        {time(c.created_at)} · {c.state.passed}/{c.state.total} passed · Progress{' '}
                        {c.state.progress}
                      </small>
                      <small className="mono">
                        {c.point_id}
                        {removed(run, c.point_id)
                          ? ' · Removed'
                          : removing(run, c.point_id)
                            ? ' · Removal unconfirmed'
                            : ''}
                      </small>
                    </span>
                  </div>
                ))
            )}
          </>
        )
      case 'ledger':
        return (
          <>
            <p>These local mock deliveries remain on the run after restoring a branch.</p>
            {!run.receipts.length && <EmptyState compact title="No reports delivered yet." />}
            {run.receipts.map((r) => (
              <div className="item" key={r.id}>
                <span>
                  <b>{r.effect_key}</b>
                  <small>
                    {time(r.created_at)} · Policy v{r.version} · 1 unit
                  </small>
                  <small className="mono">{r.id}</small>
                </span>
              </div>
            ))}
            {run.operations
              .filter((o) => needsReview(run, o))
              .map((o) => (
                <Button
                  variant="plain"
                  key={o.id}
                  className="item warn"
                  onClick={() => open('operation', o)}
                >
                  Review required · {o.params.effect_key || 'ci/publish'}
                  <ChevronRight />
                </Button>
              ))}
          </>
        )
      case 'start':
        return (
          <>
            {listing.role === 'operator' && (
              <label>
                Task
                <NativeSelect value={task} onChange={(e) => setTask(e.target.value as Task)}>
                  <NativeSelectOption value="duration">
                    Duration parser · duration.py
                  </NativeSelectOption>
                  <NativeSelectOption value="fee">Parking fee · fee.py</NativeSelectOption>
                </NativeSelect>
              </label>
            )}
            <p>
              {task === 'fee'
                ? 'Start with a parking fee of zero cents and nine tests.'
                : 'Start with the original duration parser and eight tests.'}{' '}
              Each new run gets a separate policy and two mock report units.
            </p>
            <p>
              {isNative
                ? 'This creates a machine and disk on your configured Virtax cluster.'
                : 'Compute runs in the local emulator. No external services are called.'}
            </p>
          </>
        )
      case 'checkpoint':
        return (
          <>
            <p>
              Capture <b>{b.name}</b> at generation {b.generation} for a future fork or restore.
            </p>
            <p>
              Progress {b.state.progress} · {b.state.passed}/{b.state.total} tests passed ·{' '}
              <code>{short(b.state.sha256)}</code>
            </p>
          </>
        )
      case 'restore':
      case 'fork':
        return (
          <>
            <p>
              {kind === 'restore' ? (
                <>
                  Replace <b>{b.name}</b> with a new machine at generation {b.generation + 1}. The
                  previous machine stays allocated. Policy v{run.policy.version}, spend and receipts
                  carry forward.
                </>
              ) : (
                'Create an independent machine with the memory and file state of this checkpoint.'
              )}
            </p>
            <label>
              Checkpoint
              <NativeSelect
                value={point?.id}
                onChange={(e) => pick(cps.find((c) => c.id === e.target.value))}
              >
                {cps.map((c) => (
                  <NativeSelectOption key={c.id} value={c.id}>
                    {pointName(run, c.id)} · {owner(run, c.branch_id)} · {c.state.passed}/
                    {c.state.total} passed
                  </NativeSelectOption>
                ))}
              </NativeSelect>
            </label>
            {kind === 'fork' && (
              <label>
                Branch name
                <Input
                  required
                  autoFocus
                  maxLength={32}
                  pattern="[A-Za-z0-9][A-Za-z0-9_.\/\-]*"
                  title="Use letters, numbers, dashes, dots, underscores and slashes"
                  value={name}
                  placeholder={fee ? 'fee-v2' : 'parser-v2'}
                  onChange={(e) => setName(e.target.value)}
                />
              </label>
            )}
          </>
        )
      case 'mutate':
        if (fee)
          return (
            <>
              <p>
                Update <b>{b.name}</b> in <code>fee.py</code>. Relay tests the result for every
                whole minute from 0 to 1,440.
              </p>
              <p>
                The first 15 minutes are free. Charge 125 cents per started 30 minutes after that,
                capped at 1,000 cents.
              </p>
              <label>
                Fee expression in cents
                <Textarea
                  autoFocus
                  aria-describedby="expressionHelp"
                  rows={3}
                  required
                  maxLength={160}
                  autoComplete="off"
                  spellCheck={false}
                  autoCapitalize="none"
                  value={expression}
                  onChange={(e) => setExpression(e.target.value)}
                />
              </label>
              <small id="expressionHelp" className="expressionHelp">
                Use <code>minutes</code>, integers up to 1,000,000, parentheses,{' '}
                <code>+ - * // %</code>, <code>min</code>, <code>max</code> or a conditional
                expression.
                <span className={invalid ? 'fail' : ''}>
                  {invalid ? 'Enter one line with no leading or trailing spaces. ' : ''}
                  {expression.length}/160 characters
                </span>
              </small>
            </>
          )
        return (
          <>
            <p>
              Update <b>{b.name}</b> and rerun the eight Python tests.
            </p>
            <label>
              Parser strategy
              <NativeSelect value={strategy} onChange={(e) => setStrategy(e.target.value)}>
                <NativeSelectOption value="quick">
                  Quick fix · handle milliseconds
                </NativeSelectOption>
                <NativeSelectOption value="robust">
                  Full fix · parse compound durations
                </NativeSelectOption>
                <NativeSelectOption value="baseline">Original parser</NativeSelectOption>
              </NativeSelect>
            </label>
          </>
        )
      case 'effect':
        return (
          <>
            <p>
              Simulate a build report from <b>{b.name}</b>. Each new report key costs one unit.
              Reusing a key returns its receipt when allowed.
            </p>
            <label>
              Report key
              <Input
                required
                maxLength={64}
                title="Use letters, numbers, dashes, dots and underscores"
                pattern="[A-Za-z0-9][A-Za-z0-9_.\-]*"
                value={report}
                onChange={(e) => setReport(e.target.value)}
              />
            </label>
            <label>
              Delivery scenario
              <NativeSelect
                value={simulate}
                onChange={(e) => {
                  setSimulate(e.target.value)
                  if (
                    e.target.value !== 'normal' &&
                    run.receipts.some((r) => r.effect_key === report)
                  )
                    setReport('report-' + (run.operations.length + 1))
                }}
              >
                <NativeSelectOption value="normal">Normal delivery</NativeSelectOption>
                <NativeSelectOption value="lost_ack">
                  Lost acknowledgement · reconcile
                </NativeSelectOption>
                <NativeSelectOption value="unknown">
                  Unknown outcome · hold for review
                </NativeSelectOption>
              </NativeSelect>
            </label>
            {!run.policy.allowed && (
              <p className="warn">
                Policy v{run.policy.version} blocks reports. Send to verify denial.
              </p>
            )}
          </>
        )
      case 'hibernate':
      case 'wake':
        return (
          <>
            <p>
              {kind === 'hibernate' ? (
                <>
                  Keep <b>{b.name}</b> at progress {b.state.progress} on the same machine. The
                  branch cannot run or send reports while asleep.
                </>
              ) : (
                <>
                  Resume <b>{b.name}</b> on the same machine. Relay checks its memory marker,
                  progress, file and tests before enabling actions.
                </>
              )}
            </p>
            <p>
              {isNative
                ? 'Virtax stores hibernated memory in the pool. Wake depends on available capacity.'
                : 'The local emulator simulates placement and stores state in PostgreSQL.'}{' '}
              Policy, spend and receipts stay with the run.
            </p>
          </>
        )
      case 'move':
        return (
          <>
            <p>
              {isNative
                ? 'Requires a compatible second worker and shared storage.'
                : 'Simulated placement only.'}{' '}
              An observed move does not establish that the old worker can drain.
            </p>
            <label>
              Destination worker
              <Input
                required
                value={target}
                maxLength={100}
                onChange={(e) => setTarget(e.target.value)}
              />
            </label>
          </>
        )
      case 'select':
        return candidate ? (
          <>
            <p>
              Relay verifies the observed file and tests again before saving one permanent copy of{' '}
              <b>{filename(run.task)}</b>. Branch machines remain separate.
            </p>
            <label>
              Passing branch
              <NativeSelect
                value={candidate.id}
                onChange={(e) => setCandidate(candidates.find((a) => a.id === e.target.value)!)}
              >
                {candidates.map((a) => (
                  <NativeSelectOption key={a.id} value={a.id}>
                    {a.name} · {a.state.passed}/{a.state.total} tests passed
                  </NativeSelectOption>
                ))}
              </NativeSelect>
            </label>
            <small className="mono">SHA-256 · {candidate.state.sha256}</small>
          </>
        ) : (
          <p>
            Select a running branch with {fee ? 'nine' : 'eight'} passing tests. Wake a hibernated
            candidate first.
          </p>
        )
    }
  }
  const action = [
    'start',
    'checkpoint',
    'fork',
    'restore',
    'mutate',
    'effect',
    'select',
    'move',
    'hibernate',
    'wake',
  ].includes(kind)
  return (
    <Modal dismissOutside title={labels[kind]} close={close}>
      <form
        onSubmit={(e) => {
          e.preventDefault()
          if (action) submit()
        }}
      >
        {content()}
        {action && (
          <div className="dialogActions">
            <Button type="button" className="outline" onClick={close}>
              Cancel
            </Button>
            <Button
              type="submit"
              variant="default"
              className="dark"
              disabled={invalid || (kind === 'select' && !candidate)}
            >
              {kind === 'start' ? 'Start run' : labels[kind]}
              <ArrowRight />
            </Button>
          </div>
        )}
      </form>
    </Modal>
  )
}

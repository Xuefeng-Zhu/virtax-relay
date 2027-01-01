import { EmptyState } from './ui'
import { Hint } from './components/ui/tooltip'
import { Badge } from './components/ui/badge'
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
import { useState, useEffect } from 'react'
import { policyObservation } from './evidence'
import {
  Activity,
  ArrowRight,
  ArrowUpRight,
  Braces,
  CircleCheck,
  CircleX,
  CodeXml,
  Diamond,
  Download,
  FileCheck2,
  FlaskConical,
  GitBranch,
  GitFork,
  History,
  KeyRound,
  ListChecks,
  Moon,
  Sun,
  PackageCheck,
  ReceiptText,
  RotateCcw,
  Scan,
  Send,
  Server,
  ShieldCheck,
  SquareTerminal,
  ToggleLeft,
  X,
  type LucideIcon,
} from 'lucide-react'
import {
  filename,
  owner,
  pointName,
  removed,
  usablePoint,
  short,
  time,
  type Branch,
  type Command,
  type Operation,
  type Role,
  type Run,
} from './model'

export type DialogKind =
  | 'checkpoint'
  | 'fork'
  | 'restore'
  | 'mutate'
  | 'effect'
  | 'select'
  | 'move'
  | 'hibernate'
  | 'wake'
  | 'ledger'
  | 'history'
  | 'runs'
  | 'start'
  | 'operation'
  | 'activity'
type Props = {
  run: Run
  active: Branch
  busy: boolean
  submitting: boolean
  role?: Role
  download: (artifact: boolean) => void
  open: (kind: DialogKind, op?: Operation) => void
  send: (cmd: Command) => void
  focus: (b: Branch) => void
}
export const icons: Record<string, LucideIcon> = {
  start: SquareTerminal,
  checkpoint: Diamond,
  fork: GitFork,
  restore: RotateCcw,
  mutate: CodeXml,
  policy: KeyRound,
  approve: ShieldCheck,
  publish: Send,
  reconcile_ci: Scan,
  worker_loss: Server,
  effect: Send,
  select: PackageCheck,
  inspect: Scan,
  move: Server,
  hibernate: Moon,
  wake: Sun,
  destroy: X,
}
export const titles: Record<string, string> = {
  start: 'Run started',
  checkpoint: 'Checkpoint captured',
  fork: 'Branch forked',
  restore: 'Branch restored',
  mutate: 'Patch tested',
  policy: 'Policy updated',
  approve: 'CI revision approved',
  publish: 'CI receipt recorded',
  reconcile_ci: 'CI receipt reconciled',
  worker_loss: 'Simulated recovery',
  effect: 'Report delivered',
  select: 'Result selected',
  inspect: 'State verified',
  move: 'Placement changed',
  hibernate: 'Branch hibernated',
  wake: 'Branch awake',
  destroy: 'Resource removed',
}
export function needsReview(run: Run, op: Operation) {
  if (op.status !== 'review') return false
  if (op.kind === 'effect') return true
  return (
    op.kind === 'publish' &&
    !run.receipts.some((r) => r.effect_key === 'ci/publish') &&
    run.reservations.some((r) => r.operation_id === op.id && r.status === 'sent')
  )
}

export function describe(run: Run, op: Operation) {
  const branch = owner(run, op.result?.branch_id || op.params.branch_id)
  let title = titles[op.kind]
  if (op.kind === 'effect' && op.result?.reused) title = 'Receipt reused'
  if (op.kind === 'policy') title = op.params.allowed ? 'Reports allowed' : 'Reports revoked'
  if (op.status !== 'succeeded')
    title =
      op.kind[0].toUpperCase() +
      op.kind.slice(1).replaceAll('_', ' ') +
      ' · ' +
      (op.status === 'review' ? 'Review required' : op.status)
  return { title, detail: branch || (op.kind === 'policy' ? 'Run policy' : short(op.id)) }
}

export function ActivityList({
  run,
  open,
  all = false,
}: {
  run: Run
  open: Props['open']
  all?: boolean
}) {
  return (
    <div className="events">
      {run.operations
        .slice(all ? 0 : -6)
        .reverse()
        .map((op) => {
          const Icon = icons[op.kind] || Activity
          const { title, detail } = describe(run, op)
          return (
            <Button
              variant="plain"
              className={'event ' + op.status}
              key={op.id}
              onClick={() => open('operation', op)}
            >
              <span className="eventIcon">
                <Icon />
              </span>
              <span>
                <b>{title}</b>
                <small>
                  {detail}
                  {op.kind === 'effect' ? ' · ' + op.params.effect_key : ''}
                </small>
              </span>
              <time>{time(op.created_at)}</time>
            </Button>
          )
        })}
    </div>
  )
}

export function Sidebar({ run, active, open, send, busy, submitting, role }: Props) {
  const manage = !role || role === 'operator'
  const { allowed, version } = run.policy
  const { spent, held, limit } = run.budget
  return (
    <aside>
      <section className="box guards">
        <div className="panelHead">
          <h2>
            <ShieldCheck />
            Run policy
          </h2>
          <span className="muted mono">v{version}</span>
        </div>
        <div className="rules">
          <small className="policyNote">Policy and spend persist across restores.</small>
          <div className="between">
            <span>{run.ci ? 'Allow reports and CI' : 'Allow mock reports'}</span>
            <Button
              variant="plain"
              className="switch"
              role="switch"
              aria-label={run.ci ? 'Allow reports and CI' : 'Allow mock reports'}
              aria-checked={allowed}
              disabled={submitting || !manage}
              onClick={() => send({ kind: 'policy', allowed: !allowed })}
            >
              <i />
            </Button>
          </div>
          <div>
            <div className="between">
              <span>Shared budget</span>
              <b>
                {spent} / {limit} spent
              </b>
            </div>
            <div className="meter">
              {Array.from({ length: limit }, (_, i) => (
                <i key={i} className={i < spent ? 'spent' : i < spent + held ? 'held' : ''} />
              ))}
            </div>
            {!!held && (
              <small className="warn">
                {held} held ·{' '}
                {run.operations.some((o) => needsReview(run, o))
                  ? 'manual review'
                  : 'reconciling delivery'}
              </small>
            )}
          </div>
          <Button
            variant="plain"
            aria-label="Effect receipts"
            className="between receipts"
            onClick={() => open('ledger')}
          >
            <span>
              <ReceiptText />
              Effect receipts
            </span>
            <span>
              {run.receipts.length}
              <ArrowUpRight />
            </span>
          </Button>
          {manage && (
            <Button
              className="outline wide"
              disabled={busy || active.phase !== 'running' || removed(run, active.machine_id)}
              onClick={() => open('effect')}
            >
              <Send />
              Send mock report
            </Button>
          )}
        </div>
      </section>
      <section className="box feed">
        <div className="panelHead">
          <h2>
            <Activity />
            Activity
          </h2>
          <Button variant="link" className="link" onClick={() => open('activity')}>
            View all <ArrowRight />
          </Button>
        </div>
        <ActivityList run={run} open={open} />
      </section>
    </aside>
  )
}

export function Inspector({ run, active: b, open, send, busy, focus, role }: Props) {
  const fee = run.task === 'fee'
  const readOnly = role === 'read'
  const [compact, setCompact] = useState(matchMedia('(max-width: 700px)').matches)
  useEffect(() => {
    const media = matchMedia('(max-width: 700px)')
    const change = () => setCompact(media.matches)
    media.addEventListener('change', change)
    return () => media.removeEventListener('change', change)
  }, [])
  const visible = compact ? [b] : run.branches
  const [tab, setTab] = useState('Tests')
  const [failedOnly, filter] = useState(false)
  const s = b.state,
    off = removed(run, b.machine_id)
  const asleep = b.phase === 'hibernated'
  const available = !off && b.phase === 'running'
  const wake = run.operations.findLast(
    (op) =>
      op.kind === 'wake' && op.status === 'succeeded' && op.result?.machine_id === b.machine_id,
  )
  const cps = run.checkpoints.some((c) => usablePoint(run, c))
  const tabs: [string, LucideIcon][] = [
    ['Tests', ListChecks],
    ['Patch', Braces],
    ['Machine', Server],
  ]
  return (
    <section className="box inspector">
      <div className="inspectorHeader">
        <div className="branchTitle">
          <h2>
            <GitBranch />
            {b.name}
          </h2>
          <Badge className="chip">Gen {b.generation}</Badge>
        </div>
        {!readOnly && (
          <div className="toolbar">
            <Button
              className="outline"
              disabled={busy || !available}
              onClick={() => open('checkpoint')}
            >
              <Diamond />
              Checkpoint
            </Button>
            <Button className="outline" disabled={busy || !cps} onClick={() => open('fork')}>
              <GitFork />
              Fork
            </Button>
            <Button className="outline" disabled={busy || !cps} onClick={() => open('restore')}>
              <History />
              Restore
            </Button>
            <Button
              variant="default"
              className="dark"
              disabled={busy || !available}
              onClick={() => open('mutate')}
            >
              <CodeXml />
              Apply patch
            </Button>
          </div>
        )}
      </div>
      {!off && !available && (
        <div className="sleepInfo" role="status">
          <div>
            <b>{asleep ? 'Hibernated' : busy ? 'Checking placement' : 'Placement needs review'}</b>
            <small>
              {asleep
                ? (readOnly
                    ? 'Showing the last tests at progress '
                    : 'Showing the last tests. Wake this machine to continue at progress ') +
                  s.progress +
                  '.'
                : 'Branch actions are locked until the machine is verified. Check activity for details.'}
            </small>
          </div>
          {asleep && !readOnly && (
            <Button variant="default" className="dark" disabled={busy} onClick={() => open('wake')}>
              <Sun /> Wake branch
            </Button>
          )}
        </div>
      )}
      <SectionTabs
        label="Branch inspection"
        value={tab}
        onChange={setTab}
        items={tabs.map(([name, Icon]) => ({
          id: name,
          label: (
            <>
              <Icon />
              {name}
              {name === 'Tests' && (
                <span className={'testCount ' + (s.passed === s.total ? 'pass' : '')}>
                  {s.passed}/{s.total}
                </span>
              )}
            </>
          ),
        }))}
        extra={
          tab === 'Tests' ? (
            <Button
              variant="plain"
              className="filter"
              onClick={() => filter(!failedOnly)}
              aria-pressed={failedOnly}
            >
              <ToggleLeft />
              {failedOnly ? 'Show all' : 'Failures only'}
            </Button>
          ) : null
        }
      >
        {tab === 'Tests' ? (
          <div className="scroll">
            <Table className={fee ? 'feeTests' : undefined}>
              <TableHeader>
                <TableRow>
                  <TableHead>{fee ? 'Minutes' : 'Test input'}</TableHead>
                  <TableHead>Expected</TableHead>
                  {visible.map((a) => (
                    <TableHead key={a.id} className={a === b ? 'current' : ''}>
                      <Button variant="plain" onClick={() => focus(a)}>
                        {a.name}
                      </Button>
                    </TableHead>
                  ))}
                </TableRow>
              </TableHeader>
              <TableBody>
                {s.tests.map((t, i) =>
                  failedOnly &&
                  (compact
                    ? b.state.tests[i].passed
                    : run.branches.every((a) => a.state.tests[i].passed)) ? null : (
                    <TableRow
                      key={t.name}
                      className={fee && t.input === '0..1440' ? 'rangeTest' : undefined}
                    >
                      <TableCell>
                        <Hint label={t.name}>
                          <code aria-label={t.name}>{t.input}</code>
                        </Hint>
                      </TableCell>
                      <TableCell>
                        {fee && t.input === '0..1440'
                          ? t.expected.toLocaleString('en') + ' cases'
                          : t.expected}
                      </TableCell>
                      {visible.map((a) => {
                        const { passed, actual } = a.state.tests[i]
                        return (
                          <TableCell key={a.id} className={a === b ? 'current' : ''}>
                            <span className={passed ? 'pass' : 'fail'}>
                              <span className="sr">{passed ? 'Passed' : 'Failed'}</span>
                              {passed ? <CircleCheck /> : <CircleX />}
                              {fee && t.input === '0..1440' && passed
                                ? actual.toLocaleString('en') + ' passed'
                                : actual}
                            </span>
                          </TableCell>
                        )
                      })}
                    </TableRow>
                  ),
                )}
              </TableBody>
            </Table>
            {failedOnly &&
              (compact
                ? s.passed === s.total
                : run.branches.every((a) => a.state.passed === a.state.total)) && (
                <EmptyState compact icon={<CircleCheck />} title="All tests pass." />
              )}
          </div>
        ) : tab === 'Patch' ? (
          <div className="code">
            <div className="between">
              <span>
                {filename(run.task)} · {s.diff ? 'Changes from baseline' : 'Original source'}
              </span>
              <code>{s.sha256.slice(0, 10)}</code>
            </div>
            <pre>
              {(s.diff || s.source)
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
          </div>
        ) : (
          <div className="machine">
            <dl>
              {Object.entries({
                'Machine ID': b.machine_id,
                Worker: off
                  ? 'Removed'
                  : (b.worker_id ?? (asleep ? 'No worker assigned' : 'Unconfirmed')),
                State: off
                  ? 'Removed · last observation'
                  : run.provider === 'emulator'
                    ? 'Simulated'
                    : 'Native observation',
                Phase: off ? 'Removed' : b.phase,
                'Memory marker': s.marker,
                Progress: s.progress,
                'File SHA-256': s.sha256,
                'Restored or forked from': b.checkpoint_id
                  ? pointName(run, b.checkpoint_id)
                  : 'Cold start',
              }).map(([k, v]) => (
                <div key={k}>
                  <dt>{k}</dt>
                  <dd>{v}</dd>
                </div>
              ))}
            </dl>
            {wake && available && (
              <div className="sleepInfo">
                <div>
                  <b>Last wake · Same machine verified</b>
                  <small>{policyObservation(wake.result)}</small>
                </div>
                <Button variant="link" className="link" onClick={() => open('operation', wake)}>
                  Wake evidence
                </Button>
              </div>
            )}
            {!readOnly && (
              <div className="toolbar">
                {available && (
                  <Button className="outline" disabled={busy} onClick={() => open('hibernate')}>
                    <Moon /> Hibernate
                  </Button>
                )}
                <Button
                  className="outline"
                  disabled={busy || !available}
                  onClick={() => send({ kind: 'inspect' })}
                >
                  <Scan />
                  Verify state
                </Button>
                {!run.single_server && role !== 'agent' && (
                  <Button
                    className="outline"
                    disabled={busy || !available}
                    onClick={() => open('move')}
                  >
                    <Server />
                    Move worker
                  </Button>
                )}
              </div>
            )}
          </div>
        )}
      </SectionTabs>
      <div className="foot">
        <FlaskConical />
        {fee
          ? 'Fees in cents · Tested every whole minute from 0 to 1,440'
          : 'Python tests · results in milliseconds'}
      </div>
    </section>
  )
}

export function Result({ run, open, busy, role, download }: Props) {
  if (run.selected && role)
    return (
      <Button variant="default" className="dark" onClick={() => download(true)}>
        <Download />
        Download result
      </Button>
    )
  return run.selected ? (
    <Button asChild variant="default">
      <a className="dark button" href={'/api/runs/' + run.id + '/artifact'} download>
        <Download />
        Download result
      </a>
    </Button>
  ) : role && role !== 'operator' ? null : (
    <Button variant="default" className="dark" onClick={() => open('select')} disabled={busy}>
      <FileCheck2 />
      Select result
    </Button>
  )
}

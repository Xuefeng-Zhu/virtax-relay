import { ExecutionDetails, type Execution } from './ExecutionDetails'
import { Trail } from './components/ui/breadcrumb'
import { Spinner } from './components/ui/spinner'
import { Loading } from './components/ui/skeleton'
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
import { Input } from './components/ui/input'
import { Button } from './components/ui/button'
import { CheckTable, CheckMark, ErrorState } from './ui'
import { useState, useEffect, useRef } from 'react'
import {
  Check,
  CircleCheck,
  CircleX,
  Clock3,
  FileCode2,
  GitFork,
  GitPullRequest,
  ArrowDownToLine,
  ArrowRight,
  Layers3,
  Server,
  Sparkles,
  ShieldCheck,
  GitBranch,
} from 'lucide-react'
import './live-factory.css'

type Branch = 'A' | 'B'
type CheckRow = { input: string; expected: unknown; after: unknown; passed: boolean; group: string }
type Candidate = {
  sha256: string
  diff: string
  passed: boolean
  checks: CheckRow[]
  agent: { version: string; elapsed_ms: number; usage: { total_tokens: number } }
}
type State = {
  execution?: Execution
  spec: {
    repo: string
    revision: string
    model: string
    requests: Record<Branch, string>
    examples: { input: string; expected: number }[]
  }
  stage: string
  digest: string
  run_id: string
  candidates: Partial<Record<Branch, Candidate>>
  events: { kind: string; branch?: string; at_ms: number }[]
  progress: { kind: string; label: string; elapsed_ms?: number; point?: string }[]
  selected?: { branch: Branch; sha256: string }
  terminated: boolean
  report?: {
    point: string
    proof: {
      branches: { name: string; marker: string; sha256: string; seq: number }[]
      marker: string
    }
    branches: { name: Branch; attempts: Candidate[] }[]
  }
}
const lanes: Branch[] = ['A', 'B']
const stages = ['Specification', 'Vibe patches', 'Point & restore', 'Acceptance', 'PR draft']
const index: Record<string, number> = {
  review: 0,
  approved: 0,
  generating: 1,
  prepared: 1,
  running: 2,
  tested: 3,
  blocked: 3,
  selected: 4,
}
const fmt = (v: unknown) => (v == null ? 'No match' : String(v))
const count = (c: Candidate) => c.checks.filter((x) => x.passed).length + '/' + c.checks.length
function headers() {
  return {
    Authorization: 'Bearer ' + sessionStorage.getItem('relay.operator'),
    'Content-Type': 'application/json',
  }
}
async function fetchService(url: string, body?: object) {
  const r = await fetch(url, {
    headers: headers(),
    ...(body ? { method: 'POST', body: JSON.stringify(body) } : {}),
  })
  if (!r.ok)
    throw Error(
      (await r.json()).detail || 'Could not confirm this operation. Check the run before retrying.',
    )
  return r
}
function Diff({ candidate: c }: { candidate: Candidate }) {
  return (
    <div className="lf-diff">
      {c.diff
        .split('\n')
        .filter((line) => /^[+-](?![+-])/.test(line))
        .map((line, i) => (
          <pre key={i} className={line.startsWith('+') ? 'add' : 'del'}>
            {line}
          </pre>
        ))}
    </div>
  )
}
function Spec({ s }: { s: State }) {
  return (
    <>
      <section>
        <h2>
          <FileCode2 />
          Change request
        </h2>
        <p className="lf-request">
          Support fortnights in the duration parser. Keep existing units and formatting intact.
        </p>
        <div className="lf-brief">
          <strong>A</strong>
          <span>{s.spec.requests.A}</span>
        </div>
        <div className="lf-brief">
          <strong>B</strong>
          <span>
            Same brief, plus the shorthand <code>ftn</code>.
          </span>
        </div>
        <p className="lf-hint">
          The agent sees each brief separately. Both patches must satisfy the same tests.
        </p>
      </section>
      <section>
        <h2>
          <ShieldCheck />
          Acceptance examples
        </h2>
        <Table>
          <TableHeader>
            <TableRow>
              <TableHead>Input</TableHead>
              <TableHead>Expected milliseconds</TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {s.spec.examples.map((row) => (
              <TableRow key={row.input}>
                <TableCell>
                  <code>{row.input}</code>
                </TableCell>
                <TableCell>{row.expected.toLocaleString('en-US')}</TableCell>
              </TableRow>
            ))}
          </TableBody>
        </Table>
      </section>
    </>
  )
}

function Patches({ s }: { s: State }) {
  return (
    <>
      {lanes.map((name) => {
        const c = s.candidates[name]
        const sent = s.events.some((x) => x.kind === 'reserved' && x.branch === name)
        return (
          <section key={name}>
            <div className="lf-row">
              <h2>
                <GitBranch />
                Patch {name}
              </h2>
              {c ? (
                <code>{c.sha256.slice(0, 12)}</code>
              ) : sent && s.stage === 'generating' ? (
                <span className="lf-active">
                  <Spinner />
                  Vibe is writing index.js
                </span>
              ) : (
                <span>{sent ? 'Unconfirmed' : 'Queued'}</span>
              )}
            </div>
            {c ? (
              <>
                <Diff candidate={c} />
                <div className="lf-row lf-hint">
                  <span>
                    Vibe {c.agent.version} · {(c.agent.elapsed_ms / 1000).toFixed(1)} s ·{' '}
                    {c.agent.usage.total_tokens.toLocaleString('en-US')} tokens
                  </span>
                  <b className={c.passed ? 'lf-ok' : 'lf-no'}>Local checks {count(c)}</b>
                </div>
              </>
            ) : (
              <p className="lf-hint">{s.spec.requests[name]}</p>
            )}
          </section>
        )
      })}
    </>
  )
}

function Point({ s }: { s: State }) {
  const proof = s.report?.proof
  const point = s.report?.point || s.progress.find((x) => x.point)?.point
  const steps = [
    ['capture', 'Capture Point'],
    ['hibernate', 'Hibernate A'],
    ['fork', 'Restore B'],
    ['wake', 'Wake A'],
    ['disk_only_restart', 'Cold boot'],
  ]
  return (
    <>
      <section className="lf-graph">
        <div className="lf-row">
          <h2>
            <GitFork />
            Virtax Point
          </h2>
          <code>{point || 'Single worker · local storage'}</code>
        </div>
        <div className="lf-steps">
          {steps.map(([step, title]) => {
            const e = s.progress.find((x) => x.kind === step)
            return (
              <div key={step} className={e ? 'filled' : ''}>
                <i>{e && <Check />}</i>
                <b>{title}</b>
                <span>{e?.elapsed_ms != null ? e.elapsed_ms.toFixed(1) + ' ms' : 'Waiting'}</span>
              </div>
            )
          })}
        </div>
        <p>
          Host timings to SDK phase confirmation. The cold control starts from a separate copy of
          the same frozen disk.
        </p>
      </section>
      {proof ? (
        <section>
          <div className="lf-row">
            <h2>
              <ShieldCheck />
              Process continuity
            </h2>
            <span className="lf-ok">Fresh challenges verified</span>
          </div>
          <p className="lf-hint">
            Before capture, a Python worker committed to a random value kept in memory. Only A and B
            returned that value.
          </p>
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead>Workspace</TableHead>
                <TableHead>Memory marker</TableHead>
                <TableHead>File SHA-256</TableHead>
                <TableHead>Edits</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {proof.branches.map((b, i) => (
                <TableRow key={b.name}>
                  <TableCell>{['A · wake', 'B · restore', 'Disk only'][i]}</TableCell>
                  <TableCell>
                    <code className={b.marker === proof.marker ? 'lf-ok' : ''}>
                      {b.marker.slice(0, 12)}
                    </code>
                  </TableCell>
                  <TableCell>
                    <code>{b.sha256.slice(0, 12)}</code>
                  </TableCell>
                  <TableCell>{b.seq}</TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </section>
      ) : (
        <section>
          <h2>
            <Server />
            Worker activity
          </h2>
          {s.progress.length === 0 && (
            <p className="lf-hint">Waiting for the private worker to claim this run.</p>
          )}
          {s.progress.slice(-5).map((x, i) => (
            <div className="lf-log" key={i}>
              <Check />
              {x.label}
            </div>
          ))}
        </section>
      )}
    </>
  )
}

function Acceptance({
  s,
  choose,
  busy,
}: {
  s: State
  choose: (name: Branch) => void
  busy: boolean
}) {
  const [all, toggle] = useState(false)
  const [a, b] = s.report!.branches.map((x) => x.attempts[0])
  return (
    <>
      <section>
        <div className="lf-row">
          <h2>
            <ShieldCheck />
            Independent Node tests
          </h2>
          <Button className="outline" onClick={() => toggle(!all)}>
            {all ? 'Show examples' : 'Show all checks'}
          </Button>
        </div>
        <p className="lf-hint">
          Tested on the AWS host using the files read back from each VM. Rechecked on the local
          controller.
        </p>
        <CheckTable
          label="Independent Node tests"
          headers={['Input', 'Expected', 'Branch A', 'Branch B']}
          highlight={[a, b].flatMap((candidate, i) => (candidate.passed ? [i + 2] : []))}
          rows={a.checks.flatMap((r, i) =>
            all || r.group === 'Requested'
              ? [
                  {
                    key: String(i),
                    cells: [
                      r.input,
                      fmt(r.expected),
                      ...[r, b.checks[i]].map((x) =>
                        x &&
                        x.input === r.input &&
                        x.group === r.group &&
                        x.expected === r.expected ? (
                          <CheckMark passed={x.passed} label={fmt(x.after)} />
                        ) : (
                          'Unavailable'
                        ),
                      ),
                    ],
                  },
                ]
              : [],
          )}
        />
      </section>
      <section className="lf-choices">
        {[a, b].map((c, i) => (
          <div key={i}>
            <h2>
              {c.passed ? <CircleCheck className="lf-ok" /> : <CircleX className="lf-no" />}Branch{' '}
              {lanes[i]} · {count(c)}
            </h2>
            <code>{c.sha256.slice(0, 12)}</code>
            {s.selected ? (
              <b>
                {s.selected.branch === lanes[i] ? 'Selected' : c.passed ? 'Unselected' : 'Blocked'}
              </b>
            ) : (
              <Button
                variant={c.passed ? 'default' : 'outline'}
                disabled={busy || !c.passed}
                onClick={() => choose(lanes[i])}
              >
                {c.passed ? 'Select branch ' + lanes[i] : 'Blocked'}
              </Button>
            )}
          </div>
        ))}
      </section>
    </>
  )
}

function Draft({ s }: { s: State }) {
  const c = s.candidates[s.selected!.branch]!
  return (
    <>
      <section>
        <div className="lf-row">
          <h2>
            <GitPullRequest />
            Parse fortnight durations in vercel/ms
          </h2>
          <span className="lf-ok">
            Branch {s.selected!.branch} · {count(c)}
          </span>
        </div>
        <p className="lf-hint">
          Base <code>{s.spec.revision.slice(0, 12)}</code> · Selected file{' '}
          <code>{c.sha256.slice(0, 12)}</code>
        </p>
        <Diff candidate={c} />
        <p className="lf-hint">Local review package only. No pull request was opened.</p>
      </section>
      <section>
        <h2>
          <Layers3 />
          Included in relay-pr.zip
        </h2>
        {[
          ['PR.md', 'Proposed change and test summary'],
          ['change.patch', 'Patch against the pinned revision'],
          ['index.js', 'Selected source file'],
          ['evidence.json', 'Both patches, checks and SDK events'],
          ['license.md', 'Upstream license'],
        ].map(([n, t]) => (
          <div className="lf-row lf-file" key={n}>
            <code>{n}</code>
            {t}
          </div>
        ))}
      </section>
    </>
  )
}

export default function LiveFactory() {
  const [s, set] = useState<State>(),
    [error, warn] = useState(''),
    [busy, lock] = useState(false),
    [tab, see] = useState<number>(),
    [consent, agree] = useState(false),
    [downloaded, saved] = useState(false)
  const epoch = useRef(0)
  const [login, signin] = useState(!sessionStorage.getItem('relay.operator'))
  useEffect(() => {
    if (login) return
    let stopped = false,
      t: number
    async function poll() {
      const n = epoch.current
      try {
        const next = await (await fetchService('/api/live')).json()
        if (!stopped && n === epoch.current) set(next)
      } catch (e) {
        if (!stopped) {
          warn(String(e))
          return
        }
      }
      if (!stopped) t = window.setTimeout(poll, 500)
    }
    poll()
    return () => {
      stopped = true
      clearTimeout(t)
    }
  }, [login])
  if (login)
    return (
      <main className="wrap">
        <form
          className="box signIn"
          onSubmit={(e) => {
            e.preventDefault()
            sessionStorage.setItem(
              'relay.operator',
              String(new FormData(e.currentTarget).get('key')).trim(),
            )
            signin(false)
          }}
        >
          <h1>Private task</h1>
          <label>
            Local operator session
            <Input type="password" autoComplete="off" name="key" required />
          </label>
          <Button type="submit" variant="default" className="dark">
            Open Software Factory
          </Button>
        </form>
      </main>
    )
  if (!s)
    return (
      <main className="wrap lf">
        {error ? (
          <ErrorState
            page
            title="Could not open task."
            description={error}
            action={
              <Button
                className="outline"
                onClick={() => {
                  sessionStorage.removeItem('relay.operator')
                  location.reload()
                }}
              >
                Sign in again
              </Button>
            }
          />
        ) : (
          <Loading>Opening task…</Loading>
        )}
      </main>
    )
  const stage = s.stage,
    active = index[stage] ?? (s.events.some((e) => e.kind === 'dispatch') ? 2 : 1),
    view = tab ?? active
  const act = async (action: string, branch?: Branch) => {
    if (busy) return
    lock(true)
    warn('')
    epoch.current++
    try {
      if (action === 'download') {
        const blob = await (await fetchService('/api/live/draft')).blob()
        const link = document.createElement('a')
        link.href = URL.createObjectURL(blob)
        link.download = 'relay-pr.zip'
        link.click()
        setTimeout(() => URL.revokeObjectURL(link.href), 5000)
        saved(true)
      } else {
        const response = await fetchService('/api/live', {
          action,
          run_id: s.run_id,
          digest: s.digest,
          branch,
          sha256: branch ? s.candidates[branch]?.sha256 : undefined,
        })
        const next = await response.json()
        epoch.current++
        set(next)
        see(action === 'dispatch' ? 2 : undefined)
        agree(false)
      }
    } catch (e) {
      warn(String(e))
    } finally {
      lock(false)
    }
  }
  const cta: Record<string, string[]> = {
    review: ['approve', 'Approve specification'],
    approved: ['generate', 'Generate two patches'],
    prepared: ['dispatch', 'Run on AWS'],
    selected: ['download', 'Download PR draft'],
  }
  const event = s.progress.at(-1)
  const msg: Record<string, string> = {
    review: 'Review required',
    approved: 'Approved',
    generating: 'Writing patches',
    prepared: 'Two patches ready',
    running: 'Running',
    tested: 'Ready for review',
    blocked: 'Checks failed',
    selected: 'Draft ready',
    held: 'On hold',
  }
  const waiting = ['generating', 'running'].includes(stage)
  return (
    <div className="lf">
      <header>
        <div className="wrap lf-row">
          <div className="lf-logo">
            <img src="/symbol.svg" alt="" />
            Relay<span>Software Factory</span>
          </div>
          <div className="lf-session">
            <ShieldCheck />
            Private operator
          </div>
        </div>
      </header>
      <main className="wrap">
        <Trail
          className="lf-path"
          items={[
            {
              label: (
                <>
                  <GitBranch />
                  {s.spec.repo}
                </>
              ),
            },
            { label: <code>{s.spec.revision.slice(0, 9)}</code> },
            { label: 'Tasks' },
          ]}
        />
        <div className="lf-row lf-title">
          <h1>Parse fortnight durations</h1>
          <Badge variant={waiting ? 'info' : statusTone(stage)} role="status" className="lf-status">
            {waiting ? <Spinner /> : <Clock3 />}
            {msg[stage]}
          </Badge>
        </div>
        <ExecutionDetails execution={s.execution} />
        <div className="lf-tabs">
          {stages.map((title, i) => (
            <Button
              variant="plain"
              key={i}
              disabled={i > active}
              aria-current={view === i ? 'step' : undefined}
              onClick={() => see(i)}
            >
              <span>{active > i ? <Check /> : i + 1}</span>
              {title}
            </Button>
          ))}
        </div>
        {error && (
          <ErrorState
            compact
            title={error}
            action={
              <Button variant="plain" onClick={() => location.reload()}>
                Refresh
              </Button>
            }
          />
        )}
        <div className="lf-grid">
          <div className="lf-body">
            {view === 0 ? (
              <Spec s={s} />
            ) : view === 1 ? (
              <Patches s={s} />
            ) : view === 2 ? (
              <Point s={s} />
            ) : view === 3 ? (
              <Acceptance s={s} busy={busy} choose={(b) => act('select', b)} />
            ) : (
              <Draft s={s} />
            )}
          </div>
          <aside>
            <section>
              <h2>
                <Sparkles />
                Run details
              </h2>
              <dl>
                {[
                  ['Repository', s.spec.repo],
                  ['Revision', s.spec.revision.slice(0, 12)],
                  ['Run', s.run_id.slice(0, 12)],
                  ['Spec SHA', s.digest.slice(0, 12)],
                  ['Model', 'Mistral 5 Flash'],
                  ['Vibe calls', s.events.filter((e) => e.kind === 'generated').length + ' of 2'],
                ].map(([k, v]) => (
                  <div className="lf-row" key={k}>
                    <dt>{k}</dt>
                    <dd>{v}</dd>
                  </div>
                ))}
              </dl>
              <h2>
                <Server />
                Compute
              </h2>
              <p>AWS · us-east-1 · c7i.xlarge</p>
              <p className="lf-hint">
                {s.terminated
                  ? 'Terminated · cleanup verified'
                  : (event?.label ??
                    (stage === 'running'
                      ? 'Waiting for private worker'
                      : 'One temporary host · not started'))}
              </p>
              {view !== active ? (
                <Button variant="default" className="dark" onClick={() => see(undefined)}>
                  Go to {stages[active]}
                  <ArrowRight />
                </Button>
              ) : (
                <>
                  {stage === 'review' && (
                    <label>
                      <Input
                        type="checkbox"
                        checked={consent}
                        onChange={(e) => agree(e.target.checked)}
                      />
                      I approve these checks and two Vibe calls on public code.
                    </label>
                  )}
                  {stage === 'approved' && (
                    <p className="lf-hint">
                      Vibe runs on the controller. Only the pinned public parser and task briefs go
                      to the model.
                    </p>
                  )}
                  {stage === 'prepared' && (
                    <label>
                      <Input
                        type="checkbox"
                        checked={consent}
                        onChange={(e) => agree(e.target.checked)}
                      />
                      Allow one native run on this host. AWS charges apply.
                    </label>
                  )}
                  {stage === 'held' && (
                    <p className="lf-no">Unconfirmed outcome. No automatic retry.</p>
                  )}
                  {stage === 'tested' && (
                    <p className="lf-hint">
                      Select a passing branch to prepare the local PR draft.
                    </p>
                  )}
                  {cta[stage] && (
                    <Button
                      variant="default"
                      className="dark"
                      disabled={busy || (['review', 'prepared'].includes(stage) && !consent)}
                      onClick={() => act(cta[stage][0])}
                    >
                      {busy ? (
                        <Spinner />
                      ) : stage === 'selected' ? (
                        <ArrowDownToLine />
                      ) : (
                        <ArrowRight />
                      )}
                      {cta[stage][1]}
                    </Button>
                  )}
                  {downloaded && (
                    <p className="lf-ok">
                      <Check />
                      Exported relay-pr.zip
                    </p>
                  )}
                </>
              )}
            </section>
            <div className="lf-note">
              <ShieldCheck />
              No GitHub writes. No model credentials inside a VM or Point.
            </div>
          </aside>
        </div>
      </main>
    </div>
  )
}

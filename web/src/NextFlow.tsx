import { placement } from './TaskCompute'
import { useEffect, useRef, useState, type ReactNode } from 'react'
import {
  ArrowRight,
  Check,
  Circle,
  CircleAlert,
  GitBranch,
  ScanLine,
  ShieldCheck,
} from 'lucide-react'
import { Button } from './components/ui/button'
import { Spinner } from './components/ui/spinner'
import { Badge } from './components/ui/badge'
import { Input } from './components/ui/input'
import { Trail } from './components/ui/breadcrumb'
import { AgentBinding, type AgentPair } from './AgentBinding'
import { NativeSelect, NativeSelectOption } from './components/ui/native-select'
import { Textarea } from './components/ui/textarea'
import './nextFlow.css'
import {
  BriefPlan,
  checksFor,
  matchesReview,
  type Assessment,
  type Draft,
  DraftPreview,
} from './BriefTask'
import type { ReviewProps } from './FormTask'
import type { Version } from './Workstream'
import './shopRun.css'

type Source = { repo: string; revision: string; next: string; root: string; editable: string[] }
type Project = Omit<Source, 'editable'> & {
  source_ref: string
  paths: string[]
  files: number
  license: string
}
export type NextOffer = { available: boolean; projects: Project[] }
type CreateProps = {
  offer: NextOffer
  currentPair?: AgentPair
  pools: readonly { id: string; generation: number; name: string; status: string }[]
  link: () => void
  onText: () => void
  busy: boolean
  api: <T>(url: string, method?: string, body?: unknown, key?: string) => Promise<T>
}
type RunProps = Pick<
  ReviewProps,
  'v' | 'owner' | 'grant' | 'busy' | 'ready' | 'error' | 'id' | 'history' | 'download'
> & { profile?: string; conflict: ReactNode; action: (op: string, extra?: object, permit?: string) => void }
const steps = [
  [
    'baseline',
    'Build the original app',
    'Compile the pinned source in the assigned environment with a locked Next.js toolchain.',
  ],
  [
    'explore',
    'Explore in Chrome',
    'QA picks inputs and actions, observes the page, then decides what to try next.',
  ],
  [
    'diagnose',
    'Define the regression',
    'Require a reproducible failure and a working behavior to preserve.',
  ],
  ['repair', 'Propose a fix', 'The coding agent receives the finding and allowed source files.'],
  [
    'guard',
    'Inspect the edit',
    'Check the exact change and its syntax. Allow one correction if rejected.',
  ],
  ['rebuild', 'Rebuild from scratch', 'Compile the changed app in a new workspace.'],
  [
    'retest',
    'Repeat the journey',
    'Replay the same actions in a clean browser. QA assesses the new observations.',
  ],
  [
    'verify',
    'Check the evidence',
    'Recompute the assertions and verify the patch, screenshots and call history.',
  ],
]
const actorSteps: Record<string, string> = {
  explore1: 'QA is choosing a first interaction.',
  explore2: 'QA is adapting to the first observations.',
  replan1: 'QA is reviewing the changed controls before continuing the first interaction.',
  replan2: 'QA is planning the remaining steps from the current page.',
  diagnose: 'QA is writing the business checks.',
  rediagnose: 'QA is revisiting its checks against the same recorded steps.',
  code: 'The coding agent is preparing a change.',
  correct: 'The coding agent is correcting a rejected edit.',
  judge: 'QA is reviewing the rebuilt app.',
}
type Event = Version['events'][number] & { tag?: string; reason?: string }
function Schedule({ v }: { v?: Version }) {
  const events = (v?.events ?? []) as Event[]
  const tags = events.filter((e) => e.kind === 'flow_phase')
  const last = events.at(-1)
  const held = v?.stage === 'held'
  const finished = !!v?.report
  const retried = events.some((e) => e.tag === 'correct')
  const timeline = steps.flatMap((s) =>
    s[0] === 'guard' && retried
      ? [
          s,
          [
            'recheck',
            'Check the correction',
            'Test the new proposal against the same constraints.',
          ],
        ]
      : [s],
  )
  if (events.some((e) => e.tag === 'retry')) {
    const second = steps
      .slice(3, -1)
      .flatMap((row) => [
        row,
        ...(row[0] === 'guard' && events.some((e) => e.tag === 'correct2')
          ? [['recheck', 'Check the correction', 'Validate the updated proposal.']]
          : []),
      ])
    timeline.splice(
      -1,
      0,
      [
        'retry',
        'Send missing behavior back to coding',
        'Preserve the first attempt. Retry once using the failed checks and QA feedback.',
      ],
      ...second.map(([tag, label, msg]) => [tag + '2', label + ' · attempt 2', msg]),
    )
  }
  const calls = events.filter((e) => e.kind === 'flow_result')
  return (
    <section className="srTrack">
      <header>
        <h2>{v?.run_id ? 'Run activity' : 'Execution plan'}</h2>
        <span>{calls.length} CLI responses</span>
      </header>
      <ol>
        {timeline.map(([tag, label, msg]) => {
          const event = tags.find((e) => e.tag === tag)
          const current = !!event && event === tags.at(-1) && !finished
          const live = current && last?.kind === 'flow_intent'
          return (
            <li
              key={tag}
              data-current={current || undefined}
              data-complete={(!!event && !current) || undefined}
            >
              {current ? (
                held ? (
                  <CircleAlert />
                ) : (
                  <Spinner />
                )
              ) : event && retried && tag === 'guard' ? (
                <CircleAlert style={{ color: 'var(--accent, #b84e1d)' }} />
              ) : event ? (
                <Check />
              ) : (
                <Circle />
              )}
              <div>
                <strong>{tag === 'guard' && retried ? 'First proposal rejected' : label}</strong>
                <p>
                  {live
                    ? (actorSteps[last?.tag ?? ''] ??
                      actorSteps[last?.tag?.replace(/2$/, '') ?? ''])
                    : tag === 'guard' && retried
                      ? 'The unchecked proposal never reached the app.'
                      : msg}
                </p>
              </div>
              {event && <time dateTime={event.at}>{new Date(event.at).toLocaleTimeString()}</time>}
            </li>
          )
        })}
      </ol>
    </section>
  )
}
function Context({
  src,
  pair,
  pool,
  planned,
}: {
  src: Source
  pair?: AgentPair
  pool: string
  planned?: boolean
}) {
  return (
    <aside className="srContext">
      <h2>Run scope</h2>
      <dl>
        <dt>Source</dt>
        <dd>
          <a
            href={'https://github.com/' + src.repo + '/tree/' + src.revision}
            target="_blank"
            rel="noreferrer"
          >
            {src.repo}
          </a>
        </dd>
        <dt>Revision</dt>
        <dd>
          <GitBranch size={14} /> <code>{src.revision.slice(0, 12)}</code>
        </dd>
        <dt>Workspace</dt>
        <dd>{pool}</dd>
        <dt>Allowed change</dt>
        <dd>
          <details>
            <summary>One file from {src.editable.length} allowed</summary>
            {src.editable.map((p) => (
              <div key={p}>
                <code>{p}</code>
              </div>
            ))}
          </details>
        </dd>
        <dt>Limits</dt>
        <dd>
          {planned
            ? '2 attempts · up to 9 run calls including one optional QA replan, plus 1 plan call'
            : '1 patch · up to 6 CLI calls'}
        </dd>
      </dl>
      <details>
        <summary>Agent identities</summary>
        <AgentBinding pair={pair} pinned />
      </details>
      <p>
        The brief, public code and browser observations go to the assigned CLIs. Builds use a
        normalized Next.js runtime and system fonts. A run cannot publish changes.
      </p>
    </aside>
  )
}
export function NextCreate({ offer, currentPair, pools, link, busy, api, onText }: CreateProps) {
  const linked = pools.find((p) => p.id === 'linux' && p.status.toLowerCase() !== 'unlinked')
  const pool = linked?.status.toLowerCase() === 'ready' ? linked : undefined
  const [working, setWorking] = useState(false),
    [error, setError] = useState('')
  const [ref, setRef] = useState(offer.projects[0]?.source_ref)
  const project = offer.projects.find((p) => p.source_ref === ref)
  const [text, setText] = useState('')
  const brief = text.trim().replace(/\s+/g, ' ')
  const valid = brief.length >= 16 && brief.length <= 600
  const keys = useRef(new Map<string, string>())
  const create = async () => {
    if (!project || !valid) return
    const fingerprint = JSON.stringify([pool?.generation, ref, brief])
    if (!pool || working || busy || !offer.available) return
    setWorking(true)
    setError('')
    try {
      const key = keys.current.get(fingerprint) ?? 'relay.ui1:atlas:owner:' + crypto.randomUUID()
      keys.current.set(fingerprint, key)
      const saved = await api<{ id: string }>(
        '/api/workstreams',
        'POST',
        {
          blueprint: 'github_app',
          field_id: 'publicNext',
          brief,
          source_ref: ref,
          pool_id: 'linux',
          pool_generation: pool.generation,
          examples: [],
          repair: false,
        },
        key,
      )
      location.hash = '/tasks/' + saved.id
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Task creation could not be confirmed.')
    } finally {
      setWorking(false)
    }
  }
  return (
    <section className="gfPage srPage">
      <Trail items={[{ label: 'Projects', href: '#/projects' }, { label: 'New GitHub task' }]} />
      <div className="gfHead">
        <div>
          <h1>New GitHub task</h1>
          <p>Choose a reviewed Next.js project and describe a behavior a user can verify.</p>
        </div>
      </div>
      <div className="nfBrief">
        <div>
          <label htmlFor="nf-repo">Public repository</label>
          <NativeSelect
            id="nf-repo"
            value={ref}
            disabled={working}
            onChange={(e) => {
              setRef(e.target.value)
              setText('')
              setError('')
            }}
          >
            {offer.projects.map((p) => (
              <NativeSelectOption key={p.source_ref} value={p.source_ref}>
                {p.repo} · {p.revision.slice(0, 8)}
              </NativeSelectOption>
            ))}
          </NativeSelect>
          {project && (
            <p>
              {project.license} · Next.js {project.next} · {project.files} source files ·{' '}
              {project.root || 'Repository root'}
            </p>
          )}
        </div>
        <div>
          <label htmlFor="nf-brief">Expected behavior</label>
          <Textarea
            id="nf-brief"
            aria-describedby="nf-brief-hint"
            placeholder="Describe the interaction, what should change and what should stay the same."
            rows={4}
            value={text}
            maxLength={600}
            disabled={working}
            onChange={(e) => {
              setText(e.target.value)
              setError('')
            }}
          />
          <p id="nf-brief-hint">
            Public inputs only. No personal data, credentials or links. {brief.length} / 600 · min
            16
          </p>
        </div>
      </div>
      <div className="srDecision">
        <div>
          <strong>
            {!offer.available
              ? 'One-use authorization unavailable'
              : pool
                ? 'Compute ready · Atlas Linux'
                : linked
                  ? 'Reconnect Atlas Linux'
                  : 'Connect Atlas Linux'}
          </strong>
          <p>
            {!offer.available
              ? 'This launcher allows one run. Open Tasks to check an existing run.'
              : pool
                ? 'Creating this task makes no agent calls. Review the exact plan before starting.'
                : linked
                  ? 'Compute is ' +
                    linked.status +
                    '. Reconnect in Compute, then return here to review the new grant.'
                  : 'Choose Atlas Linux to reserve local scheduling capacity. The pool is simulated. Chrome and the agent sessions are real.'}
          </p>
        </div>
        {pool ? (
          <Button
            variant="default"
            disabled={working || busy || !offer.available || !project || !valid}
            onClick={create}
          >
            Create task
            <ArrowRight />
          </Button>
        ) : linked ? (
          <Button variant="default" asChild>
            <a href="#/compute">Manage connection</a>
          </Button>
        ) : (
          <Button variant="default" disabled={busy || !offer.available} onClick={link}>
            Connect compute
          </Button>
        )}
      </div>
      {error && (
        <p role="alert" className="gfError">
          {error}
        </p>
      )}
      <div className="srLayout">
        <Schedule />
        {project && (
          <Context
            src={{ ...project, editable: project.paths }}
            pair={currentPair}
            pool={
              pool ? pool.name + ' · generation ' + pool.generation : 'Local allocation required'
            }
          />
        )}
      </div>
      <Button variant="link" onClick={onText}>
        Open the standard catalog
      </Button>
    </section>
  )
}
export function NextRun({
  profile,
  v,
  owner,
  grant,
  ready,
  busy,
  error,
  conflict,
  id,
  history,
  action,
  download,
}: RunProps) {
  const permit = useRef<HTMLInputElement>(null)
  const [entered, setEntered] = useState(false)
  const src = v.snapshot as unknown as Source
  const waiting = v.stage === 'approved'
  const held = v.stage === 'held'
  const lastStep = (v.events as Event[]).filter((e) => e.tag).at(-1)
  const statusDetail =
    v.plan_state === 'held'
      ? 'Plan generation did not produce a verified response.'
      : lastStep?.kind === 'flow_intent'
        ? 'No confirmed response for ' + lastStep.tag + '.'
        : lastStep?.tag
          ? 'Stopped at ' + lastStep.tag + '.'
          : ''
  const blocked = busy || !owner || !grant
  const log = (
    <>
      <Schedule v={v} />
      {history}
    </>
  )
  if (v.report)
    return (
      <NextReview
        {...{ v, owner, grant, ready, busy, error, conflict, id, action, download }}
        history={log}
      />
    )
  if (v.field_id === 'nextTask' && (v.stage === 'review' || waiting))
    return (
      <BriefPlan
        profile={profile}
        {...{ v, id, owner, action, history }}
        disabled={blocked}
        context={
          <Context
            planned
            src={src}
            pair={v.agents}
            pool={v.target?placement(v.target):'Atlas Linux · simulated · generation ' + v.pool_generation}
          />
        }
        notices={
          <>
            {conflict}
            {error && (
              <p role="alert" className="gfError">
                {error}
              </p>
            )}
            {!grant && <p role="alert">Original grant unavailable. Check Compute.</p>}
          </>
        }
      />
    )
  const label = held
    ? 'Manual review'
    : v.stage === 'review'
      ? 'Plan review'
      : waiting
        ? 'Approved · Not started'
        : v.stage === 'queued'
          ? 'Queued'
          : v.stage === 'running'
            ? 'In progress'
            : 'Unavailable'
  return (
    <section className="gfPage srPage">
      <Trail
        items={[
          { label: 'Tasks', href: '#/tasks' },
          { label: src.repo },
          { label: 'Plan v' + v.number },
        ]}
      />
      <div className="gfHead">
        <div>
          <h1>{src.repo}</h1>
          <Badge variant={held ? 'danger' : 'info'}>{label}</Badge>
          <p>{v.brief}</p>
        </div>
      </div>
      {conflict}
      {error && (
        <p role="alert" className="gfError">
          {error}
        </p>
      )}
      <div className="srDecision" aria-live="polite">
        <div>
          <strong>
            {held
              ? 'Stopped before approval'
              : waiting
                ? 'Authorize one unattended run'
                : v.stage === 'review'
                  ? 'Review this plan'
                  : v.run_id
                    ? 'Relay is handling the run'
                    : 'Check this task'}
          </strong>
          <p>
            {held
              ? statusDetail +
                ' No automatic retry. Inspect the last recorded step before deciding what to do.'
              : !owner
                ? 'Only the workspace owner can decide.'
                : !grant
                  ? 'The original compute grant is unavailable.'
                  : waiting
                    ? 'Enter the one-time code from the private launcher. You can close this tab after starting.'
                    : v.stage === 'review'
                      ? 'Approve this requirement, revision, file scope and agent budget. Starting is a separate decision.'
                      : 'You can return from Tasks. No patch will be approved automatically.'}
          </p>
          {v.run_id && <code>{v.run_id}</code>}
        </div>
        {v.stage === 'review' && (
          <Button variant="default" disabled={blocked} onClick={() => action('approve')}>
            <ShieldCheck />
            Approve plan
          </Button>
        )}
        {waiting && owner && (
          <form
            onSubmit={(e) => {
              e.preventDefault()
              if (blocked || !entered || !permit.current) return
              const code = permit.current.value.trim()
              permit.current.value = ''
              setEntered(false)
              action('run', {}, code)
            }}
          >
            <Input
              ref={permit}
              aria-label="One-time approval code"
              type="password"
              autoComplete="off"
              placeholder="One-time approval code"
              maxLength={96}
              onChange={(e) => setEntered(e.target.value.trim().length >= 32)}
            />
            <Button variant="default" type="submit" disabled={blocked || !entered}>
              <ScanLine />
              Start unattended run
            </Button>
          </form>
        )}
      </div>
      <div className="srLayout">
        <Schedule v={v} />
        <Context
          planned={v.field_id === 'nextTask'}
          src={src}
          pair={v.agents}
          pool={v.target?placement(v.target):'Atlas Linux · generation ' + v.pool_generation}
        />
      </div>
      <details>
        <summary>Execution history</summary>
        {history}
      </details>
    </section>
  )
}

type Observation = {
  seq: number
  text: string
  sha256: string
  path: string
  png: string
  action: { op: string; id?: number; value?: string }
  controls: { id: number; name: string; kind: string; context?: string; value?: string; options?: { value: string; label: string }[] }[]
}
type Assertion = { area?: string; anchor?: boolean; frame: number; input: string; expected: string; actual: string; passed: boolean }
type Result = { checks: Assertion[]; passed: boolean; diff: string; sha256: string }
type Evidence = {
  before: Observation[]
  after: Observation[]
  issue: { finding: string; impact: string; criteria?: { frame: number; covers?: number[]; area?: string }[] }
  draft?: Draft
  prior?: { attempt: Result; verdict: { finding: string }; after: Observation[] }
  verdict: { assessment?: Assessment[]; pass: boolean; finding: string; frames: number[] }
  path: string
  branches: { attempts: Result[] }[]
  builds: { elapsed_ms: number }[]
  turns: Record<
    string,
    { role: string; raw: string; meta: { model: string; elapsed_ms: number; cost_usd: number } }
  >
}
export function scopedReady(criteria: Evidence['issue']['criteria'], original: Assertion[], patch: Assertion[]) {
  return !!criteria?.length && criteria.length === original.length && criteria.length === patch.length &&
    criteria.every((c, i) => !!c.area && Array.isArray(c.covers) &&
      [original[i], patch[i]].every((row) =>
        row?.area === c.area && row.frame === c.frame && !!row.actual?.trim() &&
        row.anchor === !c.covers?.length && (!row.anchor || row.passed)))
}

export function instruction(frames: Observation[], i: number) {
  const f = frames[i],
    a = f.action
  const c = frames[i - 1]?.controls.find((item) => item.id === a.id)
  if (a.op === 'select' && c?.kind === 'select') {
    const suffix = c.options?.map((o) => o.label).join('')
    const name = suffix && c.name.endsWith(suffix) ? c.name.slice(0, -suffix.length).trim() : c.name
    const option = c.options?.find((o) => o.value === a.value)
    return [name || 'Select', option?.label || a.value].filter(Boolean).join(' → ')
  }
  const label =
    c?.context && c.context.length < 65 && (!c.name || c.name === String(c.value))
      ? c.context
      : c?.name
  return [a.op, label || c?.kind, a.value].filter(Boolean).join(' · ')
}
export function changedLines(lines: string, comparedWith: string) {
  const split = (s: string) =>
    s
      .split(/\r?\n/)
      .map((x) => x.trim())
      .filter(Boolean)
  const remaining = split(comparedWith)
  return split(lines).filter((line) => {
    const i = remaining.indexOf(line)
    if (i < 0) return true
    remaining.splice(i, 1)
    return false
  })
}
function visibleChange(current: Observation, other: Observation) {
  const lines = changedLines(current.text, other.text)
  return lines.length ? (
    <ul>
      {lines.slice(0, 4).map((s, i) => (
        <li key={i}>{s}</li>
      ))}
      {lines.length > 4 && <li>+{lines.length - 4} more lines in the screenshot</li>}
    </ul>
  ) : (
    <p>No distinct text on this side.</p>
  )
}

function exploration(raw: string) {
  try {
    const answer = JSON.parse(raw.trim().replace(/^```(?:json)?\s*|\s*```$/gi, ''))
    if (typeof answer.reason === 'string' && Array.isArray(answer.actions))
      return { reason: answer.reason, count: answer.actions.length }
  } catch {
    /* The report may predate the structured format. */
  }
  return null
}
function NextReview({
  v,
  owner,
  grant,
  busy,
  error,
  history,
  conflict,
  action,
  ready,
  download,
}: RunProps) {
  const src = v.snapshot as unknown as Source
  const report = v.report as unknown as Evidence
  const choices = ['explore1', 'replan1', 'explore2', 'replan2'].flatMap((tag) => {
    const choice = report.turns[tag] && exploration(report.turns[tag].raw)
    return choice ? [{ ...choice, tag }] : []
  })
  const [base, patch] = report.branches.map((br) => br.attempts[br.attempts.length - 1])
  const initialStep = base.checks.find((c) => !c.passed)?.frame ?? 0
  const [index, setIndex] = useState(initialStep)
  const original = report.before[index],
    rebuilt = report.after[index]
  const jump = (frame: number) => {
    setIndex(frame)
    requestAnimationFrame(() => {
      const target = document.getElementById('nf-evidence')
      target?.focus({ preventScroll: true })
      target?.scrollIntoView({ block: 'start' })
    })
  }
  const [verified, setVerified] = useState('')
  const [broken, setBroken] = useState(false)
  const scope = checksFor(v)
  const assessment = report.verdict.assessment
  const prior = report.prior
  const key = [
    ...(prior?.after ?? []).map((f) => f.sha256),
    patch.sha256,
    ...report.before.map((f) => f.sha256),
    ...report.after.map((f) => f.sha256),
  ].join('/')
  useEffect(() => {
    let ignore = false
    setBroken(false)
    Promise.all(
      [...report.before, ...report.after, ...(prior?.after ?? [])].map(async (f) => {
        const raw = Uint8Array.from(atob(f.png), (s) => s.charCodeAt(0))
        const hash = Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256', raw)), (v) =>
          v.toString(16).padStart(2, '0'),
        ).join('')
        if (hash !== f.sha256) throw Error()
      }),
    )
      .then(() => {
        if (!ignore) setVerified(key)
      })
      .catch(() => {
        if (!ignore) setBroken(true)
      })
    return () => {
      ignore = true
    }
  }, [key])
  const approved = v.stage === 'selected' && v.selection?.sha256 === patch.sha256
  const scoped = v.design?.protocol === 'scoped-v3'
  const consistent = !scoped || (v.effective_scope && scopedReady(report.issue.criteria, base.checks, patch.checks))
  const disputed = scoped && (report.verdict.pass !== patch.checks.every((c) => c.passed) ||
    patch.checks.some((c) => c.anchor && !c.passed) || assessment?.some((a) => a.status === 'untested'))
  const valid =
    !!consistent && !disputed &&
    (v.field_id !== 'nextTask' || matchesReview(report, src, patch.sha256, scope)) &&
    patch.passed &&
    report.verdict.pass &&
    patch.checks.length > 1 &&
    patch.checks.every((c) => c.passed) &&
    !broken &&
    key === verified
  const reviewable = valid && v.stage === 'tested'
  return (
    <section className="gfPage srPage nfReview">
      <Trail
        items={[
          { label: 'Tasks', href: '#/tasks' },
          { label: src.repo },
          { label: 'Review v' + v.number },
        ]}
      />
      <div className="gfHead">
        <div>
          <h1>
            {approved
              ? 'Approved for export'
              : v.stage === 'tested'
                ? 'Review the fix'
                : 'Verification blocked'}
          </h1>
          <Badge>
            {src.repo} · {src.revision.slice(0, 9)}
          </Badge>
          <p>{v.effective_scope?.goal || v.brief}</p>
          {v.effective_scope && v.decision != null && <p className="nfChoice"><strong>Decision</strong> {v.design?.plan.question?.options[v.decision].answer}</p>}
        </div>
      </div>
      {disputed && <p className="gfError" role="alert">Evidence needs review. QA and the browser did not confirm the same outcome. Approval is blocked. No further repair was requested.</p>}
      <div className="nfMoment">
        <strong>
          Step {index} · {instruction(report.before, index)}
        </strong>
        <span>{original.path} · Text unique to each screenshot</span>
      </div>
      <div className="nfFind" aria-live="polite">
        <div>
          <h2>Original behavior</h2>
          <small>
            {base.checks.filter((c) => c.passed).length} / {base.checks.length} checks passed ·{' '}
            {report.before.length - 1} browser actions
          </small>
          {visibleChange(original, rebuilt)}
        </div>
        <div data-pass={patch.passed}>
          <h2>QA on the rebuilt app</h2>
          <small>
            {patch.checks.filter((c) => c.passed).length} / {patch.checks.length} checks passed ·{' '}
            {report.after.length - 1} browser actions
          </small>
          {visibleChange(rebuilt, original)}
        </div>
      </div>
      <div className="nfScope">
        <button className="btLink" onClick={() => jump(index)}>
          Compare step {index} in Chrome
        </button>
        <details>
          <summary>QA interpretation · limited to this journey</summary>
          <p>
            Agent notes can include inferences. Review the recorded steps and screenshots before
            approving.
          </p>
          <p>{report.issue.finding}</p>
          <p>{report.verdict.finding}</p>
        </details>
      </div>
      {v.field_id === 'nextTask' && (
        <section className="btCoverage">
          <h2>Approved requirements · v{v.number}</h2>
          {scope.map((check, i) => {
            const row = assessment?.find((a) => a.id === i + 1)
            return (
              <button
                key={i}
                disabled={!row || !report.after[row.frame]}
                onClick={() => row && jump(row.frame)}
              >
                <span>
                  {check}
                  <small>
                    {row && report.after[row.frame]
                      ? 'Step ' + row.frame + ' · ' + instruction(report.after, row.frame)
                      : 'No observation available'}
                  </small>
                </span>
                <Badge
                  variant={
                    row?.status === 'pass'
                      ? 'positive'
                      : row?.status === 'fail'
                        ? 'danger'
                        : 'warning'
                  }
                >
                  {row?.status ?? 'untested'}
                  {row ? ' · step ' + row.frame : ''}
                </Badge>
              </button>
            )
          })}
          <p>
            Not tested ·{' '}
            {(v.effective_scope?.out_of_scope ?? [
              ...(v.design?.plan.out_of_scope ?? []),
              ...(v.design?.plan.checks
                .filter((_, i) => v.excluded?.includes(i))
                .map((t) => 'Deferred: ' + t) ?? []),
            ]).join(' · ')}{' '}
            · upstream build and test scripts
          </p>
          {prior && (
            <details>
              <summary>First patch failed · see QA feedback and original attempt</summary>
              <p>{prior.verdict.finding}</p>
              {prior.attempt.checks
                .filter((c) => !c.passed)
                .map((c, i) => (
                  <p key={i}>
                    {c.input} · {c.actual}
                  </p>
                ))}
              <pre>{prior.attempt.diff}</pre>
              {prior.after.map((f) => (
                <a
                  download={'first-' + f.seq + '.png'}
                  href={'data:image/png;base64,' + f.png}
                  key={f.seq}
                >
                  {' '}
                  Step {f.seq}{' '}
                </a>
              ))}
            </details>
          )}
        </section>
      )}
      <details className="nfTrace">
        <summary>How QA explored the app</summary>
        <p>
          QA chose actions from visible controls and text. The rebuilt app was checked with the same
          inputs in a new browser context.
        </p>
        {choices.map(
          (choice, i) =>
            choice && (
              <div key={i}>
                <strong>
                  {choice.tag.startsWith('replan')
                    ? 'QA replanned the remaining steps'
                    : choice.tag === 'explore1'
                      ? 'First interaction'
                      : 'Follow-up after observing the page'}{' '}
                  · {choice.count} proposed
                </strong>
                <p>{choice.reason}</p>
              </div>
            ),
        )}
        <p>
          {report.before.length - 1} actions executed.
          {choices.some((c) => c.tag.startsWith('replan')) &&
            ' QA discarded the unexecuted steps before continuing.'}
        </p>
        {report.turns.rediagnose && (
          <p>
            <b>QA revised its checks.</b> The first set could not establish a regression and a
            passing control. QA used the same browser evidence without repeating the actions.
          </p>
        )}
        <ol>
          {report.before.slice(1).map((f, i) => (
            <li key={i}>{instruction(report.before, f.seq)}</li>
          ))}
        </ol>
      </details>
      <section>
        <h2>Business checks</h2>
        <p>Choose a check to compare the same moment in Chrome.</p>
        <div className={scoped ? "nfChecks nfScoped" : "nfChecks"}>
          <div className="nfLabels">
            <span>Expected</span>
            <span>Original</span>
            <span>Patch</span>
          </div>
          {patch.checks.map((row, i) => (
            <button key={i} aria-pressed={row.frame === index} onClick={() => jump(row.frame)}>
              <span>
                {row.area && <small className="nfScope">{row.area} · {row.anchor ? 'Regression check' : 'Requirement ' + report.issue.criteria?.[i]?.covers?.join(', ')}</small>}
                {row.input}
                <small>
                  {row.expected} · step {row.frame}
                </small>
              </span>
              {[base.checks[i], row].map((item, j) => (
                <span key={j} data-pass={item.passed}>
                  <b className="nfSide">{j ? 'Patch' : 'Original'}</b>
                  {item.passed ? 'Pass' : 'Fail'}
                  {item.area && <small>{item.actual.startsWith(item.area + ': ') ? item.actual.slice(item.area.length + 2) : item.actual}</small>}
                </span>
              ))}
            </button>
          ))}
        </div>
      </section>
      <section>
        <div className="nfStep">
          <h2 id="nf-evidence" tabIndex={-1} style={{ scrollMarginTop: 84 }}>
            Browser evidence
          </h2>
          <NativeSelect
            aria-label="Browser step"
            value={index}
            onChange={(e) => setIndex(Number(e.target.value))}
          >
            {report.before.map((f, i) => (
              <NativeSelectOption key={i} value={i}>
                {i} · {instruction(report.before, i)}
              </NativeSelectOption>
            ))}
          </NativeSelect>
        </div>
        <p className="nfAction">
          {report.before
            .slice(1, index + 1)
            .map((f, i) => instruction(report.before, i + 1))
            .join(' → ') || 'Initial page'}
        </p>
        <div className="nfFrames">
          {[report.before, report.after].map((frames, j) => (
            <div key={j}>
              <strong>{j ? 'B · Rebuilt' : 'A · Original'}</strong>
              <a
                href={'data:image/png;base64,' + frames[index].png}
                download={(j ? 'after' : 'before') + '-' + index + '.png'}
              >
                <img
                  onError={() => setBroken(true)}
                  alt={'Download ' + (j ? 'after' : 'before') + ' screenshot at step ' + index}
                  src={'data:image/png;base64,' + frames[index].png}
                />
              </a>
              <details>
                <summary>Visible text and digest</summary>
                <pre>{frames[index].text}</pre>
                <code>{frames[index].sha256}</code>
              </details>
            </div>
          ))}
        </div>
      </section>
      <section>
        <h2>Proposed change</h2>
        <p>
          <code>{report.path}</code> · {patch.sha256.slice(0, 12)}
        </p>
        <pre className="nfDiff">
          {patch.diff.split('\n').map((line, i) => (
            <span key={i} data-add={line.startsWith('+')} data-del={line.startsWith('-')}>
              {line + '\n'}
            </span>
          ))}
        </pre>
      </section>
      {v.field_id === 'nextTask' && !valid && !broken && key === verified && (
        <p role="alert" className="gfError">
          Approval is locked. Review failed or untested requirements and check that every
          observation matches this exact change.
        </p>
      )}
      {valid && report.draft && <DraftPreview draft={report.draft} />}
      {conflict}
      {error && (
        <p className="gfError" role="alert">
          {error}
        </p>
      )}
      <div className="srDecision">
        <div>
          <strong>
            {approved
              ? 'Local draft ready'
              : broken
                ? 'Screenshot verification failed'
                : !valid
                  ? 'Verification required'
                  : !owner
                    ? 'Workspace owner required'
                    : !grant
                      ? 'Restore the original compute grant'
                      : 'Approve this exact file?'}
          </strong>
          <p>Approval unlocks a local PR draft. Nothing is pushed to GitHub.</p>
        </div>
        {approved ? (
          <Button variant="default" disabled={!ready || busy} onClick={download}>
            Download PR draft
          </Button>
        ) : (
          <Button
            variant="default"
            disabled={!reviewable || busy || !owner || !grant}
            onClick={() => action('select', { branch: 'B', sha256: patch.sha256 })}
          >
            Approve patch for export
          </Button>
        )}
      </div>
      <details>
        <summary>Execution history · {Object.keys(report.turns).length} CLI calls</summary>
        <p>
          {v.target?.kind==='virtax'?'Virtax guest builds':'Local Next.js builds'} ·{' '}
          {report.builds.map((b) => (b.elapsed_ms / 1000).toFixed(1) + 's').join(' → ')} · Simulated scheduling slot
        </p>
        <div className="srLayout">
          <div>{history}</div>
          <Context
            planned={v.field_id === 'nextTask'}
            src={src}
            pair={v.agents}
            pool={v.target?placement(v.target):'Atlas Linux · generation ' + v.pool_generation}
          />
        </div>
      </details>
    </section>
  )
}

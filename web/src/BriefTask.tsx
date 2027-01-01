import { sameTarget, placement, type TargetPin, type TargetOffer } from './TaskCompute'
import { useState, useRef, type ReactNode } from 'react'
import { ArrowRight, GitBranch, GitPullRequest, ShieldCheck } from 'lucide-react'
import { Button } from './components/ui/button'
import { Spinner } from './components/ui/spinner'
import { Input } from './components/ui/input'
import { Textarea } from './components/ui/textarea'
import { Trail } from './components/ui/breadcrumb'
import { Badge } from './components/ui/badge'
import { NativeSelect, NativeSelectOption } from './components/ui/native-select'
import { AgentBinding, type AgentPair } from './AgentBinding'
import type { Version } from './Workstream'
import {PolicyPicker,fields,type Picked} from './FactoryPolicy'
import './briefTask.css'

type Question = {
  ask: string
  options: { answer: string; check: string; tradeoff: string; goal?: string; replaces?: number[] }[]
  recommend: number
}
type Plan = { goal: string; checks: string[]; out_of_scope: string[]; question: Question | null }
type Scope = Pick<Plan, 'goal' | 'checks' | 'out_of_scope'> & { replaced: number[] }
export interface BriefFields {
  target?: TargetPin
  design?: { plan: Plan; protocol?: string } | null
  scope_choices?: (Scope | { error: string })[]
  effective_scope?: Scope | null
  plan_state?: 'pending' | 'held' | 'ready'
  decision?: number | null
  excluded?: number[]
  unsupported_checks?: number[]
  amendment?: string
}
export type BriefOffer = { target?: TargetOffer; started: boolean; available: boolean }
type Repo = { repo: string; default_branch: string; branches: string[] }
type Pin = {
  repo: string
  branch: string
  revision: string
  next: string
  paths: string[]
  files: number
  source_ref: string
  root: string
}
type Props = {
  profile?: string
  offer: BriefOffer
  currentPair?: AgentPair
  pools: readonly { id: string; generation: number; status: string }[]
  link: () => void
  onText: () => void
  busy: boolean
  api: <T>(url: string, method: string, body: unknown, key: string, permit?: string) => Promise<T>
}
function key() {
  return 'relay.ui1:atlas:owner:' + crypto.randomUUID()
}
export function githubInput(value: string) {
  const repo = value.trim().replace(/\/$/, '')
  const tree = repo.match(/^https:\/\/github\.com\/([\w.-]+\/[\w.-]+)\/tree\/(.+)$/i)
  if (!tree) return { repo }
  const branch = tree[2]
  if (!/^[\w./-]+$/.test(branch) || branch.includes('..'))
    throw Error('Use the repository or branch URL without extra parameters.')
  return { repo: tree[1], branch }
}

export function compatibilityMessage(reason: string) {
  if (reason.startsWith('expected exactly one app/page'))
    return 'Choose one Next.js entry under the app root or src folder. Use app/page or pages/index with a .tsx, .jsx or .js extension.'
  if (reason.startsWith('mixed routers'))
    return 'Choose a single App Router or Pages Router project. This build cannot combine both.'
  if (reason.includes('requires exactly one sibling layout'))
    return 'App Router needs one layout.tsx, layout.jsx or layout.js beside its entry page.'
  if (reason.includes('server data hooks') || reason.includes('pages/api'))
    return 'This project requires server-side code. Choose a static frontend without API routes or server data hooks.'
  if (reason === 'suspicious file name')
    return 'Inspection stopped. The archive contains a restricted filename, such as local environment, package registry or credential configuration. Choose a different reviewed revision.'
  if (reason === 'missing package-lock.json')
    return 'A package-lock.json beside package.json is required. Choose a branch with a committed npm lockfile.'
  if (reason === 'missing app/page.tsx')
    return 'No Next.js App Router page was found. Choose a project with app/page.tsx or src/app/page.tsx.'
  return reason
}
function normalized(value: string) {
  return value.trim().replace(/\s+/g, ' ')
}
function spec(brief: string, ref: string, generation: number) {
  return {
    blueprint: 'github_app',
    field_id: 'nextTask',
    brief,
    source_ref: ref,
    pool_id: 'linux',
    pool_generation: generation,
    examples: [],
    repair: true,
  }
}
// Only for the owner in the creating tab. A reload requires the same terminal code.
let session: { task: string; code: string } | undefined
export function clearBriefSession() {
  session = undefined
}

export function BriefCreate({ profile, offer, currentPair, pools, link, onText, busy, api }: Props) {
  const [pick,choose]=useState<Picked>({})
  const [launch] = useState(offer.target?.pin ?? undefined)
  const current = sameTarget(launch,offer.target)
  const native = launch?.kind === 'virtax'
  const pool = pools.find((p) => p.id === 'linux' && p.status.toLowerCase() !== 'unlinked')
  const ready = pool?.status.toLowerCase() === 'ready'
  const [repo, setRepo] = useState(''),
    [branch, setBranch] = useState(''),
    [text, setText] = useState('')
  const [directory, setDirectory] = useState<Repo>(),
    [pin, setPin] = useState<Pin>()
  const [consent, setConsent] = useState(false),
    [error, setError] = useState(''),
    [progress, setProgress] = useState('')
  const permit = useRef<HTMLInputElement>(null),
    [entered, setEntered] = useState(false)
  const request = useRef({ fingerprint: '', key: '' })
  const brief = normalized(text)
  const locked = busy || !!progress
  const valid = current && (!native || pick.rule?.mode === "browser") && entered && consent && brief.length >= 16 && brief.length <= 500
  function reset() {
    choose({})
    setPin(undefined)
    setConsent(false)
    setEntered(false)
    setError('')
  }
  async function perform(stage: 'inspect' | 'check' | 'create') {
    if (!current || locked || !offer.available || offer.started) return
    setError('')
    try {
      if (stage === 'inspect') {
        setProgress('Reading public branches…')
        const input = githubInput(repo)
        const found = await api<Repo>(
          '/api/next/repository',
          'POST',
          { repo: input.repo, consent: true },
          key(),
        )
        if (input.branch && !found.branches.includes(input.branch))
          throw Error(
            'That exact branch was not returned by GitHub. Check the name or paste the repository URL to select a listed branch.',
          )
        setDirectory(found)
        setBranch(input.branch || found.default_branch)
      } else if (stage === 'check' && directory) {
        setProgress('Checking license and build requirements…')
        const checked = await api<Pin>(
          '/api/next/inspect',
          'POST',
          { repo: directory.repo, branch, consent: true },
          key(),
        )
        setPin(checked)
      } else if (stage === 'create' && pin && pool && ready && valid && permit.current) {
        setProgress('QA is reading the approved excerpts and preparing your plan…')
        if (!pick.issue && new URLSearchParams(location.hash.split('?')[1]).has('issue'))
          throw new Error('Import an issue from the approved repository before saving a task from an issue.')
        if (!pick.rule && new URLSearchParams(location.hash.split('?')[1]).has('factory'))
          throw new Error('Choose a valid version before saving this blueprint task.')
        const body = {...spec(brief, pin.source_ref, pool.generation),...fields(pick),target:launch}
        const fingerprint = JSON.stringify(body)
        if (request.current.fingerprint !== fingerprint)
          request.current = { fingerprint, key: key() }
        const code = permit.current.value.trim()
        const saved = await api<{ id: string }>(
          '/api/workstreams',
          'POST',
          body,
          request.current.key,
          code,
        )
        session = { task: saved.id, code }
        setTimeout(() => {
          if (session?.task === saved.id) clearBriefSession()
        }, 1800000)
        location.hash = '/tasks/' + saved.id
      }
    } catch (e) {
      setError(
        e instanceof Error
          ? stage === 'check'
            ? compatibilityMessage(e.message)
            : e.message
          : 'Unable to confirm the operation. Check Tasks before trying again.',
      )
    } finally {
      setProgress('')
    }
  }
  return (
    <section className="gfPage srPage bt">
      <Trail items={[{ label: 'Projects', href: '#/projects' }, { label: 'New GitHub task' }]} />
      <div className="gfHead">
        <div>
          <h1>New GitHub task</h1>
          <p>
            Describe the change. Relay will ask about any important trade-off before you approve a
            run.
          </p>
        </div>
      </div>
      {(!offer.available || offer.started) && !progress ? (
        <div className="srDecision">
          <div>
            <strong>
              {offer.started ? 'This session is assigned to one task' : 'Session expired'}
            </strong>
            <p>Use a fresh private launcher for another task.</p>
          </div>
          <Button asChild>
            <a href="#/tasks">Review tasks</a>
          </Button>
        </div>
      ) : !current ? (
        <div className="srDecision" role="alert">
          <div><strong>Compute confirmation required</strong>
          <p>The original pool is unavailable or its grant changed. Review the current binding and start a new task.</p></div>
          <Button asChild><a href="#/compute">Review compute</a></Button>
        </div>
      ) : !ready ? (
        <div className="srDecision">
          <div>
            <strong>{pool ? 'Reconnect Atlas Linux' : 'Connect Atlas Linux'}</strong>
            <p>
              Atlas Linux supplies a simulated scheduling slot. {native
                ? 'Builds and browser checks use your separately authorized Virtax worker.'
                : 'Builds and Chrome run on this computer.'}
            </p>
          </div>
          {pool ? (
            <Button asChild>
              <a href="#/compute">Manage connection</a>
            </Button>
          ) : (
            <Button variant="default" disabled={busy} onClick={link}>
              Connect compute
            </Button>
          )}
        </div>
      ) : (
        <div className="srLayout">
          <div>
            <form
              onSubmit={(e) => {
                e.preventDefault()
                void perform(pin ? 'create' : directory ? 'check' : 'inspect')
              }}
            >
              <label htmlFor="bt-repo">GitHub repository</label>
              <div className="btRow">
                <Input
                  id="bt-repo"
                  value={repo}
                  disabled={locked}
                  placeholder="https://github.com/owner/repository"
                  autoComplete="off"
                  maxLength={180}
                  onChange={(e) => {
                    setRepo(e.target.value)
                    reset()
                    setDirectory(undefined)
                  }}
                />
                {!directory && (
                  <Button type="submit" variant="default" disabled={!repo.trim() || locked}>
                    Inspect repository
                  </Button>
                )}
              </div>
              <p>
                Paste owner/repo or a GitHub branch URL. Inspection reads public files only and does
                not call an agent.
              </p>
              {directory && (
                <>
                  <label htmlFor="bt-branch">Branch</label>
                  <div className="btRow">
                    <NativeSelect
                      id="bt-branch"
                      value={branch}
                      disabled={locked}
                      onChange={(e) => {
                        setBranch(e.target.value)
                        reset()
                      }}
                    >
                      {directory.branches.map((b) => (
                        <NativeSelectOption key={b} value={b}>
                          {b}
                        </NativeSelectOption>
                      ))}
                    </NativeSelect>
                    {!pin && (
                      <Button type="submit" variant="default" disabled={locked}>
                        Check compatibility
                      </Button>
                    )}
                  </div>
                </>
              )}
              {pin && (
                <>
                  <div className="btPin">
                    <Badge variant="positive">Compatible</Badge>
                    <a
                      target="_blank"
                      rel="noreferrer"
                      href={'https://github.com/' + pin.repo + '/tree/' + pin.revision}
                    >
                      <GitBranch size={14} /> {pin.repo} @ {pin.revision.slice(0, 12)}
                    </a>
                  </div>
                  <details>
                    <summary>
                      {pin.paths.some((p) => /(^|\/)pages\/index\./.test(p))
                        ? 'Pages Router'
                        : 'App Router'}{' '}
                      · MIT · Next.js {pin.next} · {pin.files} source files · one editable file per
                      fix
                    </summary>
                    {pin.paths.map((p) => (
                      <p key={p}>
                        <code>{p}</code>
                      </p>
                    ))}
                  </details>
                  <label htmlFor="bt-request">Expected behavior</label>
                  <p>
                    Describe a user journey and the visible outcome. Include anything that must stay
                    unchanged, even across pages.
                  </p>
                  {profile && <PolicyPicker key={pin.source_ref} profile={profile} pick={pick} source={pin} browser required={native} change={p=>{choose(p);setConsent(false)}} onIssue={issue=>{setText([issue.title,issue.body].filter(Boolean).join(" ").slice(0,500));setConsent(false)}}/>}
                  <Textarea
                    id="bt-request"
                    rows={3}
                    maxLength={500}
                    value={text}
                    disabled={locked}
                    placeholder="What should a user be able to do, and what should they see?"
                    onChange={(e) => setText(e.target.value)}
                  />
                  <p>
                    Public inputs only. Leave out personal data, credentials and URLs.{' '}
                    {brief.length} / 500 · minimum 16
                  </p>
                  {native && <p><strong>{placement(launch)}</strong> · This run uses your compute. Your provider may charge for it. The controller never launches a host.</p>}
                  <label className="btConsent">
                    <input
                      type="checkbox"
                      disabled={locked}
                      checked={consent}
                      onChange={(e) => setConsent(e.target.checked)}
                    />
                    I reviewed this public revision and allow the assigned agents to read the brief,
                    project source and browser observations. {native && 'I authorize this pool for the approved run.'}
                  </label>
                  <label htmlFor="bt-code">One-time approval code</label>
                  <Input
                    id="bt-code"
                    type="password"
                    ref={permit}
                    disabled={locked}
                    maxLength={96}
                    autoComplete="off"
                    onChange={(e) => setEntered(e.target.value.trim().length >= 32)}
                  />
                  <p>
                    From the private launcher. One planning call now. No build or code changes until
                    you approve and start.
                  </p>
                  <Button type="submit" variant="default" disabled={!valid || locked}>
                    Prepare plan <ArrowRight />
                  </Button>
                </>
              )}
              {progress && (
                <p role="status">
                  <Spinner />
                  {progress}
                </p>
              )}
              {error && (
                <p role="alert" className="gfError">
                  {error}
                </p>
              )}
            </form>
          </div>
          <aside className="srContext">
            <h2>What runs here</h2>
            <p>
              Public MIT apps on Next.js 15 or 16. Use App Router or static Pages Router with
              JavaScript or TypeScript.
            </p>
            <p>
              Relay checks the source first. It builds a static app with its own locked dependencies
              and never runs repository scripts.
            </p>
            <details>
              <summary>Check project requirements</summary>
              <ul>
                <li>
                  One npm app with a package-lock.json. Only Next.js, React and React DOM runtime
                  dependencies.
                </li>
                <li>
                  One app/page or pages/index in the project root or src, using .tsx, .jsx or .js.
                  Include a layout for App Router.
                </li>
                <li>
                  Local interactions and static routes only. No sign-in, APIs, remote services or
                  server-side data.
                </li>
                <li>
                  Up to 60 source files and 38,000 bytes of editable code. Each candidate changes
                  one file.
                </li>
              </ul>
            </details>
            <dl>
              <dt>Compute</dt>
              <dd>{placement(launch)}</dd>
              <dt>Verification</dt>
              <dd>{native ? 'Guest Chrome' : 'Local Chrome'} · visible text and order</dd>
              <dt>Output</dt>
              <dd>Local PR draft for your review</dd>
            </dl>
            <details>
              <summary>Assigned CLIs</summary>
              <AgentBinding pair={currentPair} pinned />
            </details>
          </aside>
        </div>
      )}
      <button className="btLink" disabled={locked} onClick={onText}>
        Browse the repository catalog
      </button>
    </section>
  )
}

function replacementIndexes(v: BriefFields, choice?: number | null): number[] {
  if (choice == null || v.design?.protocol !== 'scoped-v3') return []
  return v.design.plan.question?.options[choice]?.replaces?.map((n) => n - 1) ?? []
}

function scopeFor(v: BriefFields, choice: number | null | undefined, note: string | undefined, excluded: number[]) {
  if (v.design?.protocol !== 'scoped-v3' || (v.design.plan.question && choice == null) ||
      (note ?? '') !== (v.amendment ?? '') || JSON.stringify(excluded) !== JSON.stringify(v.excluded ?? [])) return
  return (choice === v.decision && v.effective_scope) || v.scope_choices?.[choice ?? 0]
}

export function checksFor(
  v: BriefFields,
  choice = v.decision,
  note = v.amendment,
  excluded = v.excluded ?? [],
) {
  const p = v.design?.plan
  const scope = scopeFor(v, choice, note, excluded)
  if (scope) return 'error' in scope ? [] : scope.checks
  const replaced = replacementIndexes(v, choice)
  return p
    ? [
        ...p.checks.filter((_, i) => !excluded.includes(i) && !replaced.includes(i)),
        ...(p.question && choice != null ? [p.question.options[choice].check] : []),
        ...(note ? [note] : []),
      ]
    : []
}

export function BriefPlan({
  profile,
  v,
  id,
  owner,
  disabled,
  action,
  context,
  history,
  notices,
}: {
  profile?: string
  v: Version
  id: string
  owner: boolean
  disabled: boolean
  action: (op: string, extra?: object, permit?: string) => void
  context: ReactNode
  history: ReactNode
  notices: ReactNode
}) {
  const [policy, changePolicy] = useState<Picked>({rule: v.factory})
  const plan = v.design?.plan,
    q = plan?.question
  const [choice, choose] = useState(v.decision ?? null),
    [note, setNote] = useState(v.amendment ?? '')
  const [excluded, defer] = useState<number[]>(v.excluded ?? [])
  const replaced = replacementIndexes(v, choice)
  const remaining = (plan?.checks ?? []).filter((_, i) => !replaced.includes(i))
  const out = (plan?.checks ?? []).filter((_, i) => excluded.includes(i) && !replaced.includes(i))
  const tooFew = remaining.length > 0 && out.length === remaining.length
  const unresolved = v.unsupported_checks?.some((i) => !excluded.includes(i) && !replaced.includes(i))
  const preview = scopeFor(v, choice, normalized(note), excluded)
  const conflict = preview && 'error' in preview ? preview.error : undefined
  const picked = choice == null || v.design?.protocol !== 'scoped-v3' ? undefined : q?.options[choice]
  const title = preview && 'goal' in preview ? preview.goal : picked?.goal || picked?.answer || plan?.goal
  const amendment = normalized(note),
    dirty =
      v.factory?.digest !== policy.rule?.digest ||
      JSON.stringify(excluded) !== JSON.stringify(v.excluded ?? []) ||
      choice !== (v.decision ?? null) ||
      amendment !== (v.amendment ?? '')
  const [editing, edit] = useState(false),
    [entered, setEntered] = useState(false)
  const permit = useRef<HTMLInputElement>(null)
  const cached = owner && id === session?.task && !!session.code
  const approved = v.stage === 'approved',
    pending = v.plan_state === 'pending'
  const repo = (v.snapshot as { repo: string }).repo
  const answered =
    (!q || choice != null) && !unresolved && !tooFew && !conflict
  return (
    <section className="gfPage srPage bt">
      <Trail
        items={[
          { label: 'Tasks', href: '#/tasks' },
          { label: repo },
          { label: 'Plan v' + v.number },
        ]}
      />
      <div className="gfHead">
        <div>
          <h1>{title || 'Preparing a plan'}</h1>
          <Badge variant={approved && !dirty ? 'positive' : 'info'}>
            {pending
              ? 'Planning'
              : dirty
                ? 'Unsaved changes'
                : approved
                ? 'Approved · Not started'
                : q && v.decision == null
                  ? 'Answer needed'
                  : 'Plan review'}
          </Badge>
          {picked ? <details className="btRequest"><summary>Original request</summary><p>{v.brief}</p></details> : <p>{v.brief}</p>}
        </div>
      </div>
      {!plan ? (
        <p role="status">
          {pending
            ? 'Waiting for QA. Check Tasks for the saved plan.'
            : 'No plan returned. Inspect the task history.'}
        </p>
      ) : (
        <>
          <div className="srLayout">
            <div>
              {profile && owner && v.factory && (
                <details>
                  <summary>Change blueprint for a new plan version</summary>
                  <fieldset disabled={disabled}>
                    <PolicyPicker profile={profile} pick={policy} change={changePolicy} pinned={v} browser />
                  </fieldset>
                  <p>Save and approve the revised plan before starting. The repository and source stay pinned.</p>
                </details>
              )}
              {q && (
                <fieldset disabled={disabled}>
                  <legend>{q.ask}</legend>
                  {q.options.map((o, i) => (
                    <label key={i} className="btOption" data-checked={choice === i}>
                      <input
                        type="radio"
                        name="decision"
                        checked={choice === i}
                        onChange={() => choose(i)}
                      />
                      <span>
                        {o.answer} {i === q.recommend && <Badge>Recommended</Badge>}
                        <small>{o.tradeoff}</small>
                      </span>
                    </label>
                  ))}
                </fieldset>
              )}
              <h2>Required behavior</h2>
              {conflict && <p className="gfError" role="alert">{conflict}</p>}
              {!conflict && replaced.length > 0 && (
                <p className="btReplacement" role="status">
                  Your decision replaces {replaced.length === 1 ? 'one proposed check' : replaced.length + ' proposed checks'}. Only the requirements below will be tested.
                </p>
              )}
              <ol className="btChecks" aria-live="polite">
                {checksFor(v, choice, amendment, excluded).map((s, i) => (
                  <li key={i}>{s}</li>
                ))}
              </ol>
              {q && choice == null && <p>Choose an answer to add its acceptance check.</p>}
              {unresolved && (
                <p role="alert" className="gfError">
                  The browser cannot perform one or more proposed checks. Edit the criteria to defer
                  unsupported steps, or leave this plan unapproved.
                </p>
              )}
              {tooFew && (
                <p role="alert">Keep at least one original check.</p>
              )}
              <h2>Out of scope</h2>
              <ul>
                {[...plan.out_of_scope, ...out.map((t) => 'Deferred: ' + t)].map((s, i) => (
                  <li key={i}>{s}</li>
                ))}
              </ul>
              {!editing && owner ? (
                <button className="btLink" disabled={disabled} onClick={() => edit(true)}>
                  Edit acceptance criteria
                </button>
              ) : (
                editing && (
                  <>
                    <fieldset disabled={disabled}>
                      <legend>Include in this run</legend>
                      {plan.checks.map((t, i) => replaced.includes(i) ? null : (
                        <label className="btConsent" key={i}>
                          <input
                            type="checkbox"
                            checked={!excluded.includes(i)}
                            onChange={(e) =>
                              defer(
                                e.target.checked
                                  ? excluded.filter((k) => k !== i)
                                  : [...excluded, i].sort((a, b) => a - b),
                              )
                            }
                          />
                          <span>
                            {t}{' '}
                            {v.unsupported_checks?.includes(i) && (
                              <Badge variant="warning">Unsupported</Badge>
                            )}
                          </span>
                        </label>
                      ))}
                    </fieldset>
                    <label htmlFor="bt-amendment">Additional observable requirement</label>
                    <Textarea
                      id="bt-amendment"
                      maxLength={200}
                      value={note}
                      disabled={disabled}
                      onChange={(e) => setNote(e.target.value)}
                    />
                  </>
                )
              )}
            </div>
            {context}
          </div>
          {notices}
          <div className="srDecision">
            <div>
              <strong>
                {dirty
                  ? 'Save your changes'
                  : !answered
                    ? 'One decision left'
                    : approved
                      ? 'Ready to start'
                      : 'Approve plan v' + v.number}
              </strong>
              <p>
                {!owner
                  ? 'Workspace owner required.'
                  : dirty
                    ? 'A new version requires fresh approval.'
                    : approved
                      ? cached
                        ? 'You can close this tab once the run starts.'
                        : 'Re-enter the same launcher code after a reload.'
                      : 'Approval locks the scope and compute grant. Starting is a separate action.'}
              </p>
            </div>
            {dirty ? (
              <Button
                variant="default"
                disabled={disabled || !answered}
                onClick={() =>
                  action('revise', {
                    ...spec(v.brief!, v.source_ref!, v.pool_generation),
                    ...fields(policy),
                    decision: choice,
                    amendment,
                    excluded: excluded.filter((i) => !replaced.includes(i)),
                  })
                }
              >
                Save new version
              </Button>
            ) : approved && owner ? (
              <form
                onSubmit={(e) => {
                  e.preventDefault()
                  const code = cached ? session?.code : permit.current?.value.trim()
                  if (!disabled && answered && code) {
                    clearBriefSession()
                    setEntered(false)
                    if (permit.current) permit.current.value = ''
                    action('run', {}, code)
                  }
                }}
              >
                {!cached && (
                  <Input
                    type="password"
                    aria-label="One-time approval code"
                    autoComplete="off"
                    maxLength={96}
                    placeholder="One-time approval code"
                    ref={permit}
                    onChange={(e) => setEntered(e.target.value.trim().length >= 32)}
                  />
                )}
                <Button
                  type="submit"
                  variant="default"
                  disabled={disabled || !answered || (!entered && !cached)}
                >
                  Start unattended run <ArrowRight />
                </Button>
              </form>
            ) : (
              <Button
                variant="default"
                disabled={disabled || !answered || approved}
                onClick={() => action('approve')}
              >
                <ShieldCheck /> Approve plan
              </Button>
            )}
          </div>
        </>
      )}
      {history}
    </section>
  )
}

export type Draft = {
  title: string
  sha256: string
  base: string
  repo: string
  path: string
  body: string
}
export type Assessment = {
  id: number
  frame: number
  status: 'pass' | 'fail' | 'untested'
  actual: string
}
type ReviewInput = {
  draft?: Draft
  path: string
  before: { png: string }[]
  after: { png: string }[]
  verdict: { assessment?: Assessment[] }
  issue: { criteria?: { frame: number; covers?: number[] }[] }
}
export function matchesReview(
  report: ReviewInput,
  source: { repo: string; revision: string },
  sha: string,
  checks: string[],
) {
  const { draft, after, before, issue } = report
  const rows = report.verdict.assessment
  return (
    !!draft &&
    draft.repo === source.repo &&
    draft.base === source.revision &&
    draft.path === report.path &&
    draft.sha256 === sha &&
    !!draft.body.trim() &&
    before.length === after.length &&
    checks.length > 0 &&
    rows?.length === checks.length &&
    checks.every((_, i) =>
      rows.some(
        (row) =>
          row.id === i + 1 &&
          row.status === 'pass' &&
          row.actual.trim() &&
          Number.isInteger(row.frame) &&
          row.frame > 0 &&
          !!before[row.frame]?.png &&
          !!after[row.frame]?.png &&
          issue.criteria?.some((c) => c.frame === row.frame && c.covers?.includes(row.id)),
      ),
    )
  )
}
export function DraftPreview({ draft }: { draft: Draft }) {
  return (
    <section className="btDraft">
      <h2>
        <GitPullRequest size={18} /> Local PR draft
      </h2>
      <p>{draft.title}</p>
      <details>
        <summary>Preview description and scope</summary>
        <pre>{draft.body}</pre>
        <code>{draft.sha256}</code>
      </details>
    </section>
  )
}

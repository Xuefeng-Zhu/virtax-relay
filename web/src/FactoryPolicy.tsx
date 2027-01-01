import { useEffect, useState, type ReactNode } from 'react'
import {
  ArrowRight,
  Blocks,
  Check,
  ChevronRight,
  GitBranch,
  GitPullRequest,
  RefreshCw,
  ShieldCheck,
} from 'lucide-react'
import { Button } from './components/ui/button'
import { Input } from './components/ui/input'
import { Textarea } from './components/ui/textarea'
import { NativeSelect } from './components/ui/native-select'
import { Trail } from './components/ui/breadcrumb'
import { Loading } from './components/ui/skeleton'
import { EmptyState, ErrorState } from './ui'
import './factoryPolicy.css'

type Ref = { code: string; version: number; digest: string }
type Rule = Ref & {
  name: string
  mode: 'replay' | 'browser'
  pool: string
  repairs: number
  minutes: number
  budget: number
  failure: string
  stages: { name: string; gate: string }[]
}
type Connection = {
  mode: 'simulation' | 'app'
  repo: string
  repo_id: number
  installation: number
  default_branch: string
  revoked: boolean
  epoch: number
  revision: string
}
type Catalog = { blueprints: Rule[]; connection: Connection | null; unavailable: boolean }
type Issue = { title: string; number: number; body: string; issue_id: number }
export type Pinned = {
  factory?: Rule
  github?: Connection & { base: string; issue?: Issue }
  request?: string
}
export type Picked = { rule?: Rule; connection?: Connection; issue?: Issue; request?: string }
function ref({ code, version, digest }: Ref) {
  return { code, version, digest }
}
export function fields(p: Picked) {
  const c = p.connection
  return p.rule
    ? {
        factory: ref(p.rule),
        ...(p.request?.trim() ? { request: p.request.trim() } : {}),
        ...(c
          ? {
              github: {
                repo_id: c.repo_id,
                installation: c.installation,
                base: c.default_branch,
                revision: c.revision,
                epoch: c.epoch,
                issue_number: p.issue?.number,
              },
            }
          : {}),
      }
    : {}
}
async function api<T>(profile: string, path = '', body?: unknown): Promise<T> {
  const headers: Record<string, string> = { 'X-Relay-Profile': profile }
  if (body !== undefined) {
    headers['Content-Type'] = 'application/json'
    headers['Idempotency-Key'] =
      'relay.ui1:' + profile.replace('-', ':') + ':' + crypto.randomUUID()
  }
  const response = await fetch('/api/factory' + path, {
    method: body === undefined ? 'GET' : 'POST',
    headers,
    body: JSON.stringify(body),
    cache: 'no-store',
  })
  const data = await response.json().catch(() => null)
  if (!response.ok || !data)
    throw new Error(
      typeof data?.detail === 'string'
        ? data.detail
        : 'Unable to verify this request. Refresh the current state.',
    )
  return data
}
export function useCatalog(profile: string | undefined) {
  const [data, set] = useState<Catalog>(),
    [error, fail] = useState(''),
    [tick, refresh] = useState(0)
  useEffect(() => {
    if (!profile) return
    let valid = true
    set(undefined)
    fail('')
    api<Catalog>(profile)
      .then((x) => {
        if (valid) set(x)
      })
      .catch((e) => {
        if (valid) fail(e.message)
      })
    return () => {
      valid = false
    }
  }, [profile, tick])
  return { data, error, reload: () => refresh((n) => n + 1) }
}
const names: Record<string, string> = {
  plan: 'Approve plan',
  implement: 'Implement',
  validate: 'Verify',
  repair: 'Repair',
  select: 'Select result',
  publish: 'Review PR',
}
function Steps({
  rule,
  stage,
  done,
  linked = true,
}: {
  rule: Rule
  stage?: string
  done?: boolean
  linked?: boolean
}) {
  const current = stage
    ? stage === 'review' || stage === 'approved'
      ? 0
      : ['queued', 'running'].includes(stage)
        ? 1
        : stage === 'tested'
          ? 4
          : stage === 'selected'
            ? 5
            : -1
    : -1
  return (
    <ol className="fpSteps" aria-label="Workflow gates">
      {rule.stages.map(({ name }, i) => (
        <li
          key={name}
          aria-current={current === i ? 'step' : undefined}
          className={i === 3 && !rule.repairs ? 'fpSkip' : ''}
        >
          <span>{i === 3 ? '↻' : i + 1}</span>
          <b>{!linked && name === 'publish' ? 'Export draft' : names[name]}</b>
          <small>
            {
              [
                stage && ['approved', 'queued', 'running', 'tested', 'selected'].includes(stage)
                  ? 'Approved'
                  : 'Human decision',
                rule.mode === 'browser' ? 'Coding CLI' : 'Pinned patches',
                rule.mode === 'browser' ? 'Browser QA' : 'Test oracle',
                !rule.repairs ? 'Disabled' : done ? 'Used once' : 'On failure only',
                'Passing file only',
                linked ? 'Separate consent' : 'Local ZIP only',
              ][i]
            }
          </small>
        </li>
      ))}
    </ol>
  )
}
const poolName = (id: string) => (id === 'linux' ? 'Linux host' : 'Cluster')
const runtime = (r: Rule) =>
  r.mode === 'browser' ? 'Coding CLI + browser QA' : 'Recorded patches + local tests'
function Summary({ rule: r }: { rule: Rule }) {
  return (
    <div className="fpSummary">
      <span>{runtime(r)}</span>
      <span>{poolName(r.pool)}</span>
      <span>{r.budget} evaluations max</span>
      <span>{r.minutes} min deadline</span>
      <span>{r.repairs ? 'One repair allowed' : 'Stop on failure'}</span>
    </div>
  )
}
function Link({ to, children }: { to: string; children: ReactNode }) {
  return (
    <Button asChild variant="default">
      <a href={to}>
        {children}
        <ArrowRight size={15} />
      </a>
    </Button>
  )
}
export function Blueprints({ profile }: { profile: string }) {
  const { data, error, reload } = useCatalog(profile)
  const [code, pick] = useState('feature'),
    [digest, inspect] = useState(''),
    [notice, tell] = useState('')
  const specs = data?.blueprints.filter((s) => s.code === code) ?? []
  const latest = specs.at(-1),
    view = specs.find((s) => s.digest === digest) ?? latest
  const owner = profile.endsWith('-owner')
  return (
    <section className="fpPage">
      <div className="fpIntro">
        <h1>Blueprints</h1>
        <p>Choose how a task runs. A new version only applies when you select it.</p>
      </div>
      {error ? (
        <ErrorState title={error} action={<Button onClick={reload}>Try again</Button>} />
      ) : !data ? (
        <Loading>Loading versions…</Loading>
      ) : (
        view && latest ? (
          <div className="fpLayout">
            <nav aria-label="Factory blueprints">
              {data.blueprints
                .filter((b) => b.version === 1)
                .map((b) => (
                  <button
                    key={b.code}
                    aria-pressed={b.code === code}
                    onClick={() => {
                      pick(b.code)
                      inspect('')
                      tell('')
                    }}
                  >
                    <Blocks size={16} />
                    {b.name}
                    <ChevronRight size={14} />
                  </button>
                ))}
            </nav>
            <div className="fpDetail">
              <header>
                <h2>{view.name}</h2>
                <NativeSelect
                  aria-label="Version history"
                  value={view.digest}
                  onChange={(e) => inspect(e.target.value)}
                >
                  {[...specs].reverse().map((s) => (
                    <option key={s.digest} value={s.digest}>
                      Version {s.version}
                      {s === latest ? ' · Latest' : ''}
                    </option>
                  ))}
                </NativeSelect>
              </header>
              <Steps rule={view} />
              <Summary rule={view} />
              <p>
                Unclear evidence stops the run for review. Selecting a result never authorizes a
                repository write.
              </p>
              <details>
                <summary>Version fingerprint</summary>
                <code>{view.digest}</code>
              </details>
              {notice && <p role="status">{notice}</p>}
              {view === latest && owner ? (
                <EditRule
                  key={latest.digest}
                  initial={latest}
                  profile={profile}
                  saved={(v) => {
                    inspect(v.digest)
                    tell('Version ' + v.version + ' saved. Existing tasks are unchanged.')
                    reload()
                  }}
                />
              ) : (
                <p>
                  {owner
                    ? 'Open the latest version to change this workflow.'
                    : 'Only workspace owners can create versions.'}
                </p>
              )}
              <footer>
                <span>Use v{view.version} for {view.mode === 'replay' ? 'the vercel/ms example' : 'a Next.js task'}.</span>
                {(owner || (view.mode === 'replay' && profile.endsWith('-operator'))) && (
                  <Link
                    to={
                      (view.mode === 'replay' ? '#/tasks/new' : '#/projects/catalog') +
                      '?factory=' +
                      view.digest
                    }
                  >
                    Use this version
                  </Link>
                )}
              </footer>
            </div>
          </div>
        ) : (
          <EmptyState title="No blueprint versions available." />
        )
      )}
    </section>
  )
}
function EditRule({
  initial: r,
  profile,
  saved,
}: {
  initial: Rule
  profile: string
  saved: (s: Rule) => void
}) {
  const [mode, setMode] = useState<string>(r.mode),
    [pool, setPool] = useState(r.pool),
    [minutes, limit] = useState(r.minutes),
    [repairs, allow] = useState(r.repairs),
    [pending, busy] = useState(false),
    [error, fail] = useState('')
  const browser = mode === 'browser'
  return (
    <form
      onSubmit={async (e) => {
        e.preventDefault()
        if (pending) return
        busy(true)
        fail('')
        try {
          saved(await api(profile, '/versions', { base: ref(r), mode, pool, minutes, repairs }))
        } catch (e) {
          fail((e as Error).message)
        } finally {
          busy(false)
        }
      }}
    >
      <h3>Configure next version</h3>
      <div className="fpFields">
        <label>
          Execution
          <NativeSelect
            value={mode}
            onChange={(e) => {
              setMode(e.target.value)
              if (e.target.value === 'browser') {
                setPool('linux')
                allow(1)
              }
            }}
          >
            <option value="replay">Local replay</option>
            <option value="browser">Next.js · CLI pair</option>
          </NativeSelect>
        </label>
        <label>
          Allowed pool
          <NativeSelect disabled={browser} value={pool} onChange={(e) => setPool(e.target.value)}>
            <option value="linux">Linux host</option>
            <option value="cluster">Cluster</option>
          </NativeSelect>
        </label>
        <label>
          Run deadline
          <NativeSelect value={minutes} onChange={(e) => limit(+e.target.value)}>
            {[5, 10, 15].map((t) => (
              <option key={t} value={t}>
                {t} minutes
              </option>
            ))}
          </NativeSelect>
        </label>
        <label>
          On verified failure
          <NativeSelect disabled={browser} value={repairs} onChange={(e) => allow(+e.target.value)}>
            <option value={0}>Stop for review</option>
            <option value={1}>Allow one repair</option>
          </NativeSelect>
        </label>
      </div>
      <p>
        {browser
          ? 'Requires a separate private session, reviewed public source and a pinned coding and QA pair. Only Linux with one repair is supported.'
          : 'Compare two recorded proposals against the duration parser tests on simulated compute.'}
      </p>
      {error && <p role="alert">{error}</p>}
      <Button
        type="submit"
        variant="outline"
        disabled={
          pending ||
          (mode === r.mode && pool === r.pool && minutes === r.minutes && repairs === r.repairs)
        }
      >
        Save version {r.version + 1}
      </Button>
    </form>
  )
}
export function Integration({ profile }: { profile: string }) {
  const { data, error, reload } = useCatalog(profile),
    c = data?.connection
  return (
    <section className="fpPage">
      <Trail items={[{ label: 'Settings', href: '#/settings' }, { label: 'Integrations' }]} />
      <div className="fpIntro">
        <h1>GitHub</h1>
        <p>Scope issue imports and pull requests to one authorized repository.</p>
      </div>
      <div className="fpDetail">
        <header>
          <h2>
            <GitBranch size={19} /> {c?.repo ?? 'GitHub App'}
          </h2>
          <Button variant="outline" onClick={reload}>
            <RefreshCw size={14} /> Refresh
          </Button>
        </header>
        {error ? (
          <ErrorState compact title={error} />
        ) : !data ? (
          <Loading rows={0}>Checking installation…</Loading>
        ) : (
          <>
            <b>
              {data.unavailable
                ? 'Connection unavailable'
                : !c
                  ? 'Not configured'
                  : c.revoked
                    ? 'Grant revoked'
                    : c.mode === 'simulation'
                      ? 'Local simulation · no GitHub writes'
                      : 'GitHub App · current repository'}
            </b>
            {c && !c.revoked && c.revision ? (
              <>
                <div className="fpSummary">
                  <span>Repository ID {c.repo_id}</span>
                  <span>{c.default_branch}</span>
                  <code>{c.revision}</code>
                </div>
                <p>
                  {c.mode === 'simulation'
                    ? 'Try issue #1 against the pinned duration parser. The branch, commit and PR stay in a local SQLite database.'
                    : 'Inspect the same public revision in the private Next.js launcher. A separate operator grant is required for writes.'}
                </p>
                {profile.endsWith('-owner') && (
                  <Link
                    to={
                      c.mode === 'simulation' ? '#/tasks/new?issue=1' : '#/projects/catalog?issue=1'
                    }
                  >
                    Start from an issue
                  </Link>
                )}
              </>
            ) : (
              <p>
                Ask the operator to configure one installation and confirm repository access.
                Browsing public repositories does not install a GitHub App.
              </p>
            )}
          </>
        )}
        <h3>Permissions</h3>
        <p>
          Read repository metadata, code and issues. Creating a ready-for-review PR additionally
          requires Contents and Pull requests write access. Relay never merges pull requests.
        </p>
        <a href="#/projects/catalog">Browse projects without App access →</a>
      </div>
    </section>
  )
}
export function PolicyPicker({
  profile,
  pick,
  change,
  pinned,
  browser,
  source,
  onIssue,
  required = false,
}: {
  required?: boolean
  profile: string
  pick: Picked
  change: (p: Picked) => void
  pinned?: Pinned
  browser?: boolean
  source?: { repo: string; revision: string; branch: string }
  onIssue?: (issue: Issue) => void
}) {
  const { data, error } = useCatalog(profile)
  const [number, edit] = useState('1'),
    [pending, busy] = useState(false),
    [notice, tell] = useState('')
  const query = new URLSearchParams(location.hash.split('?')[1])
  const requested = query.get('factory')
  const rules = data?.blueprints.filter((r) => r.mode === (browser ? 'browser' : 'replay')) ?? []
  const setupHint = browser && !rules.length && (
    <>Save a Next.js version in <a href="#/blueprints">Blueprints</a> before using Virtax.</>
  )
  const c = data?.connection
  const compatible =
    c &&
    !c.revoked &&
    c.revision &&
    !data?.unavailable &&
    profile.endsWith('-owner') &&
    (browser
      ? c.mode === 'app' &&
        c.repo === source?.repo &&
        source.branch === c.default_branch &&
        c.revision === source?.revision
      : c.mode === 'simulation')
  const target = pick.rule
  useEffect(() => {
    if (data && !target && !pinned) {
      const selected =
        rules.find((r) => r.digest === requested) ??
        (!requested && query.has('issue') ? rules.at(0) : undefined)
      if (selected) change({ rule: selected })
    }
  }, [data])
  return (
    <section className="fpPicker">
      <div className="fpLine">
        <strong>Factory blueprint</strong>
        <a href="#/blueprints">View versions</a>
      </div>
      <NativeSelect
        disabled={pending}
        aria-label="Factory blueprint"
        value={target?.digest ?? ''}
        onChange={(e) =>
          change({
            ...pick,
            rule: rules.find((r) => r.digest === e.target.value),
            ...(!e.target.value ? { connection: undefined, issue: undefined } : {}),
          })
        }
      >
        {!required && !pinned?.factory && !requested && !query.has('issue') && (
          <option value="">Use standard task settings</option>
        )}
        {!target && (required || requested || query.has('issue')) && (
          <option value="" disabled>
            Choose a version
          </option>
        )}
        {rules.map((r) => (
          <option key={r.digest} value={r.digest}>
            {r.name} · v{r.version} · {poolName(r.pool)}
          </option>
        ))}
      </NativeSelect>
      {error ? (
        <ErrorState compact title={error} />
      ) : !data ? (
        <Loading rows={0}>Loading versions…</Loading>
      ) : null}
      {!target && data && (requested ? (
        <ErrorState
          compact
          title="This version is unavailable in this workspace. Check the blueprint before proceeding."
          description={setupHint}
        />
      ) : setupHint && <EmptyState compact title={setupHint} />)}
      {target && (
        <>
          <Summary rule={target} />
          {query.has('issue') && !pinned && !pick.issue && (
            <p role="status">
              Link the repository and import an issue to use it as the task source.
            </p>
          )}
          {!browser && pinned?.request && !pinned.github ? (
            <label>
              Requirement
              <Textarea
                value={pick.request ?? ''}
                maxLength={500}
                required
                onChange={(e) => change({ ...pick, request: e.target.value })}
              />
            </label>
          ) : !browser && (
            <label>
              Task title (optional)
              <Input
                value={pick.request ?? ''}
                maxLength={100}
                placeholder={pick.issue?.title || 'Support a new duration alias'}
                onChange={(e) => change({ ...pick, request: e.target.value })}
              />
            </label>
          )}
          {pinned?.github ? (
            <p>Repository and issue stay pinned to {pinned.github.repo}.</p>
          ) : !pinned && compatible && c ? (
            <div className="fpBind">
              <label>
                <input
                  type="checkbox"
                  disabled={pending}
                  checked={!!pick.connection}
                  onChange={(e) =>
                    change({
                      ...pick,
                      connection: e.target.checked ? c : undefined,
                      issue: undefined,
                    })
                  }
                />{' '}
                Link {c.repo} {browser ? '· GitHub App' : '· Local simulation'}
              </label>
              {pick.connection && (
                <>
                  <p>
                    {c.default_branch} · <code>{c.revision}</code>
                  </p>
                  <div className="fpLine">
                    <Input
                      aria-label="Issue number"
                      type="number"
                      min={1}
                      value={number}
                      disabled={pending}
                      onChange={(e) => {
                        edit(e.target.value)
                        change({ ...pick, issue: undefined })
                        tell('')
                      }}
                    />
                    <Button
                      variant="outline"
                      disabled={pending || !/^\d{1,9}$/.test(number)}
                      onClick={async () => {
                        busy(true)
                        tell('')
                        try {
                          const issue = await api<Issue>(profile, '/issues/' + number)
                          change({ ...pick, issue })
                          onIssue?.(issue)
                        } catch (e) {
                          tell((e as Error).message)
                        } finally {
                          busy(false)
                        }
                      }}
                    >
                      Import issue
                    </Button>
                  </div>
                  {notice && <p role="alert">{notice}</p>}
                  {pick.issue ? (
                    <p>
                      <b>
                        #{pick.issue.number} · {pick.issue.title}
                      </b>
                      <br />
                      {pick.issue.body}
                    </p>
                  ) : (
                    <p>Optional. Leave the issue unlinked to use your own request.</p>
                  )}
                  <small>
                    Linking pins the revision. Opening a PR requires a separate decision.
                  </small>
                </>
              )}
            </div>
          ) : (
            !pinned && (
              <p>
                Local export only. <a href="#/settings/integrations">Check repository access</a>
              </p>
            )
          )}
        </>
      )}
    </section>
  )
}
type Publication = {
  approval: string
  plan: {
    title: string
    body: string
    message: string
    head: string
    base: string
    mode: string
    path: string
    sha256: string
    repo: string
    revision: string
    generation: number
    policy: number
    run_id: string
    digest: string
  }
  receipt: null | {
    status: string
    result?: { commit: string; url: string | null; number: number; state: string }
  }
}
function Publish({ profile, sid, digest }: { profile: string; sid: string; digest: string }) {
  const [record, show] = useState<Publication>(),
    [error, fail] = useState(''),
    [pending, set] = useState(false),
    [checked, allow] = useState(false)
  const path = '/tasks/' + sid + '/publication'
  async function fetchState(action: 'read' | 'submit' | 'check') {
    if (pending) return
    set(true)
    fail('')
    allow(false)
    try {
      const next = await api<Publication>(
        profile,
        path + (action === 'check' ? '/reconcile' : ''),
        action === 'read'
          ? undefined
          : action === 'check'
            ? {}
            : { approval: record?.approval, confirm: 'create-ready-pr' },
      )
      if (next.plan.digest !== digest)
        throw new Error('Task changed. Open its latest version before deciding.')
      show(next)
    } catch (e) {
      show(undefined)
      fail((e as Error).message + ' Check the current state before continuing.')
    } finally {
      set(false)
    }
  }
  const plan = record?.plan,
    r = record?.receipt,
    result = r?.result,
    sim = plan?.mode === 'simulation'
  return (
    <section className="fpPublish" aria-busy={pending}>
      <div className="fpLine">
        <h3>
          <GitPullRequest size={16} /> Pull request
        </h3>
        {!plan && (
          <Button variant="outline" disabled={pending} onClick={() => void fetchState('read')}>
            Review destination
          </Button>
        )}
      </div>
      {pending && (
        <p role="status">
          {plan && !r
            ? 'Waiting for the destination receipt…'
            : 'Verifying the selected file, current grant and destination…'}
        </p>
      )}
      {error && <p role="alert">{error}</p>}
      {!plan ? (
        <p>
          The file is selected. Download the ZIP independently or review a separate repository
          action.
        </p>
      ) : (
        <>
          <b>{sim ? 'Simulation · stored locally' : 'GitHub App · real repository'}</b>
          <details>
            <summary>{plan.title} · PR description</summary>
            <p style={{ whiteSpace: 'pre-line' }}>{plan.body}</p>
          </details>
          <dl>
            {[
              ['Destination', plan.repo],
              ['Base', plan.base + ' · ' + plan.revision],
              ['New branch', plan.head],
              ['Commit message', plan.message],
              ['Verified file', plan.path],
              ['SHA-256', plan.sha256],
              [
                'Authority',
                'Generation ' +
                  plan.generation +
                  ' · policy ' +
                  plan.policy +
                  ' · one publication per run',
              ],
            ].map(([k, v]) => (
              <div key={k}>
                <dt>{k}</dt>
                <dd>{v}</dd>
              </div>
            ))}
          </dl>
          {r ? (
            <div role="status">
              {r.status === 'succeeded' && result ? (
                <>
                  <b>
                    <Check size={14} /> {sim ? 'Simulated PR' : 'PR'} #{result.number} ·{' '}
                    {result.state}
                  </b>
                  <p>
                    Commit <code>{result.commit}</code>
                  </p>
                  {!sim && result.url && (
                    <a target="_blank" rel="noreferrer" href={result.url}>
                      View pull request ↗
                    </a>
                  )}
                </>
              ) : (
                <b>Outcome unknown. Review the destination. Relay will not resend this request.</b>
              )}
              <Button variant="outline" disabled={pending} onClick={() => void fetchState('check')}>
                Check status
              </Button>
            </div>
          ) : (
            <>
              <label>
                <input
                  type="checkbox"
                  checked={checked}
                  onChange={(e) => allow(e.target.checked)}
                />{' '}
                {sim ? 'Simulate creating' : 'I authorize creating'} this branch, commit and
                ready-for-review PR. No merge.
              </label>
              <Button
                variant="default"
                disabled={pending || !checked}
                onClick={() => void fetchState('submit')}
              >
                {sim ? 'Create simulated PR' : 'Create pull request'}
              </Button>
            </>
          )}
        </>
      )}
    </section>
  )
}
export function BoundRule({
  v,
  sid,
  profile,
  current = true,
}: {
  current?: boolean
  v: Pinned & { stage: string; spent: number; digest: string }
  sid: string
  profile: string
}) {
  const r = v.factory,
    g = v.github
  if (!r) return null
  return (
    <section className="fpBound">
      <div className="fpLine">
        <h3>
          <ShieldCheck size={16} /> {r.name} · v{r.version}
        </h3>
        <small>
          {g ? (g.mode === 'simulation' ? 'Simulated GitHub · ' + g.repo : 'GitHub App · pinned') : 'ZIP only'}
        </small>
      </div>
      <Steps rule={r} stage={v.stage} done={v.spent > 2} linked={!!g} />
      <details>
        <summary>View workflow and source</summary>
        <Summary rule={r} />
        <code>{r.digest}</code>
        {g && (
          <p>
            {g.repo} · {g.base} · <code>{g.revision}</code>
          </p>
        )}
        {g?.issue && (
          <p>
            <b>
              #{g.issue.number} · {g.issue.title}
            </b>{' '}
            {g.issue.body}
          </p>
        )}
      </details>
      {g && v.stage === 'selected' && profile.endsWith('-owner') && (
        current ? <Publish key={v.digest} sid={sid} profile={profile} digest={v.digest} />
          : <p>Publishing is locked until the original compute grant is verified.</p>
      )}
    </section>
  )
}

import { ShopReview } from './ShopReview'
import { AgentBinding, type AgentPair } from './AgentBinding'
import { useRef, useState, useEffect, type ReactNode, type ComponentProps } from 'react'
import {
  ArrowRight,
  ChevronLeft,
  ExternalLink,
  FileCode2,
  Plus,
  Trash2,
  GitBranch,
  CheckCircle2,
  CircleX,
} from 'lucide-react'
import { Trail } from './components/ui/breadcrumb'
import { Badge } from './components/ui/badge'
import { Button } from './components/ui/button'
import { Textarea } from './components/ui/textarea'
import { Input } from './components/ui/input'
import { NativeSelect as Select, NativeSelectOption as Option } from './components/ui/native-select'
import { GitHubPicker, type Pin } from './GitHubPicker'
import { TerminalGate } from './AgentOrders'
import { PathView } from './PathView'
import type { Version } from './Workstream'
import { PagePlan, PageEvidence, pageBrief, pageExamples, validPages } from './PageFlow'
import { AppIntro, AppRules, AppEvidence, appBrief, switches, type AppSource } from './AppTask'
import { TaskProgress } from './TaskPlan'
import { preferredPool } from './defaultCompute'
import './formTask.css'
import { JourneyEditor, type JourneySource } from './JourneyTask'

export type FormSource = Pin & {
  fields: { id: string; kind: string; tag: string }[]
  sha256: string
  license_path: string
}
type Import = (FormSource | AppSource) & { ref: string }
type Compute = {
  currentPair?: AgentPair
  pools: readonly { id: string; generation: number; name: string; status: string }[]
  link: () => void
  busy: boolean
}
type ImportProps = Compute &
  Pick<ComponentProps<typeof GitHubPicker>, 'api' | 'account' | 'pins' | 'onPins' | 'tenant'> & {
    app?: boolean
    pages?: boolean
    journey?: boolean
    onText: () => void
  }
type Example = { input: string; expected: number }
const allowed = (n: boolean | number) => (n ? 'Allow' : 'Block')
function Source({ src }: { src: FormSource | AppSource }) {
  const href =
    'https://github.com/' +
    src.repo +
    '/blob/' +
    src.revision +
    '/' +
    src.path.split('/').map(encodeURIComponent).join('/')
  return (
    <div className="gfSource">
      <FileCode2 size={17} />
      <a href={href} rel="noreferrer" target="_blank">
        {src.repo} / {src.path} <ExternalLink size={13} />
      </a>
      <span>
        <GitBranch size={13} /> {src.branch} ·{' '}
        <code title={src.revision}>{src.revision.slice(0, 10)}</code>
      </span>
      <Badge>MIT</Badge>
    </div>
  )
}

export function FormImport({
  journey,
  app = false,
  pages = false,
  currentPair,
  api,
  account,
  pins,
  tenant,
  pools,
  link,
  busy,
  onPins,
  onText,
}: ImportProps) {
  const [pin, setPin] = useState<Pin | null>(null),
    [src, setSource] = useState<Import>()
  const [pending, setPending] = useState(false),
    [error, setError] = useState(''),
    [consent, setConsent] = useState(false)
  const keys = useRef(new Map<string, string>())
  async function submit(path: string, body: object) {
    const token = path + JSON.stringify(body)
    if (!keys.current.has(token))
      keys.current.set(token, 'relay.ui1:' + tenant + ':owner:' + crypto.randomUUID())
    setPending(true)
    setError('')
    try {
      const key = keys.current.get(token)!
      if (path === '/api/workstreams') {
        const result = await api<{ id: string }>(path, 'POST', body, key)
        window.location.hash = '/tasks/' + result.id
      } else {
        const source = await api<Import>(path, 'POST', body, key)
        setSource(source)
        window.scrollTo(0, 0)
      }
    } catch (e) {
      setError(
        e instanceof Error ? e.message : 'Request failed. Check the selected file and try again.',
      )
    } finally {
      setPending(false)
    }
  }
  const locked = pending || busy
  return (
    <section className="gfPage">
      <Trail items={[{ label: 'Projects', href: '#/projects' }, { label: 'New GitHub task' }]} />
      <div className="gfHead">
        <div>
          <h1>
            {src
              ? 'Define the change'
              : journey
                ? 'Choose a GitHub project'
                : app
                  ? 'Choose a React or Next.js app'
                  : 'Choose a GitHub form'}
          </h1>
          <p>
            {src
              ? journey
                ? 'Describe the change, then resolve the open question before you review the plan.'
                : app
                  ? pages
                    ? 'Choose a change, confirm the business rules and review the plan before running the app.'
                    : 'Set a rule for new tasks. QA will run the original project and every patch in Chrome.'
                  : 'Describe the rule. QA will check the original page and each patch in Chrome.'
              : app
                ? 'Use a reviewed public project. Relay checks the exact commit and never pushes to GitHub.'
                : 'Start with a public MIT repository and a static HTML page. Relay reads one revision and never pushes to GitHub.'}
          </p>
        </div>
        <Button
          size="sm"
          disabled={locked}
          onClick={() => {
            if (src) {
              setSource(undefined)
              setPin(null)
              setConsent(false)
              setError('')
            } else onText()
          }}
        >
          {src ? (
            <>
              <ChevronLeft /> Change source
            </>
          ) : (
            'Edit repository text instead'
          )}
        </Button>
      </div>
      {src ? (
        <>
          <Source src={src} />
          {journey ? (
            <JourneyEditor
              {...{ pools, link, currentPair, api, tenant }}
              src={src as JourneySource}
              busy={locked}
              save={(body) => void submit('/api/workstreams', body)}
            />
          ) : (
            <Editor
              {...{ src, pools, link, currentPair, pages }}
              profile={tenant + '-owner'}
              busy={locked}
              save={(body) => void submit('/api/workstreams', body)}
            />
          )}
        </>
      ) : (
        <div className="gfGrid">
          <div className="gfPanel gfPicker">
            <h2>Repository &amp; revision</h2>
            <GitHubPicker
              {...{ api, account, pins, tenant, onPins }}
              html={!app}
              journey={journey}
              app={app}
              locked={locked}
              onPick={(p) => {
                setPin(p)
                setConsent(false)
                setError('')
              }}
            />
            {pin && (
              <div className="gfBottom">
                <label className="gfCheck">
                  <input
                    type="checkbox"
                    disabled={locked}
                    checked={consent}
                    onChange={(e) => setConsent(e.target.checked)}
                  />
                  Save this public file and its license locally at {pin.revision.slice(0, 10)}.
                </label>
                <Button
                  variant="default"
                  disabled={locked || !consent}
                  onClick={() =>
                    void submit(
                      app
                        ? '/api/repository/github/app-import'
                        : '/api/repository/github/html-import',
                      { ...pin, consent: true },
                    )
                  }
                >
                  {pending ? 'Checking…' : app ? 'Verify app' : 'Import form'} <ArrowRight />
                </Button>
              </div>
            )}
          </div>
          {journey ? (
            <aside>
              <h2>From request to verified change</h2>
              <h3>1 · Check the project</h3>
              <p>
                Choose a public branch. Relay looks for a root MIT license and HTML pages up to 48
                KiB.
              </p>
              <h3>2 · Set the rule</h3>
              <p>
                Choose one native field. Set a length or number limit and decide what to do when the
                entry is blank.
              </p>
              <h3>3 · Review browser evidence</h3>
              <p>
                Compare each attempt in an isolated field preview. No site scripts, form submissions
                or GitHub writes.
              </p>
              <h3>Try it with Tacit</h3>
              <p>
                Select <code>index.html</code> and choose <strong>Address</strong>. Ask for a
                minimum address length.
              </p>
            </aside>
          ) : app ? (
            <AppIntro pages={pages} />
          ) : (
            <aside>
              <h2>What can I change?</h2>
              <p>
                Make a field required, limit characters or set a length range. Choose an editable
                input with its own ID on an HTML page under 24 KB.
              </p>
              <h3>Try a real contact form</h3>
              <p>
                Choose Public URL and try Clean Blog. Pick <code>dist/contact.html</code> on its
                default branch, then select <code>#phone</code>.
              </p>
              <h3>Read-only import</h3>
              <p>
                Nothing goes to an agent until you review the exact plan and authorize it in your
                local terminal.
              </p>
            </aside>
          )}
        </div>
      )}
      {error && (
        <p className="gfError" role="alert">
          {error}
        </p>
      )}
    </section>
  )
}

function starter(kind: string): [string, Example[]] {
  const [brief, yes, no]: [string, string[], string[]] =
    kind === 'tel'
      ? [
          'Make the callback number mandatory for US customers. Accept digits only. Reject incomplete and overlong numbers, spaces and punctuation.',
          ['2065550123', '12065550123'],
          ['', '206555012', '120655501234', '206-555-0123', '20655A0123', '206 555 0123'],
        ]
      : kind === 'email'
        ? [
            'Require an email address and block malformed entries.',
            ['case@example.com'],
            ['', 'case'],
          ]
        : [
            'Require a reference of four to eight letters or digits.',
            ['AB12', 'TASK1234'],
            ['', 'A2', 'AA-12', 'TASK12345'],
          ]
  return [
    brief,
    [
      ...yes.map((input) => ({ input, expected: 1 })),
      ...no.map((input) => ({ input, expected: 0 })),
    ],
  ]
}
function Editor({
  pages = false,
  profile,
  currentPair,
  src,
  version,
  pools,
  link,
  busy,
  save,
}: Compute & {
  pages?: boolean
  profile?: string
  src: Import
  version?: Version
  save: (body: object) => void
}) {
  const fields = 'fields' in src ? src.fields : []
  const app = 'adapter' in src
  const offerPages = app && src.adapter === 'next' && pages && !version
  const initial =
    version?.field_id ??
    (offerPages ? 'completedPage' : app ? 'duplicates' : fields.length === 1 ? fields[0].id : '')
  const [field, setField] = useState(initial)
  const cross = field === 'completedPage'
  const spec = starter(fields.find((f) => f.id === initial)?.kind ?? '')
  const [brief, setBrief] = useState(
    version?.brief ?? (cross ? pageBrief : app ? appBrief : spec[0]),
  )
  const [cases, setCases] = useState(
    version?.examples ??
      (cross
        ? pageExamples()
        : app
          ? switches.map(([input]) => ({ input, expected: 1 }))
          : spec[1]),
  )
  const ready = pools.filter((p) => p.status === 'ready')
  const [choice, setChoice] = useState(
    version ? version.pool_id + ':' + version.pool_generation : '',
  )
  const initialPool = profile && !version && !choice ? preferredPool(profile, ready) : undefined
  useEffect(() => {
    if (initialPool) setChoice(initialPool.id + ':' + initialPool.generation)
  }, [initialPool])
  const pool = ready.find((p) => p.id + ':' + p.generation === choice)
  const target = fields.find((f) => f.id === field)
  const issue =
    brief.trim().length < 12
      ? 'Describe the change in at least 12 characters.'
      : /[\n\r<>@/\\]/.test(brief)
        ? 'Use one line without URLs, addresses or markup.'
        : app
          ? null
          : new Set(cases.map((c) => c.input)).size !== cases.length
            ? 'Use distinct examples, including at most one blank input.'
            : new Set(cases.map((c) => c.expected)).size !== 2
              ? 'Include both an allowed and a blocked input.'
              : null
  function edit(i: number, patch: Partial<Example>) {
    setCases((old) => old.map((c, j) => (i === j ? { ...c, ...patch } : c)))
  }
  return (
    <div className="gfGrid">
      {app ? (
        <div className="pfEditor">
          {offerPages && (
            <label>
              Task type
              <Select
                aria-label="Task type"
                value={field}
                disabled={busy}
                onChange={(e) => {
                  const next = e.target.value
                  setField(next)
                  setCases(
                    next === 'completedPage'
                      ? pageExamples()
                      : switches.map(([input]) => ({ input, expected: 1 })),
                  )
                  setBrief(next === 'completedPage' ? pageBrief : appBrief)
                }}
              >
                <Option value="completedPage">Completed work · Cross-page</Option>
                <Option value="duplicates">Duplicate titles · Add task</Option>
              </Select>
            </label>
          )}
          {cross ? (
            <PagePlan
              brief={brief}
              setBrief={setBrief}
              disabled={busy}
              value={cases}
              change={setCases}
            />
          ) : (
            <AppRules
              src={src}
              brief={brief}
              setBrief={setBrief}
              value={cases}
              change={setCases}
              disabled={busy}
            />
          )}
        </div>
      ) : (
        <div className="gfPanel">
          <label>
            Field to change
            <Select
              aria-label="Field to change"
              value={field}
              disabled={busy || !!version}
              onChange={(e) => {
                const f = fields.find((f) => f.id === e.target.value)
                if (f) {
                  const [text, rows] = starter(f.kind)
                  setBrief(text)
                  setCases(rows)
                  setField(f.id)
                }
              }}
            >
              <Option value="" disabled>
                Select a field
              </Option>
              {fields.map((f) => (
                <Option key={f.id} value={f.id}>
                  #{f.id} · {f.kind}
                </Option>
              ))}
            </Select>
          </label>
          {target && (
            <>
              <details>
                <summary>
                  {version
                    ? 'Original input · pinned to this task'
                    : 'Original input · switching fields resets the examples'}
                </summary>
                <pre>{target.tag}</pre>
              </details>
              <label>
                What should change?
                <Textarea
                  value={brief}
                  disabled={busy}
                  maxLength={280}
                  rows={3}
                  onChange={(e) => setBrief(e.target.value)}
                />
              </label>
              <h2>Browser acceptance</h2>
              <p>
                Provide synthetic values only. Blank means leave the field empty. The coding agent
                sees failed cases only during repair.
              </p>
              {cases.map((c, i) => (
                <div className="gfRow" key={i}>
                  <Input
                    aria-label={'Example ' + (i + 1)}
                    value={c.input}
                    placeholder="Empty"
                    disabled={busy}
                    autoComplete="off"
                    maxLength={60}
                    onChange={(e) => edit(i, { input: e.target.value })}
                  />
                  <Select
                    aria-label={'Expected ' + (i + 1)}
                    value={String(c.expected)}
                    disabled={busy}
                    onChange={(e) => edit(i, { expected: Number(e.target.value) })}
                  >
                    <Option value="1">Allow</Option>
                    <Option value="0">Block</Option>
                  </Select>
                  <Button
                    size="icon"
                    variant="ghost"
                    disabled={busy || cases.length <= 2}
                    aria-label={'Remove example ' + (i + 1)}
                    onClick={() => setCases(cases.filter((_, j) => j !== i))}
                  >
                    <Trash2 size={14} />
                  </Button>
                </div>
              ))}
              <Button
                size="sm"
                variant="ghost"
                disabled={busy || cases.length >= 8}
                onClick={() => setCases([...cases, { input: '', expected: 0 }])}
              >
                <Plus />
                Add example
              </Button>
            </>
          )}
        </div>
      )}
      <aside>
        <h2>Run settings</h2>
        <label>
          Local allocation
          <Select
            aria-label="Local allocation"
            value={pool ? choice : ''}
            disabled={busy || !ready.length}
            onChange={(e) => setChoice(e.target.value)}
          >
            <Option value="" disabled>
              {ready.length ? 'Choose a pool' : 'No pool connected'}
            </Option>
            {ready.map((p) => (
              <Option key={p.id} value={p.id + ':' + p.generation}>
                {p.name} · g{p.generation}
              </Option>
            ))}
          </Select>
        </label>
        {!ready.length && (
          <Button onClick={link} disabled={busy}>
            Connect compute
          </Button>
        )}
        <AgentBinding pair={currentPair} />
        {app ? (
          <>
            <p>
              The pool models scheduling. Installation, build and browser QA run on this Mac. The
              coding agent{' '}
              {cross ? 'changes the home link and completed work page' : 'edits the add rule'} with
              one repair allowed.
            </p>
            <h3>Before you start</h3>
            <p>
              Review the pinned plan. Confirm in Terminal to allow up to six agent sessions using a
              public excerpt, your request, the rules and browser results. No GitHub writes.
            </p>
          </>
        ) : (
          <>
            <p>
              Simulated pool. The coding agent writes HTML attributes. A separate QA session
              evaluates real Chrome observations. One automatic repair, up to six model calls.
            </p>
            <h3>Data shared after authorization</h3>
            <p>
              Only the public input tag, request, examples, proposed edits and browser observations.
              No private data. No script execution or form submissions.
            </p>
          </>
        )}
        {(app || target) && issue && (
          <p className="gfError" role="status">
            {issue}
          </p>
        )}
        <Button
          variant="default"
          disabled={busy || !pool || (!target && !app) || !!issue}
          onClick={() =>
            pool &&
            save({
              blueprint: app ? 'github_app' : 'github_form',
              source_ref: src.ref,
              field_id: field,
              brief: brief.trim(),
              examples: cases,
              repair: true,
              pool_id: pool.id,
              pool_generation: pool.generation,
            })
          }
        >
          {version ? 'Save new version' : 'Create task'}
          <ArrowRight />
        </Button>
        <p>Review the plan before any model call.</p>
      </aside>
    </div>
  )
}

export type ReviewProps = Compute & {
  src: Import
  v: Version
  id: string
  owner: boolean
  grant: boolean
  armed: boolean
  ready: boolean
  error: string
  history: ReactNode
  action: (op: string, extra?: object) => void
  download: () => void
}
const stateText = {
  review: 'Review plan',
  approved: 'Approved plan',
  queued: 'Queued',
  running: 'Running',
  tested: 'Awaiting your review',
  blocked: 'Changes needed',
  held: 'Needs investigation',
  selected: 'Patch approved',
  superseded: 'Superseded',
}
const eventLabels: Record<string, string> = {
  agent_intent: 'Requested',
  agent_result: 'Responded',
  browser_result: 'Chrome observed',
  explore_intent: 'QA inspecting the completed page',
  explore_result: 'QA planned the return journey',
  qa_intent: 'QA reviewing',
  qa_result: 'QA verdict',
  approved: 'Plan approved',
  queued: 'Run queued',
}
const stepName: Record<string, string> = {
  QA: 'QA plan',
  A1: 'Original',
  B1: 'Patch',
  B2: 'Repair',
}
function Activity({ v }: { v: Version }) {
  return (
    <div className="gfPanel">
      <h2>Agent activity</h2>
      <ol className="gfLog">
        {v.events.map((event, i) => {
          const info = event.meta
          return (
            <li key={i}>
              <time>{new Date(event.at).toLocaleTimeString()}</time>
              <div>
                <strong>
                  {event.step ? stepName[event.step] + ' · ' : ''}
                  {v.field_id === 'completedPage' &&
                  event.step === 'A1' &&
                  event.kind.startsWith('qa_')
                    ? event.kind === 'qa_intent'
                      ? 'Checking the original link'
                      : 'Relay confirmed the missing link'
                    : (eventLabels[event.kind] ?? event.kind.replaceAll('_', ' '))}{' '}
                  {event.verdict?.decision}
                </strong>
                {info && (
                  <p>
                    {info.model} · {(info.elapsed_ms / 1000).toFixed(1)}s ·{' '}
                    {info.usage.total_tokens} tokens
                  </p>
                )}
                {Array.isArray(event.feedback) &&
                  event.feedback.map((c) => (
                    <p key={c.input}>
                      {v.blueprint === 'github_app' ? (
                        <>
                          Repair requested · {c.input}. Expected {JSON.stringify(c.expected)},
                          observed {JSON.stringify(c.after)}.
                        </>
                      ) : (
                        <>
                          Sent for repair · <code>{c.input || 'Empty'}</code> should{' '}
                          {allowed(!!c.expected).toLowerCase()} but Chrome returned{' '}
                          {allowed(!!c.after).toLowerCase()}.
                        </>
                      )}
                    </p>
                  ))}
              </div>
            </li>
          )
        })}
      </ol>
    </div>
  )
}
// A disposable input with only the same type and two permitted constraints.
// No repository HTML, user values or preview results are persisted here.
function FieldTrial({ kind, proposal }: { kind: string; proposal: string }) {
  const [value, setValue] = useState('')
  const test = (attributes: string) => {
    const control = document.createElement('input')
    control.type = kind
    const pattern = attributes.match(
      /(?:^| )pattern="(\[(?:0-9|A-Za-z0-9|A-Za-z|a-z|A-Z)\]\{\d{1,2}(?:,\d{1,2})?\})"/,
    )?.[1]
    if (attributes.includes('pattern=') && !pattern) return 'Unsupported'
    if (pattern) control.pattern = pattern
    control.required = /(?:^| )required(?: |$)/.test(attributes.replace(/"[^"]*"/g, '""'))
    control.value = value
    if (control.value !== value) return 'Normalized'
    return allowed(control.checkValidity())
  }
  return (
    <div className="gfTrial">
      <label>
        Try another value
        <Input
          placeholder="Empty"
          value={value}
          autoComplete="off"
          maxLength={60}
          onChange={(e) => setValue(e.target.value)}
        />
      </label>
      <output>
        Original · {test('')} <span>Latest · {test(proposal)}</span>
      </output>
      <p>Field-only preview in this browser. Nothing is sent or added to the approved cases.</p>
    </div>
  )
}

export function FormReview({
  currentPair,
  src,
  v,
  id,
  owner,
  grant,
  armed,
  ready,
  busy,
  error,
  history,
  action,
  download,
  pools,
  link,
}: ReviewProps) {
  const [editing, setEditing] = useState(false)
  const [viewingOther, setViewingOther] = useState('')
  const active = v.stage === 'queued' || v.stage === 'running'
  const attempts = v.report?.branches.flatMap((b) => b.attempts) ?? []
  const final = attempts.at(-1)
  const names = ['Original', 'Patch', 'Repair']
  const cross = v.field_id === 'completedPage'
  const reviewable =
    (!cross || validPages(v)) && v.stage === 'tested' && final?.passed && attempts.length > 1
  const editable = owner && !active && v.stage !== 'held'
  const mayApprove = reviewable && owner && grant
  const issue =
    v.stage === 'held'
      ? null
      : !grant
        ? 'The exact compute grant is unavailable. Connect compute and save a new version.'
        : !owner
          ? 'Only the workspace owner can authorize this task.'
          : null
  const last = v.events.at(-1)
  const app = 'adapter' in src
  const field = 'fields' in src ? src.fields.find((f) => f.id === v.field_id) : undefined
  const kind = field?.kind
  if (v.field_id === 'shopReview') {
    return <ShopReview {...{ v,id,owner,grant,armed,ready,busy,error,history,action,download }} />
  }
  return (
    <section className="gfPage">
      <Trail
        items={[
          { label: 'Tasks', href: '#/tasks' },
          { label: app ? 'GitHub app' : 'GitHub form' },
          { label: 'v' + v.number },
        ]}
      />
      <TaskProgress v={v} editing={editing} />
      <div className="gfHead">
        <div>
          <h1>
            {cross
              ? 'Reopen completed work'
              : app
                ? 'Prevent duplicate tasks'
                : 'Validate #' + v.field_id}
          </h1>
          <Badge
            variant={
              v.stage === 'blocked' || v.stage === 'held' ? 'danger' : ready ? 'positive' : 'info'
            }
          >
            {stateText[v.stage]}
          </Badge>
        </div>
        <div className="gfActions">
          {editable && (
            <Button disabled={busy} onClick={() => setEditing(!editing)}>
              {editing ? 'Back to plan' : 'Revise plan'}
            </Button>
          )}
          {!editing && (
            <>
              {v.stage === 'review' && (
                <Button
                  variant="default"
                  disabled={busy || !owner || !grant}
                  onClick={() => action('approve')}
                >
                  Approve plan
                  <ArrowRight />
                </Button>
              )}
              {v.stage === 'approved' && (
                <Button
                  variant="default"
                  disabled={busy || !owner || !grant || !armed}
                  onClick={() => action('run')}
                >
                  Start agent run
                  <ArrowRight />
                </Button>
              )}
              {reviewable && (
                <Button
                  variant="default"
                  disabled={busy || !owner || !grant || (cross && viewingOther === v.digest)}
                  onClick={() => action('select', { branch: 'B', sha256: final.sha256 })}
                >
                  {cross && viewingOther === v.digest
                    ? 'View passing change to approve'
                    : 'Approve patch for export'}
                </Button>
              )}
              {v.selection && (
                <Button variant="default" disabled={!ready || busy} onClick={download}>
                  Download PR draft
                </Button>
              )}
            </>
          )}
        </div>
      </div>
      <Source src={src} />
      {error && (
        <p className="gfError" role="alert">
          {error}
        </p>
      )}
      {editing ? (
        <Editor
          {...{ src, pools, link, busy, currentPair }}
          version={v}
          save={(body) => action('revise', body)}
        />
      ) : (
        <>
          <AgentBinding pair={v.agents} pinned />
          {issue && !v.selection && (
            <p role="status" className="gfError">
              {issue}{' '}
              {!grant && owner && (
                <Button disabled={busy} onClick={link}>
                  Connect compute
                </Button>
              )}
            </p>
          )}
          {v.stage === 'held' && (
            <p role="alert" className="gfError">
              Run stopped. The outcome could not be confirmed. Review the activity before any new
              attempt.
            </p>
          )}
          {v.stage === 'blocked' && (
            <p role="status" className="gfError">
              The repair still fails the approved cases. Review the differences and revise the plan.
            </p>
          )}
          {v.stage === 'approved' && owner && grant && <TerminalGate v={v} armed={armed} id={id} />}
          {active && (
            <p role="status" className="gfProgress">
              {last?.step ? stepName[last.step] + ' · ' : ''}
              {cross && last?.kind === 'explore_intent'
                ? 'QA is choosing the next steps on the new page'
                : cross && last?.kind === 'explore_result'
                  ? 'Testing the full journey in a clean browser'
                  : app &&
                      last?.kind === 'reserved' &&
                      v.events.filter((e) => e.kind === 'reserved').length === 1
                    ? 'Preparing the reviewed source and installing dependencies'
                    : app && last?.kind === 'agent_result'
                      ? 'Building the app and running Chrome'
                      : app && last?.kind === 'agent_intent'
                        ? last.step === 'QA'
                          ? 'Choosing test data'
                          : 'Writing the code change'
                        : last
                          ? (eventLabels[last.kind] ?? last.kind)
                          : 'Waiting for the scheduler'}
              … You can leave and reopen this task.
            </p>
          )}
          {v.report && <PathView v={v} />}
          <div className="gfGrid">
            <div className="gfPanel">
              <h2>{v.report ? 'Browser comparison' : 'Acceptance plan'}</h2>
              <p className="gfBrief">{v.brief}</p>
              {cross ? (
                <PageEvidence
                  key={v.digest}
                  v={v}
                  choose={(finalTrial) => setViewingOther(finalTrial ? '' : v.digest)}
                />
              ) : app ? (
                <AppEvidence src={src} v={v} />
              ) : (
                <>
                  {v.report && (
                    <p>
                      QA prioritized example {(v.report.first ?? 0) + 1}. Chrome checked every input
                      on each version.
                    </p>
                  )}
                  <div
                    className={attempts.length ? 'gfMatrix gfCompared' : 'gfMatrix'}
                    tabIndex={0}
                    role="region"
                    aria-label="Acceptance examples"
                  >
                    <table>
                      <thead>
                        <tr>
                          <th>Input</th>
                          <th>Expected</th>
                          {attempts.map((a, j) => (
                            <th key={j} className={a.passed ? 'gfPass' : ''}>
                              {names[j]}
                              <small>
                                {a.checks.filter((c) => c.passed).length}/{a.checks.length} matched
                              </small>
                            </th>
                          ))}
                        </tr>
                      </thead>
                      <tbody>
                        {v.examples.map((e, i) => (
                          <tr key={i}>
                            <th scope="row">
                              <code>{e.input ? e.input : '(empty)'}</code>
                            </th>
                            <td data-title="Expected">{allowed(e.expected)}</td>
                            {attempts.map((a, j) => {
                              const c = a.checks[i]
                              return (
                                <td
                                  key={j}
                                  data-title={names[j]}
                                  className={!c.passed ? 'gfFail' : a.passed ? 'gfPass' : ''}
                                >
                                  {c.passed ? (
                                    <CheckCircle2 size={14} aria-label="Matched" />
                                  ) : (
                                    <CircleX size={14} aria-label="Mismatch" />
                                  )}{' '}
                                  {allowed(!!c.after)}
                                </td>
                              )
                            })}
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                </>
              )}
              {!cross && final && (
                <div className="gfChange" data-verified={final.passed}>
                  <h2>
                    {reviewable
                      ? 'Proposed change'
                      : v.selection
                        ? 'Approved change'
                        : 'Last attempt'}
                  </h2>
                  {attempts.slice(1).map((a, i) => (
                    <div key={i} data-success={a.passed}>
                      <strong>{names[i + 1]}</strong>
                      <code>{app ? a.proposal?.guard : a.proposal?.html}</code>
                    </div>
                  ))}
                  <p>
                    SHA-256 · <code>{final.sha256}</code>
                  </p>
                  <details>
                    <summary>View full Git diff</summary>
                    <pre>{final.diff}</pre>
                  </details>
                </div>
              )}
            </div>
            <aside>
              <h2>{ready ? 'Draft ready' : mayApprove ? 'Your decision' : 'Execution scope'}</h2>
              {mayApprove && (
                <p>
                  QA and the browser agree on all {final?.checks.length} checks. Your approval
                  unlocks a local draft for this exact patch. Nothing is published.
                  {cross && final && (
                    <>
                      {' '}
                      Review <strong>{names[attempts.length - 1]}</strong> ·{' '}
                      <code>{final.sha256.slice(0, 12)}</code>
                    </>
                  )}
                </p>
              )}
              {ready && (
                <p>Download the reviewed patch and PR notes. No pull request has been opened.</p>
              )}
              {kind === 'tel' && final && (
                <p className="gfLimit">
                  Only native field rules were tested. A digit count cannot verify a country prefix
                  or a working phone number.
                </p>
              )}
              {kind && final?.proposal?.html && (
                <FieldTrial kind={kind} proposal={final.proposal.html} />
              )}
              <h3>Agent CLI · Chrome</h3>
              {app ? (
                <>
                  <p>
                    {cross
                      ? 'QA plans a scenario from the original app, inspects the new page, then chooses the return journey. Relay checks the visible tasks and saved state. Up to six calls and one repair.'
                      : 'Separate coding and QA sessions. A fixed browser driver performs the steps. An independent verdict must match every observed title. Up to six calls and one repair.'}
                  </p>
                  <h3>Local execution</h3>
                  <p>
                    Simulated {v.pool_id} grant · g{v.pool_generation}. Local npm ci with lifecycle
                    scripts disabled, production build and Chrome on this Mac. No cloud VM.
                  </p>
                  <p>
                    Only a public code excerpt, request, rules and observations are shared with the
                    configured agents. No access to your GitHub account.
                  </p>
                </>
              ) : (
                <>
                  <p>
                    Separate coding and QA sessions. Up to six calls and one repair. Chrome tests
                    native input validity offline, with page scripts and submission disabled.
                  </p>
                  <h3>Local execution</h3>
                  <p>
                    Simulated {v.pool_id} grant · g{v.pool_generation}. Public field, brief,
                    examples, changes and browser observations only.
                  </p>
                </>
              )}
              <details>
                <summary>Plan &amp; source hashes</summary>
                <p>
                  Plan <code>{v.digest}</code>
                </p>
                <p>
                  {cross ? 'Pinned reducer' : 'File'} <code>{src.sha256}</code>
                </p>
                {field && <pre>{field.tag}</pre>}
              </details>
            </aside>
          </div>
          {(v.run_id || v.stage === 'held') && <Activity v={v} />}
          {history}
        </>
      )}
    </section>
  )
}

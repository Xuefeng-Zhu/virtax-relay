import { ErrorState } from './ui'
import { useEffect, useRef, useState, type ReactNode, type ComponentProps } from 'react'
import {
  ArrowRight,
  ArrowDownToLine,
  CheckCircle2,
  CircleX,
  GitBranch,
  CircleHelp,
  FileDiff,
  ArrowUpRight,
  ChevronRight,
} from 'lucide-react'
import { Button } from './components/ui/button'
import { Input } from './components/ui/input'
import { Textarea } from './components/ui/textarea'
import { Badge } from './components/ui/badge'
import { Trail } from './components/ui/breadcrumb'
import { NativeSelect as Select, NativeSelectOption as Option } from './components/ui/native-select'
import type { GitHubPicker, Pin } from './GitHubPicker'
import type { Version } from './Workstream'
import { AgentBinding, type AgentPair } from './AgentBinding'
import { TerminalGate } from './AgentOrders'
import { TaskProgress } from './TaskPlan'
import { preferredPool } from './defaultCompute'
import './journeyTask.css'

type Field = {
  id: string
  kind: string
  label: string
  name: string
  tag: string
  required: boolean
  attrs: Record<string, string>
}
type Rule = 'min' | 'max' | 'minlength' | 'maxlength'
export type Decision = { rule: Rule; limit: number; required: boolean }
type Suggestion = { question: string; why: string; limit: number | null; rule: Rule }
export type JourneySource = Pin & {
  ref: string
  fields: Field[]
  sha256: string
  license_path: string
}
type Context = {
  src: JourneySource
  currentPair?: AgentPair
  busy: boolean
  pools: readonly { id: string; generation: number; name: string; status: string }[]
  link: () => void
  api: ComponentProps<typeof GitHubPicker>['api']
  tenant: string
}
type Probe = { input: string; action: string }
type Observation = Probe & {
  shot: string
  hash: string
  submitted: string | null
  value: string
  valid: boolean
  issue: string
}
type Test = Probe & { passed: boolean; expected: boolean; actual: boolean }
type Trial = {
  source: string
  diff: string
  sha256: string
  checks: Test[]
  rows: Observation[]
  passed: boolean
}
type RecordView = { raw: string }
type Proof = {
  plan: RecordView
  sessions: { qa: RecordView; step: string }[]
  branches: { name: string; attempts: Trial[] }[]
  control: { key: string; keyFallback?: boolean }
}
function parse<T>(record?: RecordView): T | undefined {
  try {
    return JSON.parse(record?.raw ?? '') as T
  } catch {
    return undefined
  }
}

export function boundaries(answer: Decision) {
  const { rule, limit, required } = answer
  return [null, limit - 1, limit, limit + 1].map((n) => ({
    input: n === null ? '' : rule.endsWith('length') ? 'x'.repeat(n) : String(n),
    expected: Number(n === null ? !required : rule.startsWith('min') ? n >= limit : n <= limit),
  }))
}
function phrase(a: Decision) {
  return (
    (a.rule.startsWith('min') ? 'At least ' : 'At most ') +
    a.limit +
    (a.rule.endsWith('length') ? ' characters' : '') +
    ' · ' +
    (a.required ? 'Required' : 'Optional')
  )
}
function displayValue(input: string) {
  if (!input) return 'Blank entry'
  if (/^x+$/.test(input)) return input.length + ' character' + (input.length === 1 ? '' : 's')
  return '“' + input + '”'
}
function Criteria({ items }: { items: Version['examples'] }) {
  return (
    <div className="jCriteria">
      {items.map((x) => (
        <div key={x.input}>
          <span>{displayValue(x.input)}</span>
          <strong>{x.expected ? 'Accept' : 'Block'}</strong>
        </div>
      ))}
    </div>
  )
}
export function JourneyEditor({
  src,
  currentPair,
  pools,
  link,
  busy,
  version,
  save,
  api,
  tenant,
}: Context & { version?: Version; save: (body: object) => void }) {
  const [fieldId, setField] = useState(
    version?.field_id ?? (src.fields.length === 1 ? src.fields[0].id : ''),
  )
  const field = src.fields.find((f) => f.id === fieldId)
  const numeric = field?.kind === 'number'
  const [brief, setBrief] = useState(version?.brief ?? '')
  const [suggestion, setSuggestion] = useState<Suggestion | undefined>(
    version?.journey && version.question
      ? {
          question: version.question,
          rule: version.journey.rule,
          limit: version.journey.limit,
          why: 'Review the rule and the blank-entry decision before saving a new version.',
        }
      : undefined,
  )
  const [rule, setRule] = useState<Rule>(version?.journey?.rule ?? 'minlength')
  const [limit, setLimit] = useState(String(version?.journey?.limit ?? ''))
  const [required, setRequired] = useState<boolean | undefined>(version?.journey?.required)
  const [repair, setRepair] = useState(version?.repair ?? true)
  const [error, setError] = useState('')
  const [pending, setPending] = useState(false)
  const [choice, setChoice] = useState(
    version ? version.pool_id + ':' + version.pool_generation : '',
  )
  const ready = pools.filter((p) => p.status === 'ready')
  const initialPool = !version && !choice ? preferredPool(tenant + '-owner', ready) : undefined
  useEffect(() => {
    if (initialPool) setChoice(initialPool.id + ':' + initialPool.generation)
  }, [initialPool])
  const pool = ready.find((p) => p.id + ':' + p.generation === choice)
  const clear = () => {
    setSuggestion(undefined)
    setRequired(undefined)
    setError('')
  }
  const lock = busy || pending
  const question = useRef<HTMLHeadingElement>(null)
  async function analyze() {
    setPending(true)
    setError('')
    try {
      const a = await api<Suggestion>(
        '/api/repository/github/clarify',
        'POST',
        { ref: src.ref, consent: true, field_id: fieldId, brief: brief.trim() },
        'relay.ui1:' + tenant + ':owner:' + crypto.randomUUID(),
      )
      setRule(a.rule)
      setLimit(String(a.limit ?? ''))
      setSuggestion(a)
      requestAnimationFrame(() => question.current?.focus())
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Unable to analyze this request.')
    } finally {
      setPending(false)
    }
  }
  const num = Number(limit)
  const valid = Number.isInteger(num) && num >= (numeric ? 1 : 2) && num <= (numeric ? 1000 : 40)
  const decision =
    suggestion && valid && required !== undefined ? { rule, limit: num, required } : undefined
  const unchanged =
    version?.journey &&
    decision &&
    phrase(version.journey) === phrase(decision) &&
    version.brief === brief.trim() &&
    repair === version.repair &&
    choice === version.pool_id + ':' + version.pool_generation &&
    currentPair?.coding.fingerprint === version.agents?.coding.fingerprint &&
    currentPair?.qa.fingerprint === version.agents?.qa.fingerprint
  const existing = Object.keys(field?.attrs ?? {})[0]
  const mismatch = existing && existing !== rule
  return (
    <div className="gfGrid jSetup">
      <div className="gfPanel">
        <h2>What should change?</h2>
        <label>
          Customer field
          <Select
            aria-label="Customer field"
            value={fieldId}
            disabled={lock || !!version}
            onChange={(e) => {
              setField(e.target.value)
              clear()
            }}
          >
            <Option value="" disabled>
              Choose an editable field
            </Option>
            {src.fields.map((f) => (
              <Option key={f.id} value={f.id}>
                {f.label} · {f.kind} · {f.id}
              </Option>
            ))}
          </Select>
        </label>
        {field && (
          <div className="jOrigin">
            <span>Today</span> {field.required ? 'Required' : 'Optional'} ·{' '}
            {existing ? existing + ' ' + field.attrs[existing] : 'No length or number limit'}
            <details>
              <summary>Original HTML</summary>
              <code>{field.tag}</code>
            </details>
          </div>
        )}
        <label>
          Requirement
          <Textarea
            rows={3}
            placeholder={
              numeric
                ? 'Require a minimum quantity of 3 per order.'
                : 'For delivery, ask for an address of at least 8 characters.'
            }
            maxLength={450}
            value={brief}
            disabled={lock}
            onChange={(e) => {
              setBrief(e.target.value)
              clear()
            }}
          />
        </label>
        <p>
          Use a synthetic example. Describe one minimum or maximum. Leave out private data and
          credentials.
        </p>
        {!suggestion && (
          <Button
            variant="default"
            disabled={!field || lock || brief.trim().length < 12}
            onClick={() => void analyze()}
          >
            {pending ? 'Reading the request…' : 'Clarify requirement'} <ArrowRight />
          </Button>
        )}
        {error && (
          <p role="alert" className="gfError">
            {error}
          </p>
        )}
        {suggestion && field && (
          <>
            <div className="jRule">
              <label>
                Rule
                <Select
                  value={rule}
                  aria-label="Rule"
                  disabled={lock}
                  onChange={(e) => setRule(e.target.value as Rule)}
                >
                  <Option value={numeric ? 'min' : 'minlength'}>Minimum</Option>
                  <Option value={numeric ? 'max' : 'maxlength'}>Maximum</Option>
                </Select>
              </label>
              <label>
                {numeric ? 'Value' : 'Characters'}
                <Input
                  type="number"
                  min={numeric ? 1 : 2}
                  max={numeric ? 1000 : 40}
                  disabled={lock}
                  value={limit}
                  onChange={(e) => setLimit(e.target.value)}
                />
              </label>
            </div>
            {mismatch ? (
              <p role="alert" className="gfError">
                This field already uses {existing}. Change that limit or choose another field.
              </p>
            ) : !valid ? (
              <p role="alert">Enter a whole number from {numeric ? '1 to 1,000' : '2 to 40'}.</p>
            ) : null}
            <div className="jQuestion">
              <div>
                <CircleHelp size={17} />
                Clarification · Based on this field and your request
              </div>
              <h2 ref={question} tabIndex={-1}>
                {suggestion.question}
              </h2>
              <p>{suggestion.why}</p>
              <div className="jAnswers">
                {[true, false].map((r) => (
                  <Button
                    key={String(r)}
                    disabled={lock}
                    variant={required === r ? 'default' : 'outline'}
                    aria-pressed={required === r}
                    onClick={() => setRequired(r)}
                  >
                    {r ? 'Require an entry' : 'Allow blank'}
                  </Button>
                ))}
              </div>
            </div>
            {decision && !mismatch && (
              <>
                <h2>Acceptance criteria</h2>
                <Criteria items={boundaries(decision)} />
                <p>
                  QA will add interaction cases in Chrome. A shortened entry does not count as
                  accepting the original value.
                </p>
              </>
            )}
          </>
        )}
      </div>
      <aside>
        <h2>Run settings</h2>
        <label>
          Local allocation
          <Select
            aria-label="Local allocation"
            value={pool ? choice : ''}
            disabled={lock || !ready.length}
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
          <Button disabled={lock} onClick={link}>
            Connect compute
          </Button>
        )}
        <p>
          Simulated scheduling. Chrome checks a local copy of the field with site scripts and
          network disabled.
        </p>
        <label className="gfCheck">
          <input
            type="checkbox"
            checked={repair}
            disabled={lock}
            onChange={(e) => setRepair(e.target.checked)}
          />
          Allow one repair after failed QA
        </label>
        <AgentBinding pair={currentPair} />
        {unchanged && <p>Change the answer, request or run settings to save a new version.</p>}
        <Button
          variant="default"
          disabled={!pool || lock || !decision || !!mismatch || !!unchanged}
          onClick={() =>
            pool &&
            decision &&
            save({
              blueprint: 'github_form',
              field_id: fieldId,
              brief: brief.trim(),
              repair,
              source_ref: src.ref,
              journey: decision,
              examples: boundaries(decision),
              pool_id: pool.id,
              pool_generation: pool.generation,
            })
          }
        >
          {version ? 'Save new version' : 'Save plan'} <ArrowRight />
        </Button>
        <p>Saving creates a review. Only a separately authorized run can call the agents.</p>
      </aside>
    </div>
  )
}

const names = ['Original', 'Patch', 'Repair']
const labelStage: Record<string, string> = {
  review: 'Plan review',
  approved: 'Plan approved',
  queued: 'Queued',
  running: 'Running',
  blocked: 'Checks failed',
  held: 'Outcome unknown',
  tested: 'Patch review',
  selected: 'Draft ready',
  superseded: 'Archived',
}
const actionLabel: Record<string, string> = {
  clear: 'Clear',
  type: 'Type',
  replace: 'Replace',
  paste: 'Insert text',
}
export function outcome(result: Test, row?: Observation) {
  if (!row) return 'Missing'
  if (result.actual) return 'Accept'
  if (!row.valid) return 'Block'
  return row.value.length < row.input.length && row.input.startsWith(row.value)
    ? 'Clipped'
    : 'Changed'
}
export function hasJourneyEvidence(proof?: Proof | null) {
  if (!proof || proof.branches?.length !== 2 || !proof.sessions?.length || !proof.plan?.raw)
    return false
  const [a, b] = proof.branches
  if (
    a?.name !== 'A' ||
    b?.name !== 'B' ||
    a.attempts?.length !== 1 ||
    ![1, 2].includes(b.attempts?.length)
  )
    return false
  const attempts = [...a.attempts, ...b.attempts]
  if (proof.sessions.length !== attempts.length) return false
  return attempts.every((t, i) => {
    const session = proof.sessions[i]
    return (
      session?.qa?.raw &&
      t?.checks?.length === i + 5 &&
      t.rows?.length === t.checks.length &&
      t.rows.every((r, k) => {
        const c = t.checks[k]
        return (
          r?.shot?.startsWith('iVBORw0KGgo') &&
          /^[a-f0-9]{64}$/.test(r.hash) &&
          c?.action === r.action &&
          c.input === r.input &&
          c.actual === (r.valid && r.value === r.input && r.submitted === r.input) &&
          c.passed === (c.expected === c.actual)
        )
      }) &&
      t.passed === t.checks.every((c) => c.passed) &&
      (i === attempts.length - 1 || !t.passed)
    )
  })
}
function JourneyEvidence({ proof }: { proof: Proof }) {
  const attempts = proof.branches.flatMap((b) => b.attempts)
  const final = attempts.at(-1)!
  const activeDefault = Math.max(0, attempts[0]?.checks.findIndex((c) => !c.passed) ?? -1)
  const [row, setRow] = useState(activeDefault)
  const [trial, setTrial] = useState(attempts.length - 1)
  const current = attempts[trial] ?? final
  const check = current?.checks[row]
  const obs = current?.rows?.[row]
  const plan = parse<{ probe: Probe; why: string }>(proof.plan)
  const feedback = proof.sessions.map((s) => parse<{ summary: string; next?: Probe }>(s.qa))
  const pass = final.checks.filter((c) => c.passed).length
  const shot = obs?.shot ? 'data:image/png;base64,' + obs.shot : ''
  return (
    <section className="jEvidence">
      <div className="jVerdict">
        <div>
          <h2>{final.passed ? 'The change meets the plan' : 'The change still needs work'}</h2>
          <p>
            {pass} of {final.checks.length} checks passed ·{' '}
            {attempts.length === 3 ? 'One repair used' : 'First patch'} ·{' '}
            {proof.control.keyFallback ? 'Synthetic form key' : 'Form key ' + proof.control.key}
          </p>
        </div>
        <Badge variant={final.passed ? 'positive' : 'danger'}>
          {pass}/{final.checks.length} passed
        </Badge>
      </div>
      <div className="jJourneyGrid">
        <div>
          <h3>Customer behavior</h3>
          <p>Inspect each entry in an isolated Chrome field. No form was sent.</p>
          <div
            className="jMatrix"
            style={{
              gridTemplateColumns:
                'minmax(0,1fr) repeat(' + attempts.length + ', minmax(44px, .51fr))',
            }}
            role="group"
            aria-label="Compare browser checks"
          >
            <span>Entry · expected</span>
            {attempts.map((_, i) => (
              <span key={i}>{names[i]}</span>
            ))}
            {final.checks.map((c, j) => (
              <div className="jMatrixRow" key={j}>
                <div>
                  <strong>{displayValue(c.input)}</strong>
                  <small>
                    {actionLabel[c.action]} · {c.expected ? 'Accept' : 'Block'}
                    {j >= 4 ? ' · QA' : ''}
                  </small>
                </div>
                {attempts.map((a, i) => {
                  const result = a.checks[j]
                  if (!result)
                    return (
                      <span key={i} title="Added by QA after this attempt">
                        —
                      </span>
                    )
                  return (
                    <button
                      type="button"
                      key={i}
                      aria-label={
                        names[i] +
                        ' ' +
                        displayValue(c.input) +
                        ' ' +
                        actionLabel[c.action] +
                        ' ' +
                        outcome(result, a.rows[j])
                      }
                      aria-pressed={j === row && i === trial}
                      data-pass={result.passed}
                      onClick={() => {
                        setRow(j)
                        setTrial(i)
                      }}
                    >
                      {result.passed ? <CheckCircle2 size={14} /> : <CircleX size={14} />}{' '}
                      {outcome(result, a.rows[j])}
                    </button>
                  )
                })}
              </div>
            ))}
          </div>
          <p className="jNote">
            Green matches the plan. A dash marks a check QA added later.
            {final.checks.some((c, i) => outcome(c, final.rows[i]) === 'Clipped') &&
              ' Clipped means Chrome kept a shorter value. The original entry could not pass unchanged.'}
          </p>
        </div>
        <aside className="jInspect" aria-live="polite">
          <h3>
            {names[trial]} · {check ? displayValue(check.input) : 'No entry'}
          </h3>
          {check && obs && shot ? (
            <>
              <p>{actionLabel[check.action]} → Tab → Check entry</p>
              <img
                src={shot}
                alt={names[trial] + ' Chrome capture with ' + displayValue(check.input)}
              />
              <div className="jValues">
                <span>
                  Expected <b>{check.expected ? 'Accept' : 'Block'}</b>
                </span>
                <span>
                  Observed <b>{outcome(check, obs)}</b>
                </span>
              </div>
              {obs.value !== obs.input && (
                <p>Chrome shortened the entry. The requested value was not accepted intact.</p>
              )}
              <p>
                {obs.issue
                  ? 'Native validation · ' + obs.issue
                  : 'Form data · ' + proof.control.key + ' = ' + JSON.stringify(obs.submitted)}
              </p>
              <a download={proof.sessions[trial].step + '-' + (row + 1) + '.png'} href={shot}>
                <ArrowDownToLine size={14} />
                Save screenshot
              </a>
              <details>
                <summary>Screenshot SHA-256</summary>
                <code>{obs.hash}</code>
              </details>
            </>
          ) : (
            <ErrorState compact title="Browser evidence is unavailable." />
          )}
        </aside>
      </div>
      <div className="jTrail">
        <h3>How QA adapted the test</h3>
        {plan && (
          <div>
            <strong>Plan</strong>
            <p>{plan.why}</p>
          </div>
        )}
        {feedback.map((item, i) => (
          <div key={i}>
            <strong>{names[i]}</strong>
            <div>
              <p>{item?.summary || 'Review evidence unavailable'}</p>
              {item?.next && (
                <p>
                  Added for {names[i + 1]?.toLowerCase()} · {actionLabel[item.next.action]}{' '}
                  {displayValue(item.next.input)}
                </p>
              )}
            </div>
          </div>
        ))}
      </div>
      {attempts.slice(1).map((attempt, i) => (
        <details key={i} className="jDiff">
          <summary>
            <FileDiff size={15} /> {names[i + 1]} diff · {attempt.passed ? 'Passed' : 'Failed'} ·{' '}
            <code>{attempt.sha256.slice(0, 10)}</code>
          </summary>
          <pre>{attempt.diff}</pre>
          <code>SHA-256 {attempt.sha256}</code>
        </details>
      ))}
    </section>
  )
}

export function JourneyReview(
  props: Context & {
    v: Version
    id: string
    owner: boolean
    armed: boolean
    grant: boolean
    ready: boolean
    error: string
    history: ReactNode
    conflict: ReactNode
    previous?: Version
    action: (op: string, body?: object) => void
    download: () => void
  },
) {
  const {
    v,
    id,
    owner,
    armed,
    grant,
    ready,
    error,
    action,
    download,
    history,
    src,
    conflict,
    previous,
  } = props
  const [editing, setEdit] = useState(false)
  const active = v.stage === 'running' || v.stage === 'queued'
  const busy = props.busy || !!conflict
  const proof = v.report as unknown as Proof | null
  const final = proof?.branches?.[1]?.attempts?.at(-1)
  const inspectable = hasJourneyEvidence(proof)
  const complete = !!final?.passed && inspectable
  const title = src.fields.find((f) => f.id === v.field_id)?.label.replace(/:$/, '') || v.field_id
  const log = v.events.at(-1)
  const canRevise = owner && !active && v.stage !== 'held'
  const rule = v.journey!
  const edited = previous?.journey && phrase(previous.journey) !== phrase(rule)
  const scope = (
    <section className="jScope">
      <h2>{phrase(rule)}</h2>
      <p>
        {v.question}{' '}
        <strong>{rule.required ? 'No, require an entry.' : 'Yes, allow blank.'}</strong>
      </p>
      {edited && (
        <p className="jPrevious">
          v{previous?.number} · {phrase(previous!.journey!)}
        </p>
      )}
      <Criteria items={v.examples} />
      <p>
        {v.repair ? 'One repair allowed' : 'No repair allowed'} · {v.pool_id} g{v.pool_generation} ·
        Simulated allocation · Local Chrome field preview
      </p>
      <AgentBinding pair={v.agents} pinned />
    </section>
  )
  return (
    <section className="gfPage">
      <Trail
        items={[
          { label: 'Tasks', href: '#/tasks' },
          { label: src.repo },
          { label: 'v' + v.number },
        ]}
      />
      <TaskProgress v={v} editing={editing} />
      <div className="gfHead">
        <div>
          <h1>{title} validation</h1>
          <Badge
            variant={
              ready ? 'positive' : v.stage === 'held' || v.stage === 'blocked' ? 'danger' : 'info'
            }
          >
            {labelStage[v.stage]}
          </Badge>
        </div>
        <div className="gfActions">
          {canRevise && (
            <Button disabled={busy} onClick={() => setEdit(!editing)}>
              {editing ? 'Cancel edits' : 'Revise plan'}
            </Button>
          )}
          {ready && complete && !editing && (
            <Button disabled={busy} variant="default" onClick={download}>
              Download PR draft <ArrowDownToLine />
            </Button>
          )}
        </div>
      </div>
      <div className="gfSource">
        <GitBranch size={15} />
        <a
          target="_blank"
          rel="noreferrer"
          href={'https://github.com/' + src.repo + '/blob/' + src.revision + '/' + src.path}
        >
          {src.repo} / {src.path} <ArrowUpRight size={14} />
        </a>
        <span>
          {src.branch} · <code>{src.revision.slice(0, 12)}</code>
        </span>
        <Badge>MIT</Badge>
      </div>
      {error && (
        <p className="gfError" role="alert">
          {error}
        </p>
      )}
      {editing ? (
        <>
          {conflict}
          <JourneyEditor
            {...props}
            busy={busy}
            version={v}
            save={(body) => action('revise', body)}
          />
        </>
      ) : (
        <>
          <div className="jBrief">
            <span>Request · v{v.number}</span>
            <h2>{v.brief}</h2>
          </div>
          {proof ? (
            <details className="jPlan">
              <summary>Approved plan · {phrase(rule)}</summary>
              {scope}
            </details>
          ) : (
            scope
          )}
          {active && (
            <p role="status" className="jLive">
              {v.stage === 'queued'
                ? 'Waiting for a slot'
                : log?.kind?.startsWith('qa')
                  ? 'QA is reviewing the browser results'
                  : log?.step === 'QA'
                    ? 'Planning the browser checks'
                    : log?.step === 'B2'
                      ? 'Checking the repair'
                      : 'Checking the field in Chrome'}{' '}
              · {v.spent}/{v.budget} evaluations reserved
            </p>
          )}
          {proof &&
            (inspectable ? (
              <JourneyEvidence key={v.run_id} proof={proof} />
            ) : (
              <p className="gfError" role="alert">
                The browser record is incomplete. Reload this task before reviewing the patch.
              </p>
            ))}
          {v.stage === 'approved' && owner && grant && !conflict && (
            <TerminalGate id={id} v={v} armed={armed} />
          )}
          {conflict}
          {v.stage === 'held' ? (
            <p role="alert">
              The outcome needs manual review. Relay will not dispatch the same operation again.
            </p>
          ) : !owner && !ready ? (
            <p>Only the workspace owner can make this decision.</p>
          ) : !grant && !ready ? (
            <p role="alert">
              The original compute authorization is unavailable. Connect a ready pool and revise
              this plan.
            </p>
          ) : null}
          {v.stage === 'review' && (
            <div className="jNext">
              <p>
                Approve this exact revision, rule and test plan. Starting the run requires a
                separate decision.
              </p>
              <Button
                variant="default"
                disabled={busy || !owner || !grant}
                onClick={() => action('approve')}
              >
                Approve plan <ChevronRight />
              </Button>
            </div>
          )}
          {v.stage === 'approved' && (
            <div className="jNext">
              <p>
                {armed
                  ? 'The terminal authorized one run.'
                  : 'Waiting for one-time terminal authorization.'}
              </p>
              <Button
                variant="default"
                disabled={busy || !owner || !grant || !armed}
                onClick={() => action('run')}
              >
                Start agent run <ArrowRight />
              </Button>
            </div>
          )}
          {v.stage === 'tested' && (
            <div className="jNext">
              <p>
                {complete
                  ? 'Approve the verified file ' +
                    final?.sha256.slice(0, 12) +
                    ' for a local draft. Nothing is published.'
                  : 'Evidence incomplete. Approval is locked.'}
              </p>
              <Button
                variant="default"
                disabled={busy || !owner || !grant || !complete}
                onClick={() => action('select', { branch: 'B', sha256: final?.sha256 })}
              >
                Approve patch for export
              </Button>
            </div>
          )}
          {ready && complete && (
            <p>Patch approved for a local PR draft. No GitHub write was made.</p>
          )}
        </>
      )}
      {history}
    </section>
  )
}

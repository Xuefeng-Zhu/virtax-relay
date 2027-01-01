import { ErrorState } from './ui'
import { useState } from 'react'
import { ArrowUpRight, CheckCircle2, CircleX, FileDiff, MousePointer2 } from 'lucide-react'
import { Button } from './components/ui/button'
import { Textarea } from './components/ui/textarea'
import { Badge } from './components/ui/badge'
import { Dialog, DialogContent, DialogTrigger } from './components/ui/dialog'
import { ModalHeader } from './RelayDialog'
import type { Version } from './Workstream'
import './pageFlow.css'

export const pageBrief =
  'Give the team a Completed page linked from home. Show only finished tasks. Let me reopen work and go back. Changes should survive a refresh without affecting other tasks.'
export function pageExamples() {
  return [
    { input: 'newestFirst', expected: 1 },
    { input: 'reopenAll', expected: 0 },
  ]
}
const options = [
  ['How should completed work be sorted?', 'Oldest first', 'Newest first'],
  ['How should QA test reopening?', 'Reopen one', 'Reopen both'],
]
type Rules = Version['examples']
export function PagePlan({
  brief,
  setBrief,
  value,
  change,
  disabled,
}: {
  brief: string
  setBrief: (s: string) => void
  value: Rules
  change: (v: Rules) => void
  disabled: boolean
}) {
  return (
    <div className="gfPanel">
      <h2>Completed work</h2>
      <label>
        What should change?
        <Textarea
          aria-label="What should change?"
          rows={5}
          maxLength={280}
          disabled={disabled}
          value={brief}
          onChange={(e) => setBrief(e.target.value)}
        />
      </label>
      <p>
        Use a public example. Describe how someone finds a finished task and brings it back to their
        list.
      </p>
      {options.map(([q, off, on], i) => (
        <fieldset disabled={disabled} className="pfChoice" key={q}>
          <legend>{q}</legend>
          <div>
            {[off, on].map((label, n) => (
              <Button
                key={n}
                type="button"
                aria-pressed={value[i]?.expected === n}
                variant={value[i]?.expected === n ? 'default' : 'outline'}
                onClick={() => change(value.map((v, k) => (i === k ? { ...v, expected: n } : v)))}
              >
                {label}
              </Button>
            ))}
          </div>
          <p>
            {i === 0
              ? 'Use the date a task was created, regardless of when it was completed.'
              : 'QA will create three tasks, complete two and check the reopened work after navigating back and refreshing.'}
          </p>
        </fieldset>
      ))}
      <h3>Allowed changes</h3>
      <p>
        Link from the existing home page and add <code>/completed/</code>. The storage hook,
        dependencies and original reducer stay locked.
      </p>
    </div>
  )
}
type Frame = {
  op: string
  path: string
  rows: [string, boolean][]
  store: [string, string, boolean, number][]
  issue: string
  png: string
}
type Check = { input: string; index: number; passed: boolean; expected: string; actual: string }
type Trial = {
  passed: boolean
  checks: Check[]
  verdict: { pass: boolean; finding: string }
  frames: Frame[]
  diff: string
  sha256: string
  build: { build_ms: number }
}
type Report = {
  probe: { titles: string[]; steps: string[] }
  install: { packages: number; install_ms: number }
  follow: { steps: string[] }
  branches: { name: string; attempts: Trial[] }[]
  sessions: { job: string; step: string }[]
}
const proof = (v: Version) => v.report as unknown as Report | null
const attempts = (v: Version) => proof(v)?.branches.flatMap((b) => b.attempts) ?? []
function needsImage(f: Frame) {
  return !/^(done|add):/.test(f.op) || !!f.issue
}
export function validPages(v: Version) {
  const report = proof(v),
    list = attempts(v),
    end = list.at(-1)
  return (
    !!report &&
    report.branches.length === 2 &&
    report.branches[0].name === 'A' &&
    report.branches[0].attempts.length === 1 &&
    report.branches[1].name === 'B' &&
    [2, 3].includes(list.length) &&
    !!end?.passed &&
    end.verdict?.pass === true &&
    !!report.probe?.steps &&
    !!report.follow?.steps &&
    end.frames?.length === 1 + report.probe.steps.length + report.follow.steps.length &&
    list.every(
      (t, i) =>
        t.passed === (i === list.length - 1) &&
        t.frames?.length > 0 &&
        t.frames.length === t.checks?.length &&
        t.frames.every(
          (f, j) =>
            (!needsImage(f) || f.png?.startsWith('iVBORw0KGgo')) &&
            (i !== list.length - 1 || (!f.issue && t.checks[j]?.passed === true)),
        ),
    )
  )
}
const stepName = (f: Frame, titles: string[]) => {
  const [op, num] = f.op.split(':')
  if (op === 'add' || op === 'done')
    return (op === 'add' ? 'Add ' : 'Complete ') + titles[Number(num)]
  return (
    (
      {
        inspect: 'Inspect home',
        open: 'Open completed work',
        home: 'Back to tasks',
        reload: 'Reload ' + (f.path === '/' ? 'home' : 'completed work'),
        reopen: 'Reopen row ' + (Number(num) + 1),
      } as Record<string, string>
    )[op] || op
  )
}
const label = ['Original', 'Patch', 'Repair']
export function PageEvidence({
  v,
  choose,
}: {
  v: Version
  choose: (reviewingFinal: boolean) => void
}) {
  const report = proof(v),
    all = attempts(v)
  const [chosen, setChosen] = useState(-1),
    [selected, setSelected] = useState<number>()
  const which = chosen < 0 ? all.length - 1 : chosen
  const t = all[which]
  const sort = v.examples[0]?.expected ? 'Newest' : 'Oldest'
  const count = v.examples[1]?.expected ? 'both tasks' : 'one task'
  const plan = (
    <ol className="pfPlan">
      <li>Start on the task list. QA chooses three sample titles and completes two.</li>
      <li>
        Follow the new link to <code>/completed/</code>. Only finished tasks appear. {sort} created
        work comes first.
      </li>
      <li>
        QA chooses how to revisit the page and reopen {count}. Compare the list with saved data
        after going home and reloading.
      </li>
    </ol>
  )
  if (!report)
    return (
      <>
        {plan}
        <h3>Two files in scope</h3>
        <div className="pfScope">
          <code>app/page.tsx</code>
          <span>Update</span>
          <code>app/completed/page.tsx</code>
          <span>Add</span>
        </div>
        <p>
          QA sees the app through browser observations. The coding session can propose link markup,
          filtering, sorting and the reopen callback. Relay assembles the reviewed page shell.
        </p>
      </>
    )
  if (!t?.frames?.length || !t?.checks?.length)
    return <ErrorState compact title="Missing browser evidence. Approval is unavailable." />
  const failure = t.checks.findIndex((c) => !c.passed)
  const focus = selected ?? (failure >= 0 ? failure : t.frames.length - 1)
  const frame = t.frames[focus],
    check = t.checks[focus]
  const image = frame?.png ? 'data:image/png;base64,' + frame.png : undefined
  const heading = stepName(frame, report.probe.titles)
  const intent =
    frame.op === 'open' || frame.path === '/completed/'
      ? 'Only completed tasks · ' + sort.toLowerCase() + ' created first'
      : frame.op.startsWith('done:')
        ? 'Mark the chosen task complete and keep the other rows unchanged.'
        : frame.op.startsWith('add:')
          ? 'Save a new active task on the home page.'
          : frame.op === 'inspect'
            ? 'Start with an empty task list.'
            : 'Show all saved tasks on home, including reopened work.'
  const visible = frame.rows.map(([title, done]) => title + ' · ' + (done ? 'Completed' : 'Active'))
  return (
    <div className="pfReview">
      <details>
        <summary>
          Approved behavior · {sort} first · Reopen {count}
        </summary>
        {plan}
      </details>
      <div className="pfTrials" role="group" aria-label="Compare builds">
        {all.map((a, i) => (
          <button
            type="button"
            key={i}
            aria-pressed={i === which}
            onClick={() => {
              setChosen(i)
              choose(i === all.length - 1)
              setSelected(undefined)
            }}
          >
            {label[i]}{' '}
            <Badge variant={a.passed ? 'positive' : 'danger'}>
              {a.passed ? 'Passed' : 'Failed'}
            </Badge>
          </button>
        ))}
      </div>
      <div className="pfFinding">
        <strong>{which === 0 ? 'Original behavior' : 'QA finding'}</strong>
        <p>{t.verdict?.finding}</p>
      </div>
      <div className="pfRun">
        <div
          className="pfSteps"
          aria-label="Browser actions"
          ref={(el) => {
            if (!el) return
            const reveal = () => {
              const btn = el.querySelector<HTMLButtonElement>('[aria-pressed=true]')
              if (!btn || el.scrollHeight <= el.clientHeight) return
              const d = btn.getBoundingClientRect().top - el.getBoundingClientRect().top
              if (d < 0 || d + btn.offsetHeight > el.clientHeight)
                el.scrollTop += d - el.clientHeight / 2
            }
            reveal()
            const observer = new ResizeObserver(reveal)
            observer.observe(el)
            return () => observer.disconnect()
          }}
        >
          {t.frames.map((f, i) => (
            <button key={i} aria-pressed={focus === i} onClick={() => setSelected(i)}>
              <span>{String(i + 1).padStart(2, '0')}</span>
              <span>{stepName(f, report.probe.titles)}</span>
              {t.checks[i]?.passed ? (
                <CheckCircle2 aria-label="Matched" size={14} />
              ) : (
                <CircleX aria-label="Mismatch" size={14} />
              )}
            </button>
          ))}
        </div>
        <section className="pfPeek" aria-live="polite">
          <h3>
            {focus + 1}. {heading}
          </h3>
          <div className="pfPath">
            <MousePointer2 size={13} /> {frame.path} · Chrome
          </div>
          {image ? (
            <Dialog>
              <DialogTrigger asChild>
                <button type="button" aria-label="Enlarge Chrome capture">
                  <img src={image} alt={heading} />
                  <ArrowUpRight size={16} />
                </button>
              </DialogTrigger>
              <DialogContent className="relayDialog pfZoom" showCloseButton={false}>
                <ModalHeader title={heading} description={`${label[which]} · ${frame.path}`} />
                <div className="body">
                  <img src={image} alt={heading} />
                </div>
              </DialogContent>
            </Dialog>
          ) : (
            <p>
              {needsImage(frame)
                ? 'Required capture missing.'
                : 'DOM observation · no screenshot at this step.'}
            </p>
          )}
          {frame.issue && <p className="gfError">{frame.issue}</p>}
          <div className="pfFacts">
            <b>Expected</b>
            <p>{intent}</p>
            <b>Observed</b>
            <div>
              {visible.length ? (
                visible.map((item, i) => <p key={i}>{item}</p>)
              ) : (
                <p>No tasks visible</p>
              )}
            </div>
          </div>
          {!check?.passed && check?.actual && (
            <details>
              <summary>Mismatch details</summary>
              <p>{check.actual}</p>
            </details>
          )}
          <details>
            <summary>Saved tasks · {frame.store.length}</summary>
            {frame.store.map(([id, title, done]) => (
              <p key={id}>
                {title} · {done ? 'Completed' : 'Active'}
              </p>
            ))}
          </details>
        </section>
      </div>
      {t.diff && (
        <details className="pfPatch">
          <summary>
            <FileDiff size={14} /> Inspect {label[which].toLowerCase()} · 2 files
          </summary>
          <pre>{t.diff}</pre>
        </details>
      )}
      <p>
        Local production build · {(t.build.build_ms / 1000).toFixed(1)} s ·{' '}
        {report.install.packages} locked packages
        <br />
        Source SHA-256 · <code>{t.sha256}</code>
      </p>
    </div>
  )
}

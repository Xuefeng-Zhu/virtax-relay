import { useState } from 'react'
import { CheckCircle2, CircleX } from 'lucide-react'
import { Button } from './components/ui/button'
import { Textarea } from './components/ui/textarea'
import type { Version } from './Workstream'
import type { Pin } from './GitHubPicker'
import {
  Dialog,
  DialogTrigger,
  DialogContent,
  DialogTitle,
  DialogHeader,
  DialogClose,
  DialogDescription,
} from './components/ui/dialog'
import './appTask.css'

export type AppSource = Pin & { adapter: 'react' | 'next'; sha256: string; license_path: string }
export const appBrief =
  'Prevent duplicate open tasks when someone enters the same title again. Ignore letter case and allow a new task after completion.'
export const switches = [
  ['foldCase', 'Ignore letter case', '“Ship parcel” and “SHIP PARCEL” count as the same title.'],
  [
    'foldSpaces',
    'Collapse repeated spaces',
    'Treat a second space between words as a typing mistake.',
  ],
  [
    'allowAfterDone',
    'Allow a new task after completion',
    'A completed task no longer blocks a new one with its title.',
  ],
]
const disabledRules = [
  'Letter case must match.',
  'Keep internal spaces distinct.',
  'Completed tasks still block duplicates.',
]
const labels: Record<string, string> = {
  exact: 'Re-enter the same task',
  case: 'Change letter case',
  spaces: 'Repeat spaces between words',
  create: 'Add two similar titles',
  edit: 'Edit the second task',
  active: 'Complete one · filter active',
  done: 'Filter completed',
  reopen: 'Add the finished task again',
  clear: 'Clear completed tasks',
  reload: 'Reload the page',
  delete: 'Delete the edited task',
}
const title = (a: AppSource) =>
  a.adapter === 'next' ? 'Next.js · TypeScript' : 'React · JavaScript'
export function AppIntro({ pages = false }: { pages?: boolean }) {
  return (
    <aside>
      <h2>Supported projects</h2>
      <p>
        Choose Public URL and try Next.js Todo App or the React example in TodoMVC. Matching public
        forks work when all reviewed files match.
      </p>
      <h3>Task scope</h3>
      <p>
        {pages
          ? 'Add a completed work page to the Next.js app. QA follows the links, reopens tasks and reloads both pages. The duplicate-title workflow is also available.'
          : 'Change how the app handles duplicate titles when adding a task. Editing a title is outside this rule.'}
      </p>
      <h3>What runs locally</h3>
      <p>
        Relay verifies the source and lockfile before installation. The app runs from a production
        build on localhost. No custom scripts or private repositories.
      </p>
    </aside>
  )
}
export function AppRules({
  value,
  change,
  disabled,
  src,
  brief,
  setBrief,
}: {
  value: Version['examples']
  change: (value: Version['examples']) => void
  disabled: boolean
  src: AppSource
  brief: string
  setBrief: (brief: string) => void
}) {
  return (
    <div className="gfPanel">
      <h2>{title(src)}</h2>
      <label>
        What should change?
        <Textarea
          aria-label="What should change?"
          value={brief}
          maxLength={280}
          disabled={disabled}
          onChange={(e) => setBrief(e.target.value)}
          rows={4}
        />
      </label>
      <p>
        Describe which new titles should count as duplicates. Use public examples only. The coding
        agent gets the request and a short reducer excerpt.
      </p>
      <fieldset className="apRules">
        <legend>Browser acceptance</legend>
        <p>
          QA always checks that an identical open task cannot be added twice. Set the other rules
          independently of the first coding attempt.
        </p>
        {switches.map(([key, name, detail], i) => (
          <label key={key}>
            <input
              type="checkbox"
              checked={!!value[i].expected}
              disabled={disabled}
              onChange={(e) =>
                change(
                  value.map((row) =>
                    row.input === key ? { ...row, expected: Number(e.target.checked) } : row,
                  ),
                )
              }
            />
            <span>
              {name}
              <small>{value[i].expected ? detail : disabledRules[i]}</small>
            </span>
          </label>
        ))}
      </fieldset>
      <p>
        Chrome will also add similar tasks, edit, complete, filter, clear and delete them
        {src.adapter === 'next' ? ' and check persistence on reload' : ''}.
      </p>
    </div>
  )
}
const titles = (value: unknown) =>
  Array.isArray(value)
    ? value.length
      ? value.map((t) => '“' + t + '”').join(' · ')
      : 'No tasks'
    : 'Unavailable'
export function AppEvidence({ v, src }: { v: Version; src: AppSource }) {
  const [frame, setFrame] = useState(0)
  const rows = v.report?.branches.flatMap((b) => b.attempts) ?? []
  const names = ['Original', 'Patch', 'Repair']
  const [index, setIndex] = useState<number>()
  const pick = index ?? rows.length - 1,
    show = rows[pick],
    first = rows[0]
  const screenshot = show?.browser?.frames[frame]
  const install = v.report?.install
  if (!first)
    return (
      <>
        <div className="apChecklist">
          {switches.map(([key, name, detail], i) => (
            <div key={key}>
              <strong>{name}</strong>
              <span>{v.examples[i].expected ? 'On' : 'Off'}</span>
              <small>{v.examples[i].expected ? detail : disabledRules[i]}</small>
            </div>
          ))}
        </div>
        <p>
          {title(src)} · Enforce the rule when adding a task. Verify duplicate and similar titles,
          editing, completion, both filters, re-entry, clearing
          {src.adapter === 'next' ? ', reload' : ''} and deletion.
        </p>
        <p>
          The first patch follows the request. A fresh QA session reviews the browser result against
          these rules and sends mismatches back for one repair.
        </p>
      </>
    )
  return (
    <>
      <p>
        QA used the “{v.report?.probe}” scenario in Chrome {first.browser?.chrome}. Expand a step
        for the exact titles observed.
      </p>
      <div
        className="gfMatrix gfCompared apMatrix"
        tabIndex={0}
        role="region"
        aria-label="Business workflow"
      >
        <table>
          <thead>
            <tr>
              <th>Browser action</th>
              {rows.map((row, i) => (
                <th key={i} className={row.passed ? 'gfPass' : ''}>
                  {names[i]}
                  <small>
                    {row.checks.filter((c) => c.passed).length}/{row.checks.length} passed
                  </small>
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {first.checks.map((c, i) => (
              <tr key={c.input}>
                <th scope="row">
                  <details>
                    <summary>{labels[c.input] ?? c.input}</summary>
                    <small>Expected · {titles(c.expected)}</small>
                    {rows.map((a, j) => (
                      <small key={j}>
                        {names[j]} · {titles(a.checks[i].after)}
                      </small>
                    ))}
                  </details>
                </th>
                {rows.map((row, j) => {
                  const pass = row.checks[i].passed
                  return (
                    <td
                      key={j}
                      data-title={names[j]}
                      className={!pass ? 'gfFail' : row.passed ? 'gfPass' : ''}
                    >
                      {pass ? (
                        <>
                          <CheckCircle2 size={14} /> Pass
                        </>
                      ) : (
                        <>
                          <CircleX size={14} /> Fail
                        </>
                      )}
                    </td>
                  )
                })}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <div className="apCapture">
        <h3>Browser evidence</h3>
        <div role="group" aria-label="Build">
          {rows.map((_, i) => (
            <Button
              key={i}
              size="sm"
              aria-pressed={pick === i}
              onClick={() => setIndex(i)}
              variant={pick === i ? 'default' : 'outline'}
            >
              {names[i]}
            </Button>
          ))}
        </div>
        <div role="group" aria-label="Screenshot step">
          {['Repeated spaces', 'After clearing'].map((s, i) => (
            <Button
              size="sm"
              key={s}
              aria-pressed={frame === i}
              onClick={() => setFrame(i)}
              variant={frame === i ? 'secondary' : 'ghost'}
            >
              {s}
            </Button>
          ))}
        </div>
        {screenshot && (
          <Dialog>
            <DialogTrigger asChild>
              <button className="apZoom" aria-label="Enlarge browser capture">
                <img
                  alt={names[pick] + ' in Chrome · ' + labels[screenshot.key]}
                  src={'data:image/png;base64,' + screenshot.png}
                />
                <span>View full size</span>
              </button>
            </DialogTrigger>
            <DialogContent className="relayDialog apFull" showCloseButton={false}>
              <DialogHeader>
                <div>
                  <DialogTitle>
                    {names[pick]} · {labels[screenshot.key]}
                  </DialogTitle>
                  <DialogDescription>
                    {title(src)} · Chrome {show.browser?.chrome}
                  </DialogDescription>
                </div>
                <DialogClose asChild>
                  <Button size="sm">Close</Button>
                </DialogClose>
              </DialogHeader>
              <div className="apPan" tabIndex={0} role="region" aria-label="Full size capture">
                <img alt="Full browser capture" src={'data:image/png;base64,' + screenshot.png} />
              </div>
            </DialogContent>
          </Dialog>
        )}
        <p>
          {names[pick]} · {title(src)} · {((show?.build?.build_ms ?? 0) / 1000).toFixed(1)}s build
        </p>
      </div>
      {install && (
        <details>
          <summary>Installation &amp; build evidence</summary>
          <p>
            {install.installer} · {(install.install_ms / 1000).toFixed(1)}s · {install.packages}{' '}
            lockfile entries
          </p>
          <p>
            Lockfile SHA-256 · <code>{install.lock_sha256}</code>
          </p>
          {rows.map((row, i) => (
            <p key={i}>
              {names[i]} · {row.build?.build_ms} ms · source SHA-256 <code>{row.sha256}</code>
            </p>
          ))}
        </details>
      )}
    </>
  )
}

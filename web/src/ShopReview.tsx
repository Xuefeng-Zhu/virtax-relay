import { useEffect, useState } from 'react'
import {
  ArrowUpRight,
  CheckCircle2,
  CircleX,
  Code2,
  GitBranch,
  Maximize2,
  ShieldCheck,
} from 'lucide-react'
import { Trail } from './components/ui/breadcrumb'
import { Badge } from './components/ui/badge'
import { Button } from './components/ui/button'
import { Dialog, DialogContent, DialogTrigger } from './components/ui/dialog'
import { ModalHeader } from './RelayDialog'
import type { ReviewProps } from './FormTask'
import './shopReview.css'

type Frame = {
  seq: number
  png: string
  sha256: string
  url: string
  text: string
  action: (string | number)[]
}
type Trace = {
  repo: string
  revision: string
  path: string
  finding: { title: string; actual: string; impact: string; expected: string }
  verdict: { pass: boolean; finding: string; why: string }
  before: Frame[]
  after: Frame[]
  turns: Record<
    string,
    { role: 'coding' | 'qa'; raw: string; meta: { model: string; usage: { total_tokens: number } } }
  >
  checks: { input: string; expected: string; before: string; after: string }[]
}
type Props = Pick<
  ReviewProps,
  | 'v'
  | 'id'
  | 'owner'
  | 'grant'
  | 'armed'
  | 'ready'
  | 'busy'
  | 'error'
  | 'history'
  | 'action'
  | 'download'
>
const toPng = (frame: Frame) => 'data:image/png;base64,' + frame.png
function observations(data: Trace) {
  return (
    data.turns.pick ? ['pick', 'quantities', 'inspect'] : ['qa01', 'qa02', 'qa03', 'qa04']
  ).map((tag) => {
    try {
      const entry = JSON.parse(data.turns[tag].raw)
      const detail = entry.observation ?? entry.why
      return typeof detail === 'string' ? detail : 'Observation unavailable'
    } catch {
      return 'Observation unavailable'
    }
  })
}
function Shot({ frame, after, caption }: { frame: Frame; after: boolean; caption: string }) {
  const label = after ? 'After repair' : 'Original'
  const source = toPng(frame)
  return (
    <article className="shopShot">
      <header>
        <b>{label}</b>
        <span>{frame.url.split('/').filter(Boolean).at(-1)}</span>
      </header>
      <Dialog>
        <DialogTrigger asChild>
          <button
            className={'shopCrop ' + (frame.seq >= 6 ? 'basket' : '')}
            type="button"
            aria-label={'Enlarge ' + label + ' screenshot'}
          >
            <img alt="" src={source} />
            <Maximize2 size={15} />
          </button>
        </DialogTrigger>
        <DialogContent className="relayDialog shopZoom" showCloseButton={false}>
          <ModalHeader title={`${label} · Chrome`} description={caption} />
          <div className="body">
            <img src={source} alt={frame.url + ' on ' + label} />
            <code>SHA-256 {frame.sha256}</code>
          </div>
        </DialogContent>
      </Dialog>
      <p>{caption}</p>
    </article>
  )
}

export function ShopReview({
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
}: Props) {
  const [frame, pick] = useState(5)
  const live = v.field_id === 'shopAuto'
  const report = v.report as unknown as Trace & {
    issue: Trace['finding'] & { finding?: string }
    choices: { item: string; first: number; second: number }
    builds: { elapsed_ms: number; tests: number; source_sha256: string }[]
  }
  const snapshot = v.snapshot as unknown as Trace
  const before = v.report?.branches.find((x) => x.name === 'A')?.attempts.at(-1)
  const after = v.report?.branches.find((x) => x.name === 'B')?.attempts.at(-1)
  const rows = (rows?: typeof before) =>
    rows?.checks as unknown as
      { input: string; actual: string; expected: string; passed: boolean }[] | undefined
  const data: Trace = !live
    ? snapshot
    : {
        ...snapshot,
        ...report,
        finding: report.issue,
        checks: (rows(after) ?? []).map((item, i) => ({
          input: item.input,
          expected: item.expected,
          before: rows(before)?.[i]?.actual ?? 'Unavailable',
          after: item.actual,
        })),
      }
  const verified = !!(
    before &&
    !before.passed &&
    after?.passed &&
    after.diff &&
    data.verdict.pass &&
    data.checks.length &&
    data.checks.every((x) => x.after === x.expected)
  )
  const pending = v.stage === 'tested' && verified
  const [images, setImages] = useState<{ key: string; ok: boolean }>()
  const imageKey = JSON.stringify([
    after?.sha256,
    ...data.before.map((f) => f.sha256),
    ...data.after.map((f) => f.sha256),
  ])
  useEffect(() => {
    if (!live || !pending) return
    let active = true
    const attest = async () => {
      for (const frame of [...data.before, ...data.after]) {
        if (!active) return
        const img = new Image()
        img.src = toPng(frame)
        await img.decode()
        const bytes = Uint8Array.from(atob(frame.png), (x) => x.charCodeAt(0))
        const hash = Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256', bytes)), (x) =>
          x.toString(16).padStart(2, '0'),
        ).join('')
        if (hash !== frame.sha256) throw Error('Evidence digest mismatch')
      }
    }
    attest().then(
      () => {
        if (active) setImages({ key: imageKey, ok: true })
      },
      () => {
        if (active) setImages({ key: imageKey, ok: false })
      },
    )
    return () => {
      active = false
    }
  }, [live, pending, imageKey])
  const readable = !live || (images?.key === imageKey && images.ok)
  const complete =
    v.stage === 'selected' && v.selection?.branch === 'B' && v.selection.sha256 === after?.sha256
  const canAct = owner && grant && !busy
  const active = v.stage === 'running' || v.stage === 'queued'
  const sessions = Object.values(data.turns)
  const steps = [
    { id: 3, label: 'First addition' },
    { id: 5, label: 'Over the limit' },
    { id: 6, label: 'Cart total' },
    ...(live ? [{ id: 7, label: 'After reload' }] : []),
  ]
  const reloaded = (side: 'before' | 'after') => {
    const find = (metric: string) => data.checks.find((c) => c.input === 'Reload ' + metric)?.[side]
    const count = find('cart count'),
      subtotal = find('subtotal')
    return count && subtotal ? (
      <span className="shopOutcome">
        {count} {count === '1' ? 'item' : 'items'} · {subtotal} after reload
      </span>
    ) : null
  }
  const describe = (f: Frame) => {
    if (live && f.seq === 5)
      return (
        f.text.split('\n').find((line) => /max 10/i.test(line)) ??
        (f.text.includes('Added ✓')
          ? '“Added ✓” appeared on the second addition.'
          : 'No limit feedback found.')
      )
    if (f.seq === 5)
      return (
        f.text.split('\n').find((line) => line.startsWith('Limit reached:')) ||
        (f.text.includes('Added ✓')
          ? '“Added ✓” appeared even though the cart did not change.'
          : 'Check the captured screen.')
      )
    if (f.seq === 6 || f.seq === 7)
      return 'Subtotal · ' + (f.text.split('Subtotal\n')[1]?.split('\n')[0] ?? 'Unavailable')
    return f.text.includes('Added ✓')
      ? '“Added ✓” appeared after the first addition.'
      : 'Confirmation missing.'
  }
  return (
    <section className="gfPage shopReview">
      <Trail
        items={[
          { label: 'Tasks', href: '#/tasks' },
          { label: 'Shopfront' },
          { label: 'Review · v' + v.number },
        ]}
      />
      <div className="gfHead">
        <div>
          <h1>{live ? 'Check repeated cart additions' : 'Prevent false cart confirmations'}</h1>
          <Badge variant={complete ? 'positive' : pending ? 'warning' : 'neutral'}>
            {complete
              ? 'Approved for export'
              : pending
                ? 'Awaiting your review'
                : active
                  ? 'Verifying evidence'
                  : v.stage === 'review'
                    ? 'Review verification plan'
                    : v.stage === 'approved'
                      ? 'Ready for verification'
                      : 'Needs attention'}
          </Badge>
          <p>
            <GitBranch size={14} />{' '}
            <a
              href={'https://github.com/' + data.repo + '/tree/' + data.revision}
              target="_blank"
              rel="noreferrer"
            >
              {data.repo} <ArrowUpRight size={13} />
            </a>{' '}
            <code>{data.revision.slice(0, 10)}</code> · Next.js · Local Chrome
          </p>
        </div>
      </div>
      {error && (
        <p role="alert" className="gfError">
          {error}
        </p>
      )}
      <div className="shopIntro">
        <b>{live ? 'Unattended run' : 'Real CLI sessions'}</b>
        <span>
          {live ? (
            <>
              {report.choices.item} · {report.choices.first} + {report.choices.second} requested ·{' '}
              {data.checks.filter((x) => x.before === x.expected).length}/{data.checks.length} →{' '}
              {data.checks.filter((x) => x.after === x.expected).length}/{data.checks.length}{' '}
              browser checks · {report.builds[1].tests} Jest tests passed · 110 quantity
              combinations checked
            </>
          ) : (
            'QA explored the store in Chrome. A coding agent repaired the issue. This workspace rechecks saved evidence locally.'
          )}
        </span>
      </div>
      <div className="shopStory">
        <div>
          <CircleX size={17} />
          <div>
            <strong>{live ? 'Original · QA found a problem' : 'QA found a false success'}</strong>
            {live && reloaded('before')}
            <p>
              {live ? (report.issue.finding ?? data.finding.actual) : observations(data).at(-1)}
            </p>
          </div>
        </div>
        <div>
          {verified ? <CheckCircle2 size={17} /> : <CircleX size={17} />}
          <div>
            <strong>
              {live
                ? verified
                  ? 'Repair · QA passed'
                  : 'Repair · Review blocked'
                : 'Retested on the repaired build'}
            </strong>
            {live && reloaded('after')}
            <p>{data.verdict.finding}</p>
          </div>
        </div>
      </div>
      <div className="shopBar">
        <h2>Browser evidence</h2>
        <div role="group" aria-label="Journey step">
          {steps.map((x) => (
            <Button
              type="button"
              size="sm"
              variant={frame === x.id ? 'default' : 'ghost'}
              aria-pressed={frame === x.id}
              key={x.id}
              onClick={() => pick(x.id)}
            >
              {x.label}
            </Button>
          ))}
        </div>
      </div>
      <div className="shopPair" aria-live="polite">
        {[data.before, data.after].map((frames, i) => (
          <Shot key={i} frame={frames[frame]} after={i === 1} caption={describe(frames[frame])} />
        ))}
      </div>
      <div className="shopDetails">
        <details>
          <summary>Compare {data.checks.length} checks</summary>
          <div className="shopRow">
            <b>Check</b>
            <b>Original</b>
            <b>Repair</b>
          </div>
          {data.checks.map((c) => (
            <div className="shopRow" key={c.input}>
              <span>
                {c.input}
                {live && <small className="shopExpected">Expected {c.expected}</small>}
              </span>
              <span data-bad={c.before !== c.expected}>{c.before}</span>
              <span data-bad={c.after !== c.expected}>{c.after}</span>
            </div>
          ))}
        </details>
        {after && (
          <details>
            <summary>
              <Code2 size={15} /> Review patch · {data.path.split('/').at(-1)}
            </summary>
            <pre>
              {after.diff.split('\n').map((line, i) => (
                <span
                  className={
                    line.startsWith('+') ? 'shopAdd' : line.startsWith('-') ? 'shopRemove' : ''
                  }
                  key={i}
                >
                  {line + '\n'}
                </span>
              ))}
            </pre>
            <p>
              Repaired file · SHA-256 <code>{after.sha256}</code>
            </p>
          </details>
        )}
        <details>
          <summary>Agent sessions &amp; verification history</summary>
          <p>
            The QA agent chose the product and quantities from visible controls. The coding agent
            received the defect report and public source. A fresh QA session judged the same actions
            on the rebuilt app.
          </p>
          <p>
            {sessions.filter((t) => t.role === 'qa').length} QA calls ·{' '}
            {sessions.filter((t) => t.role === 'coding').length} coding{' '}
            {data.turns.correct ? 'calls' : 'call'} ·{' '}
            {[...new Set(sessions.map((t) => t.meta.model))].join(', ')} ·{' '}
            {sessions.reduce((n, t) => n + t.meta.usage.total_tokens, 0).toLocaleString()} tokens in
            this trace
          </p>
          <ol>
            {observations(data).map((x, i) => (
              <li key={i}>{x}</li>
            ))}
          </ol>
          <h3>QA feedback to the coding agent</h3>
          <p>
            {data.finding.actual} {data.finding.expected}
          </p>
          {data.turns.correct && (
            <>
              <h3>Automatic correction</h3>
              <p>
                The first proposal failed the code checks and was never built. The correction passed
                the same checks before rebuilding.
              </p>
              <details>
                <summary>Rejected proposal</summary>
                <pre>{data.turns.code.raw}</pre>
              </details>
            </>
          )}
          <h3>Independent retest</h3>
          <p>{data.verdict.why ?? data.verdict.finding}</p>
          <p>
            {live
              ? 'Both builds ran locally. QA judged visible Chrome observations in separate CLI sessions. The coding agent supplied the TypeScript check. Relay applied it to a fixed component and checked the result. No checkout submission.'
              : 'Relay rechecks captured evidence and isolated source files locally. No new model calls or cloud workers. This review covers the browser cart, not payment or server enforcement.'}
          </p>
          {live && (
            <p>
              Run <code>{v.run_id}</code> · original build{' '}
              {Math.round(report.builds[0].elapsed_ms / 1000)}s · repaired build{' '}
              {Math.round(report.builds[1].elapsed_ms / 1000)}s
            </p>
          )}
          <p>
            Source record <code>{v.source_ref}</code>
          </p>
          {history}
        </details>
      </div>
      {v.stage === 'approved' && !armed && owner && grant && (
        <div>
          <p>Confirm this evidence check in the local review terminal.</p>
          <pre>
            verify {id} {v.digest} VERIFY LOCAL EVIDENCE
          </pre>
        </div>
      )}
      {pending && !readable && (
        <p role="status">
          {images?.key === imageKey
            ? 'Browser screenshots could not be verified. Approval is blocked.'
            : 'Checking captured screenshots…'}
        </p>
      )}
      <footer className="shopAction">
        <div>
          <h2>
            <ShieldCheck size={17} />{' '}
            {complete
              ? 'Local draft available'
              : pending
                ? 'Approve this repair?'
                : 'Verify the captured journey'}
          </h2>
          <p>
            {!owner
              ? 'Only a workspace owner can decide.'
              : !grant && !complete
                ? 'Compute authorization is unavailable.'
                : complete
                  ? 'Nothing was published to GitHub.'
                  : pending
                    ? 'Only the verified file ' +
                      after?.sha256.slice(0, 12) +
                      ' will be eligible for a local PR draft. Nothing is published.'
                    : active
                      ? 'Checking file hashes and replay evidence.'
                      : v.stage === 'approved' || v.stage === 'review'
                        ? 'Compare the original and repaired files against saved Chrome evidence. No model calls.'
                        : 'Approval is blocked until the evidence is verified.'}
          </p>
        </div>
        {v.stage === 'review' && (
          <Button variant="default" disabled={!canAct} onClick={() => action('approve')}>
            Approve evidence plan
          </Button>
        )}
        {v.stage === 'approved' && (
          <Button variant="default" disabled={!armed || !canAct} onClick={() => action('run')}>
            Start verification
          </Button>
        )}
        {pending && after && (
          <Button
            variant="default"
            disabled={!canAct || !readable}
            onClick={() => action('select', { branch: 'B', sha256: after.sha256 })}
          >
            Approve patch for export
          </Button>
        )}
        {complete && (
          <Button variant="default" disabled={!ready || busy} onClick={download}>
            Download PR draft
          </Button>
        )}
      </footer>
    </section>
  )
}

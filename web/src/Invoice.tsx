import { EmptyState } from './ui'
import { Button } from './components/ui/button'
import { NativeSelect, NativeSelectOption } from './components/ui/native-select'
import { useState, type ReactNode } from 'react'
import { ArrowRight, ClipboardCheck, Cpu, FileText, ReceiptText } from 'lucide-react'
import type { Detail } from './jobs'
import { type Command, type Operation, type Run } from './model'
import './invoice.css'

type Doc = {
  version: 1 | 2
  invoice_id: string
  po_id: string
  supplier: string
  currency: 'USD'
  lines: {
    sku: string
    invoiced_qty: number
    ordered_qty: number
    invoice_cents: number
    po_cents: number
  }[]
}
type Match = {
  document: Doc
  result: {
    invoice_total: number
    po_total: number
    variance: number
    exceptions: { sku: string; reason: string; variance: number }[]
    decision: string
  }
  sha256: string
  revision: string
  witness: { pid: number; seq: number; proof: string; previous: string; context_sha256: string }
}
type Observation = Omit<Operation, 'result'> & {
  result: (Omit<NonNullable<Operation['result']>, 'state'> & { state?: Match }) | null
}
export type InvoiceRun = Omit<Run, 'task' | 'branches' | 'operations'> & {
  task: 'invoice'
  invoice: { alive: boolean; document: Doc | null; revision: string | null }
  branches: { id: string; name: string; generation: number; state: Match }[]
  operations: Observation[]
}
type InvoiceDetail = Detail<InvoiceRun>
type Props = {
  data: InvoiceDetail
  busy: boolean
  send: (cmd: Command) => void
  children?: ReactNode
  policy: ReactNode
  renderReceipt: (item: Run['receipts'][number]) => ReactNode
}
const dollars = new Intl.NumberFormat('en-US', { style: 'currency', currency: 'USD' })
const money = (cents: number) => dollars.format(cents / 100)
const difference = (cents: number) => (cents > 0 ? '+' : '') + money(cents)

// The worker's observation and the receiver's current document are independent.
// A past receipt remains evidence even after the worker and approval are gone.
export function invoicePlan({ job, run }: InvoiceDetail) {
  const live = run.invoice
  const branch = run.branches.find((b) => b.name === 'main')
  const observations = run.operations.filter(
    (o) => o.status === 'succeeded' && o.result?.state?.document,
  )
  const start = observations.find((o) => o.kind === 'start')?.result?.state
  const current = branch?.state ?? observations.at(-1)?.result?.state
  const receipt = run.receipts.find((r) => r.effect_key === 'po/exception')
  const approval = run.operations.findLast((o) => o.kind === 'approve' && o.status === 'succeeded')
  const unresolved =
    !receipt &&
    (job.actions.includes('reconcile') ||
      run.reservations.some((r) => r.effect_key === 'po/exception' && r.status === 'sent') ||
      run.operations.some(
        (o) =>
          o.kind === 'publish' &&
          ['pending', 'running', 'queued', 'review', 'succeeded'].includes(o.status),
      ))
  const changed = !!current && !!live?.revision && current.revision !== live.revision
  const stale = !!approval && !!live?.revision && approval.params.base_revision !== live.revision
  const available = !!live?.document && !!live.revision
  const binding =
    branch &&
    current &&
    available &&
    live.alive &&
    !changed &&
    live.document?.version === current.document.version &&
    job.status === 'review' &&
    !unresolved &&
    !receipt &&
    run.policy.allowed &&
    run.budget.spent + run.budget.held < run.budget.limit
      ? {
          branch_id: branch.id,
          generation: branch.generation,
          artifact_sha256: current.sha256,
          base_revision: current.revision,
          policy_version: run.policy.version,
        }
      : null
  const approved =
    approval && binding && Object.entries(binding).every(([k, v]) => approval.params[k] === v)
  const approve =
    binding && !approved && job.actions.includes('approve')
      ? { action: 'approve', ...binding }
      : null
  const publish =
    binding && approved && job.actions.includes('publish')
      ? { action: 'publish', ...binding, approval_id: approval.id }
      : null
  const advance =
    job.status === 'paused' &&
    job.actions.includes('advance') &&
    current?.document.version === 1 &&
    live?.document?.version === 1 &&
    live.revision &&
    live.alive &&
    !changed &&
    !receipt &&
    !unresolved
      ? { action: 'advance', base_revision: live.revision }
      : null
  return {
    current,
    start,
    binding,
    receipt,
    unresolved,
    changed,
    stale,
    available,
    approved,
    approve,
    publish,
    advance,
  }
}
type Plan = ReturnType<typeof invoicePlan>

function Lines({ current }: { current: Match }) {
  const { document: doc, result } = current
  return (
    <section className="box invLines" aria-label="Invoice and purchase order">
      <div className="invCaption">
        <h2>
          <FileText />
          {doc.invoice_id}
        </h2>
        <small>{doc.supplier}</small>
      </div>
      <div className="invLine invLabels">
        <span>Item</span>
        <span>Invoiced</span>
        <span>PO · R{doc.version}</span>
        <span>Variance</span>
      </div>
      {doc.lines.map((line) => {
        const exception = result.exceptions.find((e) => e.sku === line.sku)
        return (
          <div key={line.sku} className="invLine">
            <b>{line.sku}</b>
            <span>
              <small>Invoiced</small>
              {line.invoiced_qty} × {money(line.invoice_cents)}
            </span>
            <span>
              <small>PO · R{doc.version}</small>
              {line.ordered_qty} × {money(line.po_cents)}
            </span>
            <strong className={exception ? 'invOver' : 'pass'}>
              {exception ? difference(exception.variance) : 'Match'}
            </strong>
          </div>
        )
      })}
      {result.exceptions.map((ex) => {
        const row = doc.lines.find((r) => r.sku === ex.sku)!
        return (
          <p className="invCause" key={ex.sku}>
            <b>{ex.sku}</b> ·{' '}
            {ex.reason === 'quantity'
              ? row.invoiced_qty + ' invoiced, ' + row.ordered_qty + ' authorized.'
              : money(row.invoice_cents) +
                ' invoiced per unit, ' +
                money(row.po_cents) +
                ' authorized.'}
          </p>
        )
      })}
    </section>
  )
}

function Changes({ previous, next }: { previous: Doc; next: Doc }) {
  if (previous.version === next.version) return null
  return (
    <section className="box invChanges">
      <h2>
        Purchase order · R{previous.version} <ArrowRight /> R{next.version}
      </h2>
      {next.lines.map((line) => {
        const old = previous.lines.find((r) => r.sku === line.sku)
        if (!old) return null
        return (
          <div key={line.sku}>
            {old.ordered_qty !== line.ordered_qty && (
              <p>
                {line.sku} quantity{' '}
                <b>
                  {old.ordered_qty} → {line.ordered_qty}
                </b>
              </p>
            )}
            {old.po_cents !== line.po_cents && (
              <p>
                {line.sku} unit price{' '}
                <b>
                  {money(old.po_cents)} → {money(line.po_cents)}
                </b>
              </p>
            )}
          </div>
        )
      })}
    </section>
  )
}

function Decision({
  data,
  busy,
  send,
  plan,
  renderReceipt,
}: Omit<Props, 'policy'> & { plan: Plan }) {
  const [simulate, setSimulation] = useState('lost_ack')
  const { run, job } = data
  const {
    current,
    receipt,
    advance,
    publish,
    approve,
    approved,
    available,
    stale,
    unresolved,
    changed,
  } = plan
  const can = (action: string) => job.actions.includes(action)
  const live = run.invoice
  const version = current?.document.version
  return (
    <section className="box flPanel invDecision jdDecision" aria-label="Exception decision">
      <h2>
        <ClipboardCheck />
        Exception review
      </h2>
      <p>Independent synthetic receiver</p>
      {available && live.document && <strong>Current PO · R{live.document.version}</strong>}
      {!available && <p role="status">PO unavailable. Approvals and recording are paused.</p>}
      {receipt ? (
        renderReceipt(receipt)
      ) : unresolved ? (
        <>
          <p role="status">
            Awaiting confirmation. Check the original request without sending another exception.
          </p>
          {can('reconcile') && (
            <Button
              className="outline"
              disabled={busy}
              onClick={() => send({ action: 'reconcile' })}
            >
              Look up receipt
            </Button>
          )}
        </>
      ) : (
        <>
          {stale && (
            <p role="status" className="invWarning">
              R1 approval is stale.{' '}
              {changed ? 'Resume to recheck R2.' : 'Review the new exception before approving R2.'}
            </p>
          )}
          {changed && !stale && (
            <p role="status">The purchase order changed. Resume to recalculate.</p>
          )}
          {advance && (
            <Button
              variant="default"
              className="dark"
              disabled={busy}
              onClick={() => send(advance)}
            >
              Change PO to R2
            </Button>
          )}
          {job.status === 'paused' && live?.alive && (
            <p>The Python process is waiting. Resume to check the current purchase order.</p>
          )}
          {job.status === 'review' && !live?.alive && (
            <p role="alert">Worker unavailable. Approval and recording are blocked.</p>
          )}
          {approve && (
            <Button
              variant="default"
              className="dark"
              disabled={busy}
              onClick={() => send(approve)}
            >
              Approve R{version}
            </Button>
          )}
          {approved && (
            <p>
              <b>R{version} approved</b> · Policy v{run.policy.version}
            </p>
          )}
          {publish && (
            <>
              <label>
                Receiver response
                <NativeSelect value={simulate} onChange={(e) => setSimulation(e.target.value)}>
                  <NativeSelectOption value="lost_ack">Drop response · lookup</NativeSelectOption>
                  <NativeSelectOption value="normal">Normal response</NativeSelectOption>
                  <NativeSelectOption value="unknown">Drop response · no lookup</NativeSelectOption>
                </NativeSelect>
              </label>
              <Button
                variant="default"
                className="dark"
                disabled={busy}
                onClick={() => send({ ...publish, simulate })}
              >
                <ReceiptText />
                Record exception
              </Button>
            </>
          )}
          {approved && version === 1 && can('pause') && (
            <p>To test a revision change, pause before recording the exception.</p>
          )}
        </>
      )}
      {current && (
        <details>
          <summary>Revision and result hashes</summary>
          <code>
            Worker R{version} · {current.revision}
          </code>
          <code>Result · {current.sha256}</code>
          {live?.revision && <code>Receiver · {live.revision}</code>}
        </details>
      )}
    </section>
  )
}

function Witness({ data, current, start }: { data: InvoiceDetail; current: Match; start?: Match }) {
  const { witness: w } = current
  const first = start?.witness
  const before = first && first.seq !== w.seq
  return (
    <section className="box invWorker">
      <h2>
        <Cpu />
        Local Python worker
      </h2>
      <p>
        {!data.run.invoice?.alive
          ? 'Last observation'
          : data.job.status === 'paused'
            ? 'Waiting in memory'
            : 'Resident process'}
        {' · '}PID {before && first.pid !== w.pid && first.pid + ' → '}
        {w.pid}
        {' · '}Sequence {before && first.seq + ' → '}
        {w.seq}
      </p>
      {before && first.pid === w.pid && first.context_sha256 === w.context_sha256 && (
        <p>Process ID and invoice context match the first observation.</p>
      )}
      <details>
        <summary>Memory witness</summary>
        <code>Context {w.context_sha256}</code>
        <code>Previous {w.previous}</code>
        <code>Proof {w.proof}</code>
      </details>
    </section>
  )
}

export default function Invoice({ data, busy, send, children, policy, renderReceipt }: Props) {
  const plan = invoicePlan(data)
  const { current, start, changed } = plan
  const next = changed ? data.run.invoice.document : current?.document
  return (
    <>
      {current ? (
        <section className="box invSummary" aria-label="Reconciliation result">
          <div className="invCaption">
            <h2>
              <ReceiptText />
              {current.document.po_id} · R{current.document.version}
            </h2>
            <span>{changed ? 'Last calculation' : 'Worker calculation'} · USD</span>
          </div>
          <div className="invTotals">
            <span>
              Invoice<b>{money(current.result.invoice_total)}</b>
            </span>
            <span>
              Purchase order<b>{money(current.result.po_total)}</b>
            </span>
            <span>
              Variance<b>{difference(current.result.variance)}</b>
            </span>
          </div>
        </section>
      ) : (
        <EmptyState
          className="box"
          icon={<Cpu />}
          title="No worker calculation yet"
          description="Synthetic invoice · No live model calls or payments"
        />
      )}
      <div className="flSplit invLayout">
        <div className="flColumn">
          {current && <Lines current={current} />}
          {current && next && (
            <Changes previous={start?.document ?? current.document} next={next} />
          )}
          {current && start && current.document.version !== start.document.version && (
            <p className="invVariance">
              Variance changed from {difference(start.result.variance)} on R{start.document.version}{' '}
              to {difference(current.result.variance)} on R{current.document.version}.
            </p>
          )}
          {current && <Witness data={data} current={current} start={start} />}
          <section className="box flHistory invEvents">{children}</section>
        </div>
        <div className="flColumn">
          <Decision data={data} busy={busy} send={send} plan={plan} renderReceipt={renderReceipt} />
          {policy}
        </div>
      </div>
    </>
  )
}

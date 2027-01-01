import { useEffect, useRef, useState } from 'react'
import {
  Check,
  CircleCheck,
  CircleX,
  Download,
  FileSpreadsheet,
  Monitor,
  ShieldCheck,
  X,
} from 'lucide-react'
import { Badge } from './components/ui/badge'
import { Button } from './components/ui/button'
import { Tabs, TabsContent, TabsList, TabsTrigger } from './components/ui/tabs'
import {
  Table,
  TableHeader,
  TableBody,
  TableRow,
  TableHead,
  TableCell,
} from './components/ui/table'
import { Dialog, DialogContent } from './components/ui/dialog'
import { ModalHeader } from './RelayDialog'
import { NativeSelect, NativeSelectOption } from './components/ui/native-select'
import { AgentBinding } from './AgentBinding'
import { PathView } from './PathView'
import { PlanChanges, Clarify, type Answer } from './TaskPlan'
import type { Version } from './Workstream'
import previewDocument from '../../server/order_app/index.html?raw'
import { AgentPlan, AgentTrail, ShipmentImpact, probes } from './AgentOrders'
import { orderChecks, reviewEvidence, sampleKey, reviewBranch, ids } from './orderEvidence'
import { FileProof, ShipmentSummary, type Drill } from './OrderFiles'
import './orders.css'

type Scope = 'matching' | 'page'
const criteria: Record<string, [string, string]> = {
  consistency: ['Match both files', 'Compare the exact bytes downloaded from each page.'],
  filter: ['Export shipped orders', 'Filter by Shipped, then download the CSV.'],
  pagination: ['Respect the export scope', 'Go to page 2 and download again.'],
  format: [
    'Export pending orders',
    'Check all expected rows, including Chinese names, quotes and totals.',
  ],
  challenge: ['QA agent challenge', 'Additional browser journey chosen from the approved request.'],
  columns: ['Match the required columns', 'Check the exact header and order.'],
  empty: ['Handle empty results', 'Export with the Cancelled filter.'],
  access: [
    'Viewer access · Shared app',
    'The test viewer can browse. Export is hidden and the API must deny it.',
  ],
  list: ['Keep the order list working', 'Check the order IDs on both pages.'],
}
function explainFailure(expected: unknown, actual: unknown) {
  const want = ids(expected)
  const got = ids(actual)
  if (!want.length || !got.length) return 'Failed'
  const missing = want.filter((id) => !got.includes(id))
  const extra = got.filter((id) => !want.includes(id))
  const changes = [
    missing.length ? 'Missing #' + missing.join(', #') : '',
    extra.length ? 'Extra #' + extra.join(', #') : '',
  ].filter(Boolean)
  return changes.join(' · ') || 'CSV content differs'
}
const describe = (s?: Scope) => (s === 'page' ? 'Current page only' : 'All matching orders')
export function OrderPlan({
  scope,
  change,
  draft,
  revision = false,
}: {
  scope: Scope
  change?: (value: Answer) => void
  draft?: Answer
  revision?: boolean
}) {
  return (
    <div className="ordPlan">
      {change && (
        <>
          <h2>What should the CSV include?</h2>
          <p>
            Three orders have shipped. The first page shows two. What should the admin get when they
            export?
          </p>
        </>
      )}
      {change && (
        <div className="ordChoices">
          {(['matching', 'page'] as const).map((value) => (
            <label key={value}>
              <input
                type="radio"
                name="scope"
                checked={draft?.answer === value}
                onChange={() =>
                  change({
                    answer: value,
                    note: draft?.note ?? '',
                    consistent: value === 'matching' && !!draft?.consistent,
                  })
                }
              />
              <span>
                <strong>{describe(value)}</strong>
                <small>
                  {value === 'page'
                    ? '2 orders on page 1, 1 on page 2'
                    : '3 shipped orders from either page'}
                </small>
              </span>
            </label>
          ))}
        </div>
      )}
      {change && draft && <Clarify answer={draft} change={change} revision={revision} />}
      {draft?.answer !== null && (
        <>
          <div className="ordExpected">
            <FileSpreadsheet size={19} />
            <div>
              <strong>orders-shipped.csv</strong>
              <small>{describe(scope)} · Expected IDs on page 1</small>
            </div>
            <code>1101, 1103{scope === 'matching' ? ', 1105' : ''}</code>
          </div>
          <h2>What Relay will verify</h2>
          {change && (
            <p>6 browser checks per branch{draft?.consistent && ' + 1 derived file comparison'}.</p>
          )}
          <ul>
            {[
              scope === 'page'
                ? 'Only visible orders appear on each export.'
                : 'Exports include every matching order across pages.',
              'The CSV preserves amounts, Chinese names, commas and quotes.',
              'An empty result still downloads a file with column headers.',
              'Viewers can browse orders but cannot export them.',
              'The order list keeps its original pagination.',
            ].map((text) => (
              <li key={text}>
                <Check size={15} />
                {text}
              </li>
            ))}
          </ul>
        </>
      )}
      <p className="ordFine">
        Two fixed implementations · A local browser tests both apps using synthetic orders. No new
        code generation or cloud dispatch.
      </p>
    </div>
  )
}

function Preview({
  id,
  profile,
  version,
  branch,
  close,
  returnTo,
}: {
  id: string
  profile: string
  version: number
  branch: string
  close: () => void
  returnTo: HTMLButtonElement | null
}) {
  const frame = useRef<HTMLIFrameElement>(null)
  const [loaded, setLoaded] = useState(false)
  const dismiss = useRef(close)
  dismiss.current = close
  useEffect(() => {
    const controller = new AbortController()
    async function bridge(e: MessageEvent) {
      if (
        frame.current &&
        e.source === frame.current.contentWindow &&
        e.origin === 'null' &&
        e.data?.kind === 'close-preview'
      ) {
        dismiss.current()
        return
      }
      if (
        !frame.current ||
        e.source !== frame.current.contentWindow ||
        e.origin !== 'null' ||
        e.data?.kind !== 'northwind'
      )
        return
      const [port] = e.ports
      if (!port) return
      const { action, status, role, page } = e.data.query ?? {}
      if (
        !['admin', 'viewer'].includes(role) ||
        !['list', 'export'].includes(action) ||
        !['all', 'shipped', 'pending', 'cancelled'].includes(status) ||
        !Number.isInteger(page) ||
        page < 1 ||
        page > 4
      ) {
        port.postMessage({ code: 400 })
        port.close()
        return
      }
      const query = new URLSearchParams({
        version: String(version),
        branch,
        persona: role,
        page: String(page),
        action,
        status,
      })
      try {
        const res = await fetch('/api/workstreams/' + id + '/orders?' + query, {
          headers: { 'X-Relay-Profile': profile },
          cache: 'no-store',
          signal: controller.signal,
        })
        port.postMessage(res.ok ? await res.json() : { code: res.status })
      } catch {
        port.postMessage({ code: 503 })
      } finally {
        port.close()
      }
    }
    window.addEventListener('message', bridge)
    setLoaded(true)
    return () => {
      controller.abort()
      window.removeEventListener('message', bridge)
    }
  }, [id, profile, version, branch])
  return (
    <Dialog
      open
      onOpenChange={(v) => {
        if (!v) close()
      }}
    >
      <DialogContent
        className="relayDialog ordModal"
        showCloseButton={false}
        onCloseAutoFocus={(event) => {
          event.preventDefault()
          returnTo?.focus({ preventScroll: true })
        }}
      >
        <ModalHeader
          title={`Preview ${branch} · Northwind Orders`}
          description="Replay the verified export settings with sample roles. Export CSV saves a local file."
        />
        <div className="body">
          {loaded && (
            <iframe
              ref={frame}
              sandbox="allow-scripts allow-downloads"
              title={'Order app ' + branch}
              srcDoc={previewDocument.replace(
                '</body>',
                '<script>document.addEventListener("keydown",e=>{if(e.key==="Escape"){e.preventDefault();parent.postMessage({kind:"close-preview"},"*")}})</script></body>',
              )}
            />
          )}
          <Button variant="outline" onClick={close}>
            Back to comparison
          </Button>
        </div>
      </DialogContent>
    </Dialog>
  )
}
type Props = {
  profile: string
  id: string
  v: Version
  previous?: Version
  busy: boolean
  owner: boolean
  editable: boolean
  grant: boolean
  revise: () => void
  select: (branch: string, digest: string) => void
  download: () => void
  downloaded: boolean
  ready: boolean
  hasDraft?: boolean
  conflict?: React.ReactNode
  history: React.ReactNode
}
const files: Record<string, string> = {
  shipped: 'Shipped · Page 1',
  second: 'Shipped · Page 2',
  pending: 'Pending · Page 1',
  empty: 'Cancelled · No results',
}
export function OrderReview({
  profile,
  id,
  v,
  previous,
  busy,
  owner,
  editable,
  grant,
  revise,
  select,
  download,
  downloaded,
  conflict,
  hasDraft,
  ready,
  history,
}: Props) {
  const [preview, setPreview] = useState('')
  const trigger = useRef<HTMLButtonElement | null>(null)
  // Only view coordinates go in this history entry, never CSV text, grants or notes.
  const viewKey = [profile, id, v.digest].join(':')
  const [restored] = useState(() => {
    const view = typeof window === 'undefined' ? null : window.history.state?.orderFile
    if (
      view?.key !== viewKey ||
      !(Object.hasOwn(files, view.sample) || (v.report?.probe && view.sample === 'challenge'))
    )
      return
    const { drill } = view
    if (
      drill &&
      (!['A', 'B'].includes(drill.branch) ||
        !orderChecks(v).includes(drill.key) ||
        sampleKey[drill.key] !== view.sample)
    )
      return
    return { sample: String(view.sample), drill: drill as Drill | undefined }
  })
  const [sample, setSample] = useState(restored?.sample ?? 'shipped')
  const [tab, setTab] = useState(restored ? 'files' : 'review')
  const live = v.blueprint === 'orders_live'
  const probe = v.report?.probe
  const { branches, complete, winners, chosen } = reviewEvidence(v)
  const final = v.stage === 'selected'
  const canSelect = owner && grant && !busy && v.stage === 'tested'
  const first = branches[0].checks[0]
  const [drill, setDrill] = useState<Drill | undefined>(restored?.drill)
  useEffect(() => {
    const current = window.history.state
    if (tab !== 'files' && !current?.orderFile) return
    window.history.replaceState(
      { ...current, orderFile: tab === 'files' ? { key: viewKey, sample, drill } : null },
      '',
    )
  }, [tab, sample, drill, viewKey])
  function jump(key: string) {
    setTab('review')
    setDrill(undefined)
    requestAnimationFrame(() => {
      const target = document.getElementById('order-check-' + key)
      target?.focus({ preventScroll: true })
      target?.scrollIntoView({ block: 'center' })
    })
  }
  function inspect(branch: string, key: string) {
    if (!sampleKey[key]) return
    setDrill({ branch, key })
    setSample(sampleKey[key])
    setTab('files')
  }
  const previewButton = (branch: string) => (
    <Button
      size="sm"
      variant="outline"
      onClick={(event) => {
        trigger.current = event.currentTarget
        setPreview(branch)
      }}
    >
      <Monitor size={14} />
      Preview {branch}
    </Button>
  )
  return (
    <section className="ordReview" data-live={live}>
      <div className="orderLead">
        <div className="ordTop">
          <h2>Shipped orders · {describe(v.scope)}</h2>
          <Button
            size="sm"
            variant="link"
            onClick={() => {
              setTab('plan')
              requestAnimationFrame(() =>
                document
                  .querySelector<HTMLElement>('.ordReview [role=tabpanel][data-state=active]')
                  ?.focus(),
              )
            }}
          >
            Spec v{v.number} · View decision →
          </Button>
        </div>
        <ShipmentSummary branches={branches} inspect={inspect} />
        {live && complete && <ShipmentImpact v={v} />}
        {!complete && (
          <p className="ordBad" role="alert">
            Required evidence is incomplete. Check the observations below.
          </p>
        )}
      </div>
      {live && <AgentBinding pair={v.agents} pinned />}
      {conflict}
      <div className="ordDecision">
        {chosen ? (
          <CircleCheck className="ordGood" size={22} />
        ) : (
          <CircleX className="ordBad" size={22} />
        )}
        <div>
          <h2>
            {!complete || (final && (!ready || !chosen))
              ? 'Result needs investigation'
              : final && ready
                ? 'Branch ' + chosen?.name + ' selected'
                : chosen
                  ? live
                    ? 'Patch verified · Awaiting your approval'
                    : 'Branch ' + chosen.name + ' meets the approved scope'
                  : 'No candidate meets this plan'}
          </h2>
          <p>
            {final && (!ready || !chosen)
              ? 'The recorded selection could not be verified. Export is locked.'
              : final
                ? (downloaded ? 'Download requested. ' : '') +
                  'Local PR draft and runnable app. Nothing was published.'
                : !grant
                  ? 'Your compute grant changed. Revise the plan before selecting a result.'
                  : !owner
                    ? 'Only the workspace owner can select a result for export.'
                    : live
                      ? v.brief
                      : 'Spec v' +
                        v.number +
                        ' · ' +
                        describe(v.scope) +
                        ' · Expected IDs on page 1: ' +
                        first?.expected}
          </p>
          {chosen?.result && (
            <code title={chosen.result.sha256}>
              exporter.py · SHA-256 {chosen.result.sha256.slice(0, 12)}
            </code>
          )}
        </div>
        <div className="ordActions">
          {editable && !['held', 'running', 'queued'].includes(v.stage) && (
            <Button variant="outline" onClick={revise} disabled={busy}>
              {hasDraft ? 'Resume draft' : 'Revise spec'}
            </Button>
          )}
          {final && ready && chosen ? (
            <Button variant="default" onClick={download} disabled={busy}>
              <Download />
              Download PR draft
            </Button>
          ) : (
            !final &&
            winners.map((b) => (
              <Button
                variant="default"
                disabled={!canSelect}
                key={b.name}
                onClick={() => b.result && select(b.name, b.result.sha256)}
              >
                <ShieldCheck />
                {live ? 'Approve patch for export' : 'Select ' + b.name + ' for export'}
              </Button>
            ))
          )}
        </div>
      </div>
      <Tabs
        value={tab}
        onValueChange={(next) => {
          setTab(next)
          setDrill(undefined)
        }}
      >
        <TabsList aria-label="Order task results">
          <TabsTrigger value="review">Review</TabsTrigger>
          {live && <TabsTrigger value="agents">Agent activity</TabsTrigger>}
          <TabsTrigger value="files">CSV files</TabsTrigger>
          <TabsTrigger value="changes">Changes</TabsTrigger>
          <TabsTrigger value="plan">Plan</TabsTrigger>
          <TabsTrigger value="runs">Runs</TabsTrigger>
        </TabsList>
        <TabsContent value="review">
          <div className="ordTop">
            <h2>Business acceptance</h2>
            <Button variant="link" size="sm" onClick={() => setTab('files')}>
              Inspect downloaded files →
            </Button>
          </div>
          <div className="ordGrid">
            <Table aria-label="Business acceptance">
              <TableHeader>
                <TableRow>
                  <TableHead>Customer journey</TableHead>
                  {branches.map((b) => (
                    <TableHead key={b.name} data-winner={b.passed}>
                      <div className="ordBranch">
                        <strong>
                          {live
                            ? b.name === 'A'
                              ? 'Existing app · A'
                              : 'Agent patch · B'
                            : 'Branch ' + b.name}
                        </strong>
                        {b.complete && previewButton(b.name)}
                      </div>
                    </TableHead>
                  ))}
                </TableRow>
              </TableHeader>
              <TableBody>
                {orderChecks(v).map((key, i) => {
                  const want = branches.find((b) => b.checks[i].expected)?.checks[i].expected
                  return (
                    <TableRow key={key} tabIndex={-1} id={'order-check-' + key}>
                      <TableCell>
                        <strong>
                          {key === 'challenge' && probe
                            ? 'QA · ' + probes[probe]
                            : criteria[key][0]}
                        </strong>
                        <small>
                          {live && key === 'format' && !v.columns?.includes('customer')
                            ? 'Check requested fields and totals.'
                            : criteria[key][1]}
                        </small>
                        {want && (
                          <span className="ordWant">
                            Expected <code>{want}</code>
                          </span>
                        )}
                      </TableCell>
                      {branches.map((b) => {
                        const check = b.checks[i]
                        const good = check.state === 'Passed'
                        const label =
                          check.state !== 'Failed'
                            ? check.state
                            : key === 'consistency'
                              ? 'Different bytes'
                              : key === 'columns'
                                ? 'Wrong column order or fields'
                                : explainFailure(check.expected, check.actual)
                        return (
                          <TableCell key={b.name} data-winner={b.passed}>
                            <div className="cellResult">
                              <span className={good ? 'ordGood' : 'ordBad'}>
                                {good ? <Check size={14} /> : <X size={14} />} <span>{label}</span>
                              </span>
                              {check.file && (
                                <Button
                                  variant="link"
                                  size="sm"
                                  onClick={() => inspect(b.name, key)}
                                  aria-label={'Inspect ' + b.name + ' · ' + criteria[key][0]}
                                >
                                  File ↗
                                </Button>
                              )}
                            </div>
                            <code>{check.actual ?? 'No verifiable observation'}</code>
                          </TableCell>
                        )
                      })}
                    </TableRow>
                  )
                })}
              </TableBody>
            </Table>
          </div>
          <p className="ordFine">
            {complete
              ? v.guidance?.consistent
                ? '6 browser checks and 1 derived file comparison per branch.'
                : 'Chromium checked the downloaded files against the synthetic order records.'
              : 'Some required checks or files are missing or unreadable. Selection and export are locked.'}{' '}
            Viewer access and list behavior are browser observations. No production data.
          </p>
        </TabsContent>
        {live && (
          <TabsContent value="agents">
            <AgentTrail v={v} />
            <p className="ordFine">
              The two agents used separate sessions. Browser checks run locally. Source isolation
              was checked after browser QA. No GitHub changes.
            </p>
          </TabsContent>
        )}
        <TabsContent value="files">
          <div className="ordTop">
            <h2>{drill?.key === 'consistency' ? 'File equality' : 'Actual CSV downloads'}</h2>
            {drill?.key !== 'consistency' && (
              <NativeSelect
                aria-label="CSV sample"
                value={sample}
                onChange={(e) => {
                  setDrill(undefined)
                  setSample(e.target.value)
                }}
              >
                {Object.entries(probe ? { ...files, challenge: probes[probe] } : files).map(
                  ([key, title]) => (
                    <NativeSelectOption key={key} value={key}>
                      {title}
                    </NativeSelectOption>
                  ),
                )}
              </NativeSelect>
            )}
          </div>
          <FileProof branches={branches} sample={sample} drill={drill} />
          <Button variant="outline" size="sm" onClick={() => jump(drill?.key ?? 'filter')}>
            Back to check
          </Button>
        </TabsContent>
        <TabsContent value="changes">
          {(v.report!.branches ?? [])
            .flatMap((b) =>
              (b.attempts ?? []).map((result, i) => ({
                name: b.name,
                result,
                i,
                proof: reviewBranch(
                  {
                    ...v,
                    report: { ...v.report!, branches: [{ name: b.name, attempts: [result] }] },
                  },
                  b.name,
                ),
              })),
            )
            .sort((a, b) => (live ? b.name.localeCompare(a.name) || b.i - a.i : 0))
            .map(({ name, result, i, proof }) => (
              <section key={name + i} className="ordSample">
                <div className="ordTop">
                  <b>
                    {live ? (name === 'A' ? 'Baseline' : 'Patch ' + (i + 1)) : 'Branch ' + name} ·
                    exporter.py
                  </b>
                  <Badge variant={proof.passed ? 'positive' : 'warning'}>
                    {proof.passed ? 'Verified' : proof.complete ? 'Failed' : 'Unverified'}
                  </Badge>
                </div>
                <pre>
                  {(result.diff || result.source || '').split('\n').map((line, i) => (
                    <span key={i} data-line={line[0]}>
                      {line + '\n'}
                    </span>
                  ))}
                </pre>
              </section>
            ))}
        </TabsContent>
        <TabsContent value="plan">
          <PlanChanges v={v} previous={previous} inspect={jump} />
          {live ? (
            <AgentPlan brief={v.brief!} columns={v.columns!} />
          ) : (
            <OrderPlan scope={v.scope!} />
          )}
          <p>
            Approved by {v.approved_by} · {v.pool_id} generation {v.pool_generation} · Spec v
            {v.number}
          </p>
          <code>{v.digest}</code>
        </TabsContent>
        <TabsContent value="runs">
          {v.guidance?.consistent && (
            <p className="ordFine">
              The graph counts 6 browser checks per branch. File equality is derived separately from
              the two downloads.
            </p>
          )}
          {complete ? (
            <PathView v={v} />
          ) : (
            <p>Branch diagram unavailable until the evidence can be read.</p>
          )}
          {history}
        </TabsContent>
      </Tabs>
      {preview && (
        <Preview
          branch={preview}
          profile={profile}
          id={id}
          version={v.number}
          returnTo={trigger.current}
          close={() => setPreview('')}
        />
      )}
    </section>
  )
}

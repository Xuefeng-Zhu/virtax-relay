import { useEffect, useRef, useState, type ReactNode } from 'react'
import { ArrowLeft, ExternalLink } from 'lucide-react'
import { Button } from './components/ui/button'
import { NativeSelect } from './components/ui/native-select'
import { Textarea } from './components/ui/textarea'
import { ErrorState, EmptyState } from './ui'
import { ConfirmScope } from './RelayDialog'
import { Head, Facts, Read, Refresh, Status } from './HubShared'
import { HubPreview } from './HubPreview'
import {
  api, label, link, query, useCreate, useHub, useRead, version,
  type Candidate, type CandidateQA, type Detail, type Project, type Item,
} from './hubApi'

type RecordType = 'tasks' | 'incidents' | 'deployments'
const actionLabels = {
  plan: 'Start planning', approve_plan: 'Approve plan', steer: 'Send instruction',
  share_preview: 'Share preview', accept: 'Accept candidate', open_pr: 'Open pull request',
  check_pr: 'Check pull request', approve_deployment: 'Approve deployment',
  approve_compensation: 'Approve compensation', close: 'Close incident',
  revise: 'Revise plan', archive: 'Abandon and archive', resume: 'Resume', suspend: 'Suspend',
  sync: 'Sync Development Base',
}
type Action = keyof typeof actionLabels
const requiresReview: Action[] = ['accept', 'approve_deployment', 'approve_compensation']
const candidateActions: Action[] = ['accept', 'share_preview', 'open_pr']
const allowed: Record<RecordType, Action[]> = {
  tasks: ['plan', 'approve_plan', 'steer', 'share_preview', 'accept', 'open_pr', 'check_pr',
    'revise', 'archive', 'resume', 'suspend', 'sync'],
  incidents: ['approve_compensation', 'close'],
  deployments: ['approve_deployment'],
}

function SafeLink({ url, children }: { url?: string; children: ReactNode }) {
  if (!url || !URL.canParse(url, location.origin)) return null
  const target = new URL(url, location.origin)
  if (target.username || target.password || (target.protocol !== 'https:' && target.origin !== location.origin)) return null
  return <Button asChild><a href={target.href} target="_blank" rel="noopener noreferrer">
    {children}<ExternalLink size={14} />
  </a></Button>
}

export function HubDetail({ project, section, id, environment }: {
  project: Project; section: RecordType; id: string; environment?: Item
}) {
  const path = api(project, section) + '/' + id
  const detail = useRead<Detail>(path, true)
  const { route } = useHub()
  const target = route.params.get('version')
  return <>
    <a className="hubBack" href={query(link(project.id, section), { env: environment?.id })}>
      <ArrowLeft size={16} />{label(section)}
    </a>
    <Read result={detail} name={label(section)}>{(record) => {
      if (record.id !== id || (record.project_id && record.project_id !== project.id) ||
          (environment && record.environment_id !== environment.id)) {
        return <ErrorState title="Record unavailable in this scope" />
      }
      const changed = target !== null && String(record.version) !== target
      return <RecordPanel {...{ project, record, section, path, changed, environment }} refresh={detail.refresh} />
    }}</Read>
  </>
}

function RecordPanel({ project, record, section, path, changed, environment, refresh }: {
  project: Project; record: Detail; section: RecordType; path: string; changed: boolean; environment?: Item; refresh: () => void
}) {
  const { route, reviews, refresh: reload } = useHub()
  const { id, name, version: revision, status, reason, description } = record
  const [selected, select] = useState(route.params.get('candidate') || '')
  const current = selected || record.candidate_id
  const candidate = record.candidates?.find((c) => c.id === current)
  const historical = !!current && (current !== record.candidate_id || !candidate)
  const reviewKind = { tasks: 'task', incidents: 'compensation', deployments: 'deployment' }[section]
  const review = reviews.find((r) => r.kind === reviewKind && r.project_id === project.id &&
    r.version === revision && r.target_id === id &&
    (!route.params.has('review') || route.params.get('review') === r.id))
  const actions = changed || historical ? [] : allowed[section].filter((a) =>
    record.actions?.includes(a) && (!requiresReview.includes(a) || !!review) &&
    (!candidateActions.includes(a) || !!candidate?.digest))
  const details = <Facts data={[
    ['Record version', version(revision)],
    ['Service', record.service_id && <a href={link(project.id, 'services', record.service_id)}>
      {record.service_name || record.service_id}</a>],
    ['Environment', record.environment_id ?
      <a href={link(project.id, 'environments', record.environment_id)}>
        {environment?.name || record.environment_name || record.environment_id}</a> :
      status === 'backlog' ? 'Allocated at planning' : undefined],
    ['Last update', record.updated_at],
    ...(record.expires_at ? [['Retained until', record.expires_at] as [string, string]] : []),
  ]} />
  const timeline = <section className="hubTimeline">
    <h3>Activity</h3>
    {record.events?.length ? <ol>{record.events.map((event, index) => (
      <li key={index}><time>{event.timestamp}</time>{event.message}</li>
    ))}</ol> : <p className="hubNote">No recorded events</p>}
  </section>
  const controls = actions.length > 0 ? <Actions {...{ actions, section, path, record, project, environment, candidate }}
    reviewId={review?.id} done={() => {
      const next = query(link(project.id, section, id), { env: environment?.id })
      if (location.hash === next) reload()
      else location.hash = next
    }} /> : null
  return <>
    <Head title={name} note={reason || description}><Status value={status} />
      <Refresh name="Record" onClick={refresh} />
    </Head>
    {record.next_deployment && <Button asChild><a href={query(link(project.id, 'deployments', record.next_deployment), {env:'prod'})}>View deployment</a></Button>}
    {record.next_incident && <Button asChild><a href={link(project.id, 'incidents', record.next_incident)}>View shipment incident</a></Button>}
    {section === 'tasks' && record.source_blocked && <p className="hubNote">
      <a href={link(project.id, 'settings')}>Review repository access in project settings</a>
    </p>}
    {changed && <ErrorState compact title="This version is no longer current"
      description="The record has changed. Return to the list to review its current version." />}
    {route.params.has('review') && !controls && !changed &&
      <p className="hubNote">Read-only review. No decision has been submitted.</p>}
    {section === 'tasks' ?
      <TaskDesk {...{ project, record, details, controls, timeline, candidate, historical, changed, select, current }} /> :
      <>
        {section === 'incidents' ?
          <div className="hubImpact">
            <section><h2>Production recovery</h2><strong>{label(record.recovery || 'Unknown')}</strong>
              <p>Current {version(record.production_version)} · Incident {version(record.incident_version)}</p>
              {record.severity && <Status value={record.severity} />}</section>
            <section><h2>Repair</h2>{record.linked_task ?
              <Button asChild><a href={link(project.id, 'tasks', record.linked_task)}>Open repair task</a></Button> :
              <p>No linked task</p>}</section>
            <section><h2>Compensation</h2>
              <div className="hubTools">
                <strong>{record.compensation_count == null ? 'Scope unknown' : record.compensation_count + ' records'}</strong>
                {record.compensation_status && <Status value={record.compensation_status} />}
              </div>
              <p>Review past transactions separately from production recovery.</p></section>
          </div> :
          <Facts data={[['Previous revision', record.from_version], ['Target revision', record.revision_id],
            ['Source image', record.source_ref]]} />}
        {details}
        <h2>{section === 'incidents' ? 'Investigation evidence' : 'Deployment evidence'}</h2>
        {record.evidence?.length ? <ul>{record.evidence.map((line, i) => <li key={i}>{line}</li>)}</ul> :
          <p className="hubNote">No evidence available for this record.</p>}
        {section === 'incidents' && <p className="hubNote">{record.resolved
          ? 'Closure checks complete.' : 'Closure requires checks on the original failure, new orders and past transactions.'}</p>}
        {controls}
        {timeline}
      </>}
  </>
}

function Actions({ actions, record, project, section, path, candidate, reviewId, environment, done }: {
  actions: Action[]; record: Detail; project: Project; section: RecordType; path: string
  candidate?: Candidate; reviewId?: string; environment?: Item; done: () => void
}) {
  const send = useCreate(path + '/actions')
  const { drafts, directory } = useHub()
  const { version: revision, environment_id, run_id, branch_id } = record
  const key = [directory.user.id, path, revision, run_id, branch_id, candidate?.id, candidate?.digest,
    environment_id, reviewId].join('|')
  const [confirm, prepare] = useState<{ name: Action; key: string }>()
  const [draft, edit] = useState({ key, text: drafts.get(key) || '' })
  const composing = useRef(false)
  const action = confirm?.name
  const invalid = confirm && (confirm.key !== key || !actions.includes(confirm.name))
  const previousDraft = draft.key !== key && !!draft.text
  function execute(name: Action) {
    if (!actions.includes(name) || invalid || send.disabled || composing.current) return
    const steer = name === 'steer'
    if (steer && (draft.key !== key || !draft.text.trim())) return
    void send.submit({
      action: name, version: revision,
      candidate_id: candidateActions.includes(name) ? candidate?.id : undefined,
      review_id: requiresReview.includes(name) ? reviewId : undefined,
      environment_id: section === 'deployments' ? environment_id : undefined,
      message: steer ? draft.text.trim() : undefined,
    }, (id) => {
      if (id !== record.id) return
      if (steer) drafts.delete(key)
      done()
    })
  }
  return <div className="hubActions">
    {actions.includes('steer') && <>
      <h3>Steer</h3>
      <p className="hubNote">{run_id || 'Current run'} · {branch_id || 'Current branch'} · {version(revision)}</p>
      {previousDraft && <p role="alert">The target changed. Check the new run before sending another instruction.</p>}
      <Textarea aria-label="Instruction" maxLength={4000} disabled={send.disabled}
        value={draft.key === key ? draft.text : drafts.get(key) || ''}
        onCompositionStart={() => { composing.current = true }}
        onCompositionEnd={() => { composing.current = false }}
        onChange={(e) => {
          const text = e.target.value
          drafts.set(key, text)
          edit({ key, text })
        }} />
      <Button disabled={send.disabled || draft.key !== key || !draft.text.trim()} onClick={() => execute('steer')}>
        Send instruction
      </Button>
    </>}
    <div className="hubTools">
      {actions.filter((a) => a !== 'steer').map((name) => <Button key={name} disabled={send.disabled}
        variant={requiresReview.includes(name) ? 'default' : 'outline'}
        onClick={() => prepare({ name, key })}>{actionLabels[name]}</Button>)}
    </div>
    {send.error && <p role="alert">{send.error}</p>}
    {action && <ConfirmScope title={actionLabels[action]} description={project.name + ' · ' + record.name}
      action={'Confirm ' + actionLabels[action].toLowerCase()} disabled={!!invalid || send.disabled}
      onCancel={() => prepare(undefined)} onConfirm={() => execute(action)}>
      <Facts data={[
        ['Version', version(revision)], ['Service', record.service_name || record.service_id],
        ['Environment', environment?.name || record.environment_name || environment_id || 'Not allocated'],
        ...(candidate ? [['Candidate', version(candidate.version)], ['Build', candidate.digest]] as [string, string][] : []),
        ...(candidate?.qa && action && candidateActions.includes(action) ? [
          ['QA results', qaSummary(candidate.qa)], ['Source point', candidate.qa.source_point],
        ] as [string, string][] : []),
        ...(action === 'approve_compensation' ? [['Affected records', String(record.compensation_count ?? 'Unknown')]] as [string, string][] : []),
        ...(section === 'deployments' ? [
          ['Target revision', record.revision_id ?? 'Unknown'], ['Source image', record.source_ref ?? 'Unknown'],
        ] as [string, string][] : []),
      ]} />
      {action === 'revise' && <p>Return to plan review. This build and its existing preview stay available.
        Approve the plan separately to start another candidate.</p>}
      {action === 'archive' && <p>This ends work on the task. Relay will keep its workspace until the
        required snapshots are verified.</p>}
      {action === 'sync' && <p>Sync this suspended task from {version(record.base_version)} to the latest
        Development Base. If a conflict blocks the sync, Relay keeps the original suspended workspace.</p>}
      {invalid && <p role="alert">The target changed. Close and review again.</p>}
      {send.error && <p role="alert">{send.error}</p>}
    </ConfirmScope>}
  </div>
}

function Archive({ project, record }: { project: Project; record: Detail }) {
  const { archives = [], restores = [] } = record
  const { refresh } = useHub()
  const restore = useCreate(api(project, 'tasks') + '/' + record.id + '/restore')
  const [source, select] = useState('')
  const [confirmation, confirm] = useState<string>()
  const chosen = archives.find((a) => a.environment_id === source)
  const binding = chosen && JSON.stringify([record.id, record.version, chosen.environment_id, chosen.expires_at])
  const blocked = !chosen || binding !== confirmation || restore.disabled
  if (!archives.length && !restores.length) return null
  return <section>
    <h3>Archived environments</h3>
    {archives.length > 0 && project.role !== 'viewer' && <>
      <p className="hubNote">Restore one independent copy. The original task and review links stay unchanged.</p>
      <div className="hubTools">
        <NativeSelect value={chosen?.environment_id ?? ''} onChange={(e) => select(e.target.value)}
          disabled={restore.disabled} aria-label="Archived environment">
          <option value="">Choose an environment</option>
          {archives.map((a) => <option key={a.environment_id} value={a.environment_id}>
            {a.kind === 'task' ? 'Development' : 'Preview'} · {a.name}
          </option>)}
        </NativeSelect>
        <Button disabled={!chosen || restore.disabled} onClick={() => confirm(binding)}>Restore copy</Button>
      </div>
      {chosen && <p className="hubNote">Available until <time>{chosen.expires_at}</time></p>}
    </>}
    {confirmation && <ConfirmScope title="Restore copy" description={project.name + ' · ' + record.name}
      action="Confirm restore copy" disabled={blocked} onCancel={() => confirm(undefined)}
      onConfirm={() => {
        if (blocked || !chosen) return
        void restore.submit({ environment_id: chosen.environment_id }, refresh)
      }}>
      {chosen && binding === confirmation ?
        <Facts data={[['Archive', chosen.name], ['Type', label(chosen.kind)], ['Available until', chosen.expires_at]]} /> :
        <p role="alert">The archive has changed. Refresh the task before restoring.</p>}
      {restore.error && <p role="alert">{restore.error}</p>}
    </ConfirmScope>}
    {restores.map((copy) => {
      const original = archives.find((a) => a.environment_id === copy.archive_source)
      const title = original ? (original.kind === 'task' ? 'Development' : 'Preview') +
        ' · ' + original.name : copy.name
      return <div className="hubTools hubRestored" key={copy.id}>
        <a href={link(project.id, 'environments', copy.environment_id)}>
          {title} · {copy.environment_id.slice(-8)}
        </a>
        <Status value={copy.status} />
      </div>
    })}
  </section>
}

const checks = [
  ['original_reproduced', 'Original issue reproduced'],
  ['postgres', 'PostgreSQL'],
  ['redis', 'Redis'],
  ['worker', 'Worker'],
  ['page', 'Page'],
  ['migration', 'Migration'],
  ['tests', 'Regression tests'],
] as const

function qaSummary(qa: CandidateQA) {
  if (qa.state === 'pending' || qa.state === 'unverified') return label(qa.state)
  const count = checks.filter(([key]) => qa.checks[key] === true).length
  return count + ' of ' + checks.length + ' passed'
}

function CandidateChecks({ qa, tests }: Pick<Candidate, 'qa' | 'tests'>) {
  return <>
    <section aria-label="QA results">
      <h3>QA results{qa && ' · ' + qaSummary(qa)}</h3>
      {!qa || qa.state === 'pending' ? <p className="hubNote">No results recorded yet.</p> :
        qa.state === 'unverified' ? <p className="hubNote">Relay could not verify this build against the original QA run.
          Test a new candidate before approval.</p> : <>
          <ul className="hubChecks">
            {checks.map(([key, name]) => {
              const result = qa.checks[key]
              return <li key={key}><span>{name}</span>
                {typeof result === 'boolean' ? <Status value={result ? 'passed' : 'failed'} /> : <small>No result</small>}
              </li>
            })}
          </ul>
          <Facts data={[['Service version', version(qa.service_version ?? undefined)], ['Source point', qa.source_point]]} />
        </>}
    </section>
    <section aria-label="Planned tests">
      <h3>Planned tests</h3>
      {tests?.length ? <ul>{tests.map((t, i) => <li key={i}>{t}</li>)}</ul> :
        <p className="hubNote">No tests listed for this build.</p>}
    </section>
  </>
}

function MergeResult({ result }: { result: Detail['integration'] }) {
  if (!result) return <p className="hubNote">No verified integration result yet.</p>
  return <section aria-label="Latest merge check">
    <Facts data={[
      ['Integration', <Status value={result.status} />],
      ['Base commit', <code title={result.base_sha}>{result.base_sha.slice(0, 10)}</code>],
      ['PR commit', <code title={result.head_sha}>{result.head_sha.slice(0, 10)}</code>],
      ['Checked', <time dateTime={result.checked_at}>{new Date(result.checked_at).toLocaleString()}</time>],
    ]} />
    <p className="hubNote">GitHub branch protection has not been verified.</p>
  </section>
}

type Pane = 'Agent' | 'Preview' | 'Changes' | 'Tests'
function TaskDesk({ project, record, details, controls, timeline, candidate, historical, changed, current, select }: {
  project: Project; record: Detail; details: ReactNode; timeline: ReactNode; controls: ReactNode
  candidate?: Candidate; historical: boolean; changed: boolean; current?: string | null; select: (id: string) => void
}) {
  const compact = () => window.matchMedia('(max-width: 879px)').matches
  const [small, setSmall] = useState(compact)
  const [pane, setPane] = useState<Pane>(small ? 'Agent' : 'Preview')
  useEffect(() => {
    const media = window.matchMedia('(max-width: 879px)')
    const update = () => {
      setSmall(media.matches)
      if (!media.matches) setPane((p) => p === 'Agent' ? 'Preview' : p)
    }
    media.addEventListener('change', update)
    return () => media.removeEventListener('change', update)
  }, [])
  const tabs: Pane[] = small ? ['Agent', 'Preview', 'Changes', 'Tests'] : ['Preview', 'Changes', 'Tests']
  const header = <div className="hubTools hubPanes" role="group" aria-label="Task view">
    {tabs.map((name) => <Button key={name} size="sm" variant={name === pane ? 'secondary' : 'ghost'}
      aria-pressed={name === pane} onClick={() => setPane(name)}>{name}</Button>)}
  </div>
  const selected = candidate && query(link(project.id, 'tasks', record.id), { candidate: candidate.id })
  return <>
    {small && header}
    <div className="hubDesk">
      <section className="hubPanel" hidden={small && pane !== 'Agent'}>
        <h2>Agent</h2>
        {details}
        <h3>Plan</h3>
        <p className="hubNote">{record.plan || record.reason || 'No plan recorded.'}</p>
        {record.base_version && <p>Development Base · {version(record.base_version)}</p>}
        {controls}
        {!historical && !changed && <Archive {...{ project, record }} />}
        <h3>Delivery</h3>
        <p className="hubNote">{record.pr_status || 'No pull request recorded'}</p>
        <SafeLink url={record.pr_url}>View pull request</SafeLink>
        {!historical && !changed && record.status === 'pr_open' && <MergeResult result={record.integration} />}
        {timeline}
      </section>
      <section className="hubPanel" hidden={small && pane === 'Agent'}>
        {!small && header}
        <div className="hubTools">
          {!!record.candidates?.length && <NativeSelect aria-label="Candidate" value={current || ''}
            onChange={(e) => select(e.target.value)}>
            {(!candidate || !current) && <option disabled value={current || ''}>Select a candidate</option>}
            {record.candidates.map((c) => <option key={c.id} value={c.id}>{version(c.version)} · {label(c.status)}</option>)}
          </NativeSelect>}
          {selected && <a href={selected}>Link to this build</a>}
          {historical && <Button onClick={() => {
            select('')
            location.hash = link(project.id, 'tasks', record.id)
          }}>Return to current task</Button>}
        </div>
        {historical && <p role="status">Historical build. Decisions are disabled.</p>}
        {candidate ? <>
          <Facts data={[['Version', version(candidate.version)], ['Build', candidate.digest], ['Status', <Status value={candidate.status} />]]} />
          {candidate.reason && <p className="hubNote">{candidate.reason}</p>}
        </> : <EmptyState compact title={current ? 'Candidate unavailable' : 'No candidate yet'} />}
        {pane === 'Preview' && <HubPreview {...{ project, record, candidate }} />}
        {pane === 'Changes' && <pre tabIndex={0}>{candidate?.diff || 'No diff available for this build.'}</pre>}
        {pane === 'Tests' && candidate && <CandidateChecks qa={candidate.qa} tests={candidate.tests} />}
      </section>
    </div>
  </>
}

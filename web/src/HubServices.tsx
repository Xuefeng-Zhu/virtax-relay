import { useEffect, useRef, useState } from 'react'
import { ArrowLeft, Database, ExternalLink, Layers, List, Maximize2, Network, Plus, Server, X } from 'lucide-react'
import { Badge } from './components/ui/badge'
import { Button } from './components/ui/button'
import { Input } from './components/ui/input'
import { NativeSelect } from './components/ui/native-select'
import { ConfirmScope, Modal } from './RelayDialog'
import { EmptyState, ErrorState } from './ui'
import {
  api, label, link, query, returnFocus, useCreate, useHub, useRead, version,
  type Item, type Project, type Source, type Logs, type SnapshotCoverage, type ServiceTelemetry,
} from './hubApi'
import { Facts, Head, Read, Refresh, Rows, Status, Submit } from './HubShared'
import { HubDetail } from './HubDetail'
import { NewTask } from './HubPages'

function sourceName(source?: Source) {
  if (!source) return 'Source unavailable'
  if (source.type === 'github') return [source.repo, source.branch, source.path === '.' ? undefined : source.path].filter(Boolean).join(' · ')
  if (source.type === 'image') return source.image
  return source.mode ? label(source.mode) : 'Managed'
}

function AddService({ project, close, sources }: { project: Project; close: () => void; sources: Item[] }) {
  const action = useCreate(api(project, 'services'))
  const { refresh } = useHub()
  const [kind, setKind] = useState('app')
  const [type, setType] = useState('github')
  const [mode, setMode] = useState('cache')
  const [draft, review] = useState<{ name: string; kind: string; source: Source; config?: object }>()
  const app = kind === 'app'
  return <Modal title={draft ? 'Confirm service' : 'Add service'} close={close}>
    <form className="hubForm" onSubmit={(e) => {
      e.preventDefault()
      if (draft) {
        void action.submit(draft, () => {
          close()
          const target = link(project.id, 'settings')
          if (location.hash === target) refresh()
          else location.hash = target
        })
        return
      }
      const fields = new FormData(e.currentTarget)
      const read = (key: string) => String(fields.get(key) ?? '').trim()
      const source: Source = !app ? { type: 'managed', ...(kind === 'redis' && { mode }) } :
        type === 'github' ? { type, repo: read('repo'), branch: read('branch'), path: read('path') } :
          { type: 'image', image: read('image') }
      const config = app ? {
        build: read('build'), start: read('start'), port: Number(read('port')), domain: read('domain'),
        health_path: read('health_path'), cpu: Number(read('cpu')), memory_mb: Number(read('memory_mb')),
        variables: read('variables').split(',').map((v) => v.trim()).filter(Boolean),
      } : undefined
      review({ name: read('name'), kind, source, config })
    }}>
      <fieldset hidden={!!draft} disabled={!!draft}>
        <label>Service name<Input name="name" required maxLength={63} pattern="[A-Za-z][A-Za-z0-9\-]*" /></label>
        <label>Service type<NativeSelect aria-label="Service type" value={kind} onChange={(e) => setKind(e.target.value)}>
          <option value="app">App</option><option value="postgres">PostgreSQL</option><option value="redis">Redis</option>
        </NativeSelect></label>
        {app ? <>
          <label>Source<NativeSelect aria-label="Source" value={type} onChange={(e) => setType(e.target.value)}>
            <option value="github">GitHub repository</option><option value="image">Pinned image</option>
          </NativeSelect></label>
          {type === 'github' ? <>
            <label>Repository<Input name="repo" list="hubRepositories" placeholder="organization/repository" required maxLength={192}
              pattern="[A-Za-z0-9_\-][A-Za-z0-9_.\-]*/[A-Za-z0-9_\-][A-Za-z0-9_.\-]*" /></label>
            <div className="hubPair">
              <label>Branch<Input name="branch" defaultValue="main" required maxLength={128}
                pattern="(?!.*\.\.)(?!.*\.lock(?:/|$))(?!.*\/\.)(?!.*\/\/)(?!.*[.\/]$)[A-Za-z0-9][A-Za-z0-9_.\/\-]*"
                title="Use a branch such as main or release/v1.2" /></label>
              <label>Root directory<Input name="path" defaultValue="." required maxLength={256}
                pattern="\.|[A-Za-z0-9_\-]+(?:/[A-Za-z0-9_\-]+)*"
                title="Use . for the root or a directory such as services/web" /></label>
            </div>
            <label>Build command<Input name="build" placeholder="Use repository default" /></label>
          </> : <label>Image digest<Input name="image" list="hubImages" required placeholder="registry/app@sha256:…"
            pattern="[^@\s]+@sha256:[0-9a-f]{64}" /></label>}
          <datalist id="hubRepositories">{[...new Set(sources.map((s) => s.source?.repo).filter(Boolean))]
            .map((repo) => <option key={repo} value={repo} />)}</datalist>
          <datalist id="hubImages">{[...new Set(sources.map((s) => s.source?.image).filter(Boolean))]
            .map((image) => <option key={image} value={image} />)}</datalist>
          <label>Start command<Input name="start" placeholder="Use image default" /></label>
          <div className="hubPair">
            <label>Port<Input name="port" type="number" required defaultValue={8080} min={1} max={65535} /></label>
            <label>Health path<Input name="health_path" defaultValue="/health" required pattern="/.*" /></label>
            <label>CPU cores<Input name="cpu" type="number" required defaultValue={1} min={1} /></label>
            <label>Memory (MB)<Input name="memory_mb" type="number" required defaultValue={512} min={64} /></label>
          </div>
          <label>Domain<Input name="domain" placeholder="Optional" /></label>
          <label>Variable references<Input name="variables" placeholder="DATABASE_URL, PORT"
            pattern="[A-Za-z_][A-Za-z0-9_]*(,\s*[A-Za-z_][A-Za-z0-9_]*)*" /></label>
          <p>Use variable names only. {type === 'github' && 'Set up repository access in project settings after adding the service.'}</p>
        </> : kind === 'redis' ? <>
          <label>Redis mode<NativeSelect value={mode} onChange={(e) => setMode(e.target.value)}>
            <option value="cache">Cache</option><option value="persistent">Persistent</option>
          </NativeSelect></label>
          <p>{mode === 'cache' ? 'Cached data may be discarded.' : 'Check persistence and recovery before storing durable data.'}</p>
        </> : <p>Check synchronous replication and standby readiness before sending production traffic.</p>}
      </fieldset>
      {draft ? <>
        <Facts data={[['Project', project.name], ['Service', draft.name], ['Type', label(draft.kind)],
          ['Source', sourceName(draft.source)], ['Scope', 'Project configuration only']]} />
        <p>This registers a service. Production deployment requires a separate approval.</p>
        <div className="hubTools">
          <Button disabled={action.disabled} onClick={() => review(undefined)}>Edit</Button>
          <Submit {...action} text="Add service" />
        </div>
      </> : <Button type="submit" variant="default">Review service</Button>}
    </form>
  </Modal>
}

function Add({ project, sources = [] }: { project: Project; sources?: Item[] }) {
  const [adding, toggle] = useState(false)
  const { online } = useHub()
  return project.role === 'owner' ? <>
    <Button variant="default" disabled={!online} onClick={() => toggle(true)}><Plus />Add service</Button>
    {adding && <AddService project={project} sources={sources} close={() => toggle(false)} />}
  </> : null
}

const accessLabels = {
  pending: 'Awaiting approval', active: 'Connected', revoked: 'Disconnected', unverified: 'Not verified',
  expired: 'Verification expired', changed: 'Source changed', unavailable: 'Check failed',
}

function RepositoryAccess({ project, item, refresh }: { project: Project; item: Item; refresh: () => void }) {
  const access = item.repository_access
  const [dialog, show] = useState<'setup' | 'approve' | 'revoke'>()
  const request = useCreate(api(project, 'services') + '/' + item.id + '/access')
  const { online } = useHub()
  if (!access) return null
  const { state, tip, version, expires_at: expires } = access
  const connected = state === 'active'
  const pending = state === 'pending'
  const title = pending ? 'Approve access' : 'Disconnect'
  const owner = project.role === 'owner'
  const action = pending ? 'approve' : 'revoke'
  const facts: [string, string][] = [
    ['Repository', item.source?.repo || ''], ['Branch', item.source?.branch || ''],
    ['Directory', item.source?.path && item.source.path !== '.' ? item.source.path : 'Repository root'],
  ]
  return <div className="hubAccess" role="group" aria-label={'Repository access for ' + item.name}>
    <div className="hubAccessState">
      <Badge variant={connected ? 'positive' : pending ? 'info' : 'outline'}>{accessLabels[state]}</Badge>
      {tip && <small title={tip}>Tip <code>{tip.slice(0, 8)}</code></small>}
    </div>
    {owner && (pending || connected ?
      <Button disabled={!online || request.disabled} onClick={() => show(action)}>{title}</Button> :
      <Button onClick={() => show('setup')}>Set up</Button>)}
    {dialog === 'setup' && <Modal title="Connect GitHub" close={() => show(undefined)}>
      <div className="hubForm">
        <p>Ask your workspace operator to verify this service with the GitHub App installed on the repository.</p>
        <Facts data={[['Project ID', project.id], ['Service ID', item.id], ...facts]} />
        <p>Refresh Sources after verification, then approve access here. Keep installation credentials on the worker.</p>
        <Button onClick={() => { show(undefined); refresh() }}>Refresh sources</Button>
      </div>
    </Modal>}
    {(dialog === 'approve' || dialog === 'revoke') && <ConfirmScope title={title}
      description={project.name + ' · ' + item.name} action={title}
      disabled={request.disabled || dialog !== action} onCancel={() => show(undefined)}
      onConfirm={() => void request.submit({ action, version }, () => { show(undefined); refresh() })}>
      <div className="hubForm">
        <p>{pending ? 'Allow Relay to read this source and prepare changes for this service. Opening a pull request still requires acceptance.' :
          'Stop new source reads and block queued work using this connection. Running services stay online.'}</p>
        <Facts data={[...facts, ['Verified tip', tip], ['Verification expires', expires && new Date(expires).toLocaleString()]]} />
        {request.error && <p role="alert">{request.error}</p>}
      </div>
    </ConfirmScope>}
    {!dialog && request.error && <small role="alert">{request.error}</small>}
  </div>
}

export function HubSettings({ project }: { project: Project }) {
  const result = useRead(api(project, 'services'), true)
  return <>
    <Head title="Project settings" note={project.name}><Add project={project} sources={result.data?.items} /></Head>
    <Facts data={[['Role', label(project.role)], ['Development Base', project.base_status ?
      <Status value={project.base_status} /> : 'Not configured'], ['Baseline version', project.base_version]]} />
    <section className="hubPanel">
      <header><h2>Service sources</h2><Refresh name="Sources" onClick={result.refresh} /></header>
      <Read result={result} name="Sources">{({ items }) => <>
        {!items.length && <EmptyState compact title="No connected services" />}
        {items.map((item) => <div className="hubSource" key={item.id}>
          <a href={link(project.id, 'services', item.id)}>
            <strong>{item.name}</strong>
            <small>{sourceName(item.source)}</small>
            {!!item.config?.variables?.length && <small>Variables · {item.config.variables.join(', ')}</small>}
            {item.reason && <small>{item.reason}</small>}
          </a>
          <small>{item.source?.type === 'managed' ? 'Managed' : item.source?.type === 'image' ?
            'Pinned image' : item.base_build ?
              <>Base · {label(item.base_build.status)} <code title={item.base_build.sha}>{item.base_build.sha.slice(0, 8)}</code></> :
              item.build_status ? 'Production build · ' + label(item.build_status) : 'No build reported'}</small>
          <RepositoryAccess project={project} item={item} refresh={result.refresh}
            key={item.id + '/' + item.repository_access?.version + '/' + item.repository_access?.state} />
        </div>)}
        {project.role !== 'owner' && items.some((i) => i.repository_access && i.repository_access.state !== 'active') &&
          <p className="hubNote">Ask a project owner to review repository access.</p>}
      </>}</Read>
    </section>
  </>
}

type View = 'services' | 'deployments' | 'environments'

const snapshotReasons: Record<string, string> = {
  missing_sample: 'Waiting for health measurements',
  invalid_sample: 'Invalid health sample',
  identity_mismatch: 'Health sample does not match this environment',
  stale_sample: 'Health sample expired',
  no_segment: 'Snapshot storage unavailable',
  invalid_capacity: 'Invalid disk capacity reading',
  low_disk: 'Insufficient disk space',
  limited_headroom: 'Limited disk space',
  latency_regression: 'Request latency increased',
  timeout_regression: 'Timeout rate increased',
  latency_recovery: 'Waiting for 60 seconds of healthy measurements before the next scheduled snapshot',
  latency_probe: 'Checking latency after a scheduled snapshot before returning to 10-second intervals',
  request_mix_changed: 'Request traffic differs from the baseline',
  latency_unknown: 'Latency measurements incomplete',
  load: 'High load',
}

function utc(seconds: number) {
  const iso = new Date(seconds * 1000).toISOString()
  return <time dateTime={iso}>{iso.slice(0, 19).replace('T', ' ')} UTC</time>
}

export function Snapshots({ sample }: { sample?: SnapshotCoverage }) {
  const title = 'Snapshot coverage'
  if (!sample) return <p className="hubNote">Snapshot coverage has not been reported.</p>
  const { mode, reason, planned, covered, gaps, gap_count: count, stale } = sample
  if (mode === 'incident') {
    // The prior rolling sample may still describe a probe when the operator opts out.
    const health = reason && !['latency_recovery', 'latency_probe'].includes(reason)
      ? snapshotReasons[reason] ?? label(reason) : null
    return <section className="hubPanel hubSnapshots" aria-label={title}>
      <header>
        <h2>{title}</h2>
        <Badge variant="outline">Incident only</Badge>
      </header>
      <p className="hubNote">Incidents trigger snapshot requests. Operators can enable rolling snapshots.</p>
      {stale && <p role="status">Sample expired. Current capture readiness is unknown.</p>}
      <Facts data={[
        ...(health ? [['Last health check', health] as [string, string]] : []),
        ['Last sample', utc(sample.observed_at)],
      ]} />
    </section>
  }
  const recovering = mode === 'slow' && reason === 'latency_recovery'
  const state = recovering ? 'Recovering' :
    { normal: 'Active', slow: 'Reduced frequency', pause: 'Paused', unknown: 'Unknown' }[mode]
  const detail = reason && (snapshotReasons[reason] ?? label(reason))
  const schedule = sample.interval_seconds && (mode === 'normal' || (mode === 'slow' && !recovering))
    ? ['Every ' + sample.interval_seconds + ' seconds', detail].filter(Boolean).join(' · ')
    : detail || 'Not reported'
  return <section className="hubPanel hubSnapshots" aria-label={title}>
    <header>
      <h2>{title}</h2>
      <Badge variant={stale || mode === 'unknown' ? 'outline' : mode === 'normal' ? 'positive' : 'warning'}>
        {stale ? 'Last reported · ' : ''}{state}
      </Badge>
    </header>
    {stale && <p role="status">Sample expired. Current snapshot coverage is unknown.</p>}
    <Facts data={[
      ['Coverage', planned ? `${covered} of ${planned} planned 10-second intervals` : 'No completed intervals yet'],
      [mode === 'pause' ? 'Pause reason' : 'Schedule', schedule],
      ['Last sample', utc(sample.observed_at)],
    ]} />
    <h3>{count === 1 ? '1 coverage gap' : count + ' coverage gaps'}</h3>
    {count > gaps.length && <small>Showing the latest {gaps.length} of {count} gaps.</small>}
    {gaps.length > 0 && <ol>{gaps.map(({ start, end }) => (
      <li key={start}>
        <span>{utc(start)} until {utc(end)}</span>
        <strong>{end - start}s</strong>
      </li>
    ))}</ol>}
  </section>
}

export function ServiceDiagnostics({ telemetry }: { telemetry?: ServiceTelemetry }) {
  if (!telemetry) return null
  const { logs, spans, traces, recovery_indexes, status, recovery_status } = telemetry
  return <section aria-label="Service diagnostics">
    <h3>Diagnostics</h3>
    <p>Latest signal · {label(status)}{telemetry.latest_at != null && <> · {utc(telemetry.latest_at)}</>}</p>
    <dl className="hubSignals">
      <div><dt>Logs</dt><dd>{logs}</dd></div>
      <div><dt>Spans</dt><dd>{spans}</dd></div>
      <div><dt>Traces</dt><dd>{traces}</dd></div>
      <div><dt>Recovery indexes</dt><dd>{recovery_indexes} · {label(recovery_status)}</dd></div>
    </dl>
    {telemetry.recovery_at != null && <p>Last recovery index · {utc(telemetry.recovery_at)}</p>}
  </section>
}

export function HubRuntime({ project, section }: { project: Project; section: View }) {
  const { route, environment } = useHub()
  const { id, params } = route
  const environments = useRead(api(project, 'environments'), section === 'environments' && !!id)
  const requested = section === 'environments' ? id : params.get('env') ?? environment
  const env = environments.data?.items.find((i) => requested ? i.id === requested : i.kind === 'production')
  const list = params.get('view') === 'list'
  const base = link(project.id, section)
  const invalid = requested && (!env || ['expired', 'deleted', 'revoked'].includes(env.status))
  const active = section !== 'environments'
  return <>
    {!(section === 'deployments' && id) && <Head title={label(section)} note={section === 'environments' ? 'All project environments' : undefined}>
      {active && environments.data && <NativeSelect value={invalid ? '' : env?.id || ''} aria-label="Environment"
        onChange={(e) => {
          location.hash = query(base, { env: e.target.value, view: section === 'services' && list ? 'list' : undefined })
        }}>
        {(invalid || !env) && <option value="" disabled>Environment unavailable</option>}
        {environments.data.items.filter((i) => i.kind !== 'investigation').map((i) =>
          <option key={i.id} value={i.id} disabled={['expired', 'deleted', 'revoked'].includes(i.status)}>{i.name}</option>)}
      </NativeSelect>}
      {section === 'services' && <Add project={project} />}
      {!active && <Refresh name="Environments" onClick={environments.refresh} />}
    </Head>}
    <Read name="Environments" result={environments}>{({ items }) => {
      if (invalid || (active && env?.kind === 'investigation')) return <ErrorState title="Environment unavailable"
        description={env?.reason || 'Choose an accessible environment. Investigation copies require incident access.'}
        action={<a href={link(project.id, 'environments')}>All environments</a>} />
      if (!active) return id && env ? <>
        <a className="hubBack" href={base}><ArrowLeft size={15} /> All environments</a>
        <h2>{env.name}</h2>
        <Facts data={[['Type', label(env.kind || 'unknown')], ['Status', <Status value={env.status} />],
          ['Version', version(env.version)], ['Source', env.source_ref], ['Retained until', env.expires_at],
          ['Details', env.reason || env.description]]} />
        {env.kind === 'production' && <Snapshots sample={env.snapshot} />}
        {env.kind === 'investigation' ? <a href={link(project.id, 'incidents')}>Open incidents</a> :
          <Button asChild><a href={query(link(project.id, 'services'), { env: env.id })}>View services</a></Button>}
      </> : <Rows items={items} empty="No environments configured"
        note={(i) => [i.kind && label(i.kind), i.source_ref, i.reason, i.expires_at && 'Until ' + i.expires_at].filter(Boolean).join(' · ')}
        href={(i) => link(project.id, section, i.id)} />
      if (!env) return <EmptyState title="Production is not configured" description="No production environment is available." />
      return section === 'services' ? <ServiceBrowser project={project} env={env} /> :
        <Deployments project={project} env={env} />
    }}</Read>
  </>
}

function Deployments({ project, env }: { project: Project; env: Item }) {
  const { route: { id } } = useHub()
  const result = useRead(id ? undefined : api(project, 'deployments', env.id))
  if (id) return <HubDetail project={project} section="deployments" id={id} environment={env} />
  return <section className="hubPanel">
    <header><h2>{env.name}</h2><Refresh name="Deployments" onClick={result.refresh} /></header>
    <Read name="Deployments" result={result}>{({ items }) => {
      const rows = items.filter((i) => !i.environment_id || i.environment_id === env.id)
      return <Rows items={rows} empty="No deployment records"
        href={(i) => query(link(project.id, 'deployments', i.id), { env: env.id })} />
    }}</Read>
  </section>
}

type ServiceLink = (id?: string, full?: boolean, list?: boolean) => string

function ServiceBrowser({ project, env }: { project: Project; env: Item }) {
  const { route: { params, id } } = useHub()
  const result = useRead(api(project, 'services', env.id))
  const list = params.get('view') === 'list'
  const full = !!id && params.get('detail') === 'full'
  const href: ServiceLink = (sid, detail = false, table = list) => query(link(project.id, 'services', sid),
    { env: env.id, view: table ? 'list' : 'map', detail: detail ? 'full' : undefined })
  return <Read name="Services" result={result}>{({ items, environment_id }) => {
    if ((environment_id && environment_id !== env.id) || items.some((i) => i.environment_id && i.environment_id !== env.id))
      return <ErrorState title="The returned services belong to another environment" />
    const selected = items.find((i) => i.id === id)
    if (id && !selected) return <ErrorState title="Service unavailable" action={<a href={href()}>Back to services</a>} />
    return <>
      {!full && <div className="hubTools hubViews">
        <Button asChild variant={list ? 'outline' : 'secondary'}>
          <a aria-current={!list ? 'page' : undefined} href={href(id, false, false)}><Network />Map</a>
        </Button>
        <Button asChild variant={!list ? 'outline' : 'secondary'}>
          <a aria-current={list ? 'page' : undefined} href={href(id, false, true)}><List />List</a>
        </Button>
        <Refresh name="Services" onClick={result.refresh} />
      </div>}
      <div className="hubBrowser" data-selected={!!selected} data-full={full}>
        {!full && <section aria-label="Service collection">
          {!items.length ? <EmptyState title="No services in this environment" /> :
            list ? <Rows empty="No services" items={items} href={(i) => href(i.id)} active={id}
              note={(i) => i.updated_at || 'No update reported'} /> :
              <ServiceMap items={items} href={href} active={id} />}
        </section>}
        {selected && <Inspector project={project} env={env} service={selected}
          items={items} href={href} full={full} />}
      </div>
    </>
  }}</Read>
}

export function ServiceMap({ items, href, active }: { items: Item[]; href: ServiceLink; active?: string }) {
  const edges = items.flatMap((item, from) => (item.dependencies ?? []).flatMap(({ service_id, kind }) => {
    const to = items.findIndex((i) => i.id === service_id)
    return to < 0 || from === to || !['declared', 'observed'].includes(kind) ? [] : [{ from, to, kind }]
  }))
  // Lay out by dependency depth, with cycles confined to the same column.
  const depth = items.map(() => 0)
  for (let round = 0; round < Math.min(items.length, 4); round++) {
    const last = [...depth]
    for (const { from, to } of edges) depth[to] = Math.max(depth[to], last[from] + 1)
  }
  const columns = Array.from(new Set(depth)).sort((a, b) => a - b)
  const rows = columns.map((d) => depth.filter((v) => v === d).length)
  const height = Math.max(...rows) * 134 + 28
  const positions = depth.map((d, i) => {
    const col = columns.indexOf(d)
    const row = depth.slice(0, i).filter((v) => v === d).length
    return { x: 14 + 228 * col, y: (height - rows[col] * 134) / 2 + row * 134 + 10 }
  })
  return <>
    <div className="hubMap" role="region" aria-label="Service map" tabIndex={0}>
      <div style={{ width: columns.length * 228, height }}>
        <svg width="100%" height="100%" aria-hidden>
          {edges.map(({ from, to, kind }, index) => {
            const a = positions[from], b = positions[to], mid = (a.x + 196 + b.x) / 2
            return <path key={index} d={'M' + (a.x + 196) + ' ' + (a.y + 55) + ' C' + mid + ' ' +
              (a.y + 55) + ' ' + mid + ' ' + (b.y + 55) + ' ' + b.x + ' ' + (b.y + 55)} data-type={kind} />
          })}
        </svg>
        {items.map((item, i) => {
          const Icon = item.kind === 'postgres' ? Database : item.kind === 'redis' ? Layers : Server
          return <a key={item.id} href={href(item.id)} aria-current={item.id === active ? 'true' : undefined}
            style={{ top: positions[i].y, left: positions[i].x }}>
            <strong><Icon aria-hidden size={17} /> {item.name}</strong>
            <div><Status value={item.health || item.status} /><code>{version(item.version)}</code></div>
            <small>{item.updated_at || 'No update reported'}</small>
          </a>
        })}
      </div>
    </div>
    <p className="hubLegend">{edges.length ? <>
      <span>Declared dependency</span><span>Observed traffic</span>
    </> : 'No dependency data reported.'}</p>
  </>
}

function Inspector({ project, env, service, items, href, full }: {
  project: Project; env: Item; service: Item; items: Item[]; href: ServiceLink; full: boolean
}) {
  const [creating, toggle] = useState(false)
  const { online } = useHub()
  const close = useRef<HTMLAnchorElement>(null)
  const tasks = useRead(api(project, 'tasks'))
  const incidents = useRead(api(project, 'incidents'))
  const deployments = useRead(api(project, 'deployments', env.id))
  const logs = useRead<Logs>(query(api(project, 'services') + '/' + service.id + '/logs', { environment_id: env.id }))
  const related = (item: Item) => item.service_id === service.id
  const existing = tasks.data?.items.filter(related)
  useEffect(() => {
    const key = (event: KeyboardEvent) => {
      if (event.key === 'Escape' && !event.defaultPrevented && !document.querySelector('[role="dialog"], [role="menu"]')) {
        close.current?.click()
      }
    }
    document.addEventListener('keydown', key)
    return () => document.removeEventListener('keydown', key)
  }, [])
  return <aside className="hubInspector" aria-label="Service details">
    <header>
      <h2>{service.name}</h2>
      {!full && <Button asChild variant="ghost" size="icon-sm">
        <a href={href(service.id, true)} aria-label="Expand service"><Maximize2 /></a>
      </Button>}
      <Button asChild variant="ghost" size="icon-sm">
        <a ref={close} href={href(full ? service.id : undefined)} aria-label="Close service"
          onClick={(e) => {
            if (e.metaKey || e.ctrlKey) return
            if (!full) returnFocus.href = href(service.id)
          }}>{full ? <ArrowLeft /> : <X />}</a>
      </Button>
    </header>
    <Facts data={[
      ['Environment', env.name], ['Version', version(service.version)],
      ['Health', <Status value={service.health || service.status} />],
      ['Source', sourceName(service.source)], ['Build', service.build_status], ['Endpoint', service.endpoint],
      ...(service.source?.type === 'github' ? [['Repository access',
        <a href={link(project.id, 'settings')}>{service.repository_access ?
          accessLabels[service.repository_access.state] : 'Project settings'}</a>] as [string, React.ReactNode]] : []),
      ['Health check', service.config?.health_path], ['Last update', service.updated_at],
      ...(service.reason ? [['Details', service.reason] as [string, string]] : []),
    ]} />
    <section>
      <h3>Dependencies</h3>
      {!service.dependencies?.length ? <p>No dependencies reported</p> : service.dependencies.map((edge) => {
        const target = items.find((i) => i.id === edge.service_id)
        return target && <a className="hubBack" href={href(target.id, full)} key={target.id + edge.kind}>
          {target.name} · {label(edge.kind)}<ExternalLink size={13} />
        </a>
      })}
    </section>
    {env.kind === 'production' && <ServiceDiagnostics telemetry={service.telemetry} />}
    <section aria-label="Service logs">
      <header><h3>Logs</h3><Refresh name="Logs" onClick={logs.refresh} /></header>
      <p>{env.name} · {service.name} · {version(service.version)}</p>
      <Read name="Logs" result={logs}>{(data) => {
        if (data.service_id !== service.id || data.environment_id !== env.id)
          return <ErrorState compact title="Log source mismatch" />
        const lines = data.items.filter((row) => String(row.version) === String(service.version))
        return lines.length ? <>
          <small>{lines[0].timestamp} – {lines.at(-1)?.timestamp}</small>
          <pre tabIndex={0}>{lines.map((line) => line.timestamp + '  ' + line.message).join('\n')}</pre>
        </> : <p>No logs for this version</p>
      }}</Read>
    </section>
    <section><h3>Related tasks</h3>
      <Read name="Tasks" result={tasks}>{() => <Rows items={existing || []} empty="No related tasks"
        href={(i) => link(project.id, 'tasks', i.id)} />}</Read>
      {project.role !== 'viewer' && existing && !existing.some((i) => !['closed', 'completed', 'cancelled'].includes(i.status)) &&
        service.source?.type === 'github' &&
        <Button disabled={!online} onClick={() => toggle(true)}><Plus />New task</Button>}
      {creating && <NewTask project={project} service={service.id} close={() => toggle(false)} />}
    </section>
    <section><h3>Deployments</h3>
      <Read name="Deployments" result={deployments}>{({ items }) =>
        <Rows items={items.filter(related)} empty="No recorded deployments"
          href={(i) => query(link(project.id, 'deployments', i.id), { env: env.id })} />}</Read>
    </section>
    <section><h3>Incidents</h3>
      <Read name="Incidents" result={incidents}>{({ items }) =>
        <Rows items={items.filter(related)} empty="No related incident records"
          href={(i) => link(project.id, 'incidents', i.id)} />}</Read>
    </section>
  </aside>
}

import { lazy, Suspense, useState } from 'react'
import { ArrowUpRight, ChevronRight, FolderGit2, Plus } from 'lucide-react'
import { Button } from './components/ui/button'
import { Badge } from './components/ui/badge'
import { Input } from './components/ui/input'
import { Textarea } from './components/ui/textarea'
import { NativeSelect } from './components/ui/native-select'
import { Modal } from './RelayDialog'
import { EmptyState } from './ui'
import {
  guestMode, api, label, link, query, reviewLink, useCreate, useHub, useRead, version, type Item, type Project, type Review,
} from './hubApi'
import { HubDetail } from './HubDetail'
import { Facts, Head, Read, Refresh, Rows, Status, Submit } from './HubShared'

const GuestCompute = lazy(() => import('../showcase/Compute'))

const reviewTypes = { task: 'Task review', deployment: 'Deployment approval', compensation: 'Compensation' }

function NewProject({ close }: { close: () => void }) {
  const { workspace } = useHub()
  const action = useCreate('/projects')
  return <Modal close={close} title="New project">
    <form className="hubForm" onSubmit={(e) => {
      e.preventDefault()
      const name = String(new FormData(e.currentTarget).get('name')).trim()
      if (name) void action.submit({ name, workspace_id: workspace.id }, (id) => { location.hash = link(id) })
    }}>
      <label>Project name<Input name="name" maxLength={80} required /></label>
      <p>Members of {workspace.name} can access this project according to their assigned role.</p>
      <Submit {...action} text="Create project" />
    </form>
  </Modal>
}

function Projects() {
  const { projects, workspace } = useHub()
  const [adding, toggle] = useState(false)
  return <>
    <Head title="Projects" note={workspace.name}>
      {workspace.role === 'owner' && <Button variant="default" onClick={() => toggle(true)}><Plus /> New project</Button>}
    </Head>
    {!projects.length ? <EmptyState title="No projects yet" description={workspace.role === 'owner'
      ? 'Create a project to connect its first service.' : 'Ask a workspace owner to add you to a project.'} /> :
      <div className="hubProjects">{projects.map((p) => (
        <a key={p.id} href={link(p.id)}>
          <FolderGit2 aria-hidden size={22} />
          <div><strong>{p.name}</strong><small>{label(p.role)}</small></div>
          <div><small>Development Base</small>{p.base_status ? <Status value={p.base_status} /> : 'Not configured'}</div>
          <ChevronRight size={17} aria-hidden />
        </a>
      ))}</div>}
    {adding && <NewProject close={() => toggle(false)} />}
  </>
}

function ReviewList({ reviews }: { reviews: Review[] }) {
  const { projects } = useHub()
  return <div className="hubRows">{reviews.map((r) => (
    <a key={r.id} href={reviewLink(r)}>
      <div><strong>{r.title}</strong><small>{projects.find((p) => p.id === r.project_id)?.name} · {reviewTypes[r.kind]}</small></div>
      <code>{version(r.version)}</code><Status value={r.status} /><ChevronRight aria-hidden size={15} />
    </a>
  ))}</div>
}

function Inbox({ tasks }: { tasks: boolean }) {
  const { projects, reviews, route, refresh } = useHub()
  const pid = route.params.get('project') || ''
  const kind = route.params.get('kind') || ''
  const shown = projects.filter((p) => !pid || p.id === pid)
  const selected = reviews.filter((r) => (!pid || r.project_id === pid) && (!kind || r.kind === kind))
  const title = tasks ? 'Tasks' : 'Reviews'
  const path = tasks ? '#/tasks' : '#/approvals'
  return <>
    <Head title={title} note={tasks ? 'Development work across your projects.' : 'Open a record to check its target and evidence.'}>
      <NativeSelect aria-label="Filter by project" value={pid}
        onChange={(e) => { location.hash = query(path, { project: e.target.value, kind }) }}>
        <option value="">All projects</option>
        {projects.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}
      </NativeSelect>
      {!tasks && <NativeSelect aria-label="Filter by type" value={kind}
        onChange={(e) => { location.hash = query(path, { project: pid, kind: e.target.value }) }}>
        <option value="">All reviews</option>
        {Object.entries(reviewTypes).map(([id, name]) => <option key={id} value={id}>{name}</option>)}
      </NativeSelect>}
      <Refresh name={title} onClick={refresh} />
    </Head>
    {!shown.length && <EmptyState title="No accessible projects" action={<a href="#/projects">View projects</a>} />}
    {tasks ? shown.map((p) => <Summary key={p.id} project={p} section="tasks" global />) :
      <>
        {shown.length > 0 && (selected.length ? <ReviewList reviews={selected} /> :
          <EmptyState title="No pending reviews" />)}
        <p className="hubNote">Legacy run reviews are only available in their original Fleet workspace.</p>
      </>}
  </>
}

export function HubWorkspace() {
  const { route, workspace, directory, signOut, projects } = useHub()
  if (route.legacy) return <>
    <Head title="Legacy task" note="Read-only records from the original workspace." />
    {projects.map((project) => <LegacyHistory project={project} key={project.id} />)}
    {!projects.length && <EmptyState title="No accessible projects" />}
    <a href="#/tasks">Back to tasks</a>
  </>
  switch (route.page) {
    case 'tasks': return <Inbox tasks />
    case 'approvals': return <Inbox tasks={false} />
    case 'compute': return guestMode() ? <Suspense fallback={null}><GuestCompute /></Suspense> : <>
      <Head title="Compute" />
      <EmptyState title="No compute address available" description="This workspace has no connected compute console." />
    </>
    case 'settings': return <>
      <Head title="Workspace settings"><Button onClick={() => signOut()}>Sign out</Button></Head>
      <Facts data={[['Workspace', workspace.name], ['Signed in as', directory.user.name], ['Role', label(workspace.role)]]} />
      <h2>Integrations</h2>
      <p className="hubNote">GitHub authorization is managed by your workspace owner. Project settings show each service’s source.</p>
    </>
    default: return <Projects />
  }
}

interface LegacyItem { id: string; version: number; href: string; status: string; digest: string }

function LegacyHistory({ project }: { project: Project }) {
  const { route: { legacy, params } } = useHub()
  const data = useRead<{ items: LegacyItem[] }>('/projects/' + project.id + '/history')
  const pinned = params.get('v')
  const rows = data.data?.items.filter((row) =>
    /^ws_[a-f0-9]{32}$/.test(row.id) && row.href === '#/tasks/' + row.id + '?v=' + row.version &&
    (!legacy || (row.id === legacy && (!pinned || pinned === String(row.version)))))
  if (!legacy && !rows?.length && !data.error) return null
  return <section className="hubPanel">
    <header><h2>{legacy ? project.name : 'Legacy task history'}</h2></header>
    <Read result={data} name="History">{() => rows?.length ?
      rows.map((row) => <div key={row.href}>
        <a href={row.href}>{row.id} · {version(row.version)}</a>
        <Facts data={[[ 'Import status', <Status value={row.status} /> ], ['Digest', row.digest]]} />
      </div>) : <p>No matching imported version in this project.</p>}</Read>
  </section>
}

type SummarySection = 'services' | 'tasks' | 'incidents'
function Summary({ project, section, global }: { project: Project; section: SummarySection; global?: boolean }) {
  const result = useRead(api(project, section))
  const title = global ? project.name : label(section)
  return <section className="hubPanel" aria-label={title}>
    <header><a href={link(project.id, section)}><h2>{title}</h2><ArrowUpRight size={16} /></a>
      {section === 'services' && <Badge>Production</Badge>}
      <Refresh name={title} onClick={result.refresh} />
    </header>
    <Read name={title} result={result}>{({ items, monitoring }) => {
      const visible = section === 'incidents' ? items.filter((i) => i.status !== 'closed') : items
      const noMonitoring = section === 'incidents' && !(monitoring ?? project.monitoring)
      const empty = section === 'tasks' ? 'No tasks yet' : section === 'services' ? 'No services deployed' :
        noMonitoring ? 'Monitoring not connected' : 'No open incidents'
      if (global) return <TaskList project={project} items={visible} />
      return <>
        {noMonitoring && visible.length > 0 && <p className="hubNote">Monitoring not connected</p>}
        <Rows items={visible} empty={empty} href={(item) => query(link(project.id, section, item.id),
          { env: section === 'services' ? item.environment_id : undefined, view: section === 'services' ? 'map' : undefined })} />
      </>
    }}</Read>
  </section>
}

export function HubOverview({ project }: { project: Project }) {
  const { reviews } = useHub()
  const [creating, toggle] = useState(false)
  const pending = reviews.filter((r) => r.project_id === project.id)
  return <>
    <Head title={project.name} note="Overview">
      {guestMode() && project.id === 'northwind' && <>
        <Button variant="default" onClick={() => toggle(true)}><Plus />New API task</Button>
        {creating && <NewTask project={project} service="api" close={() => toggle(false)} />}
      </>}
      <Button asChild><a href={query('#/approvals', { project: project.id })}>Reviews <Badge>{pending.length}</Badge></a></Button>
    </Head>
    <div className="hubOverview">
      <Summary project={project} section="services" />
      <Summary project={project} section="tasks" />
      <Summary project={project} section="incidents" />
    </div>
    {pending.length > 0 && <section className="hubPanel"><header><h2>Needs review</h2></header><ReviewList reviews={pending} /></section>}
  </>
}

export function NewTask({ project, service, close }: { project: Project; service: string; close: () => void }) {
  const action = useCreate(api(project, 'tasks'))
  const sample = guestMode() && project.id === 'northwind' && service === 'api'
  return <Modal title="New task" close={close}>
    <form className="hubForm" onSubmit={(e) => {
      e.preventDefault()
      const fields = new FormData(e.currentTarget)
      void action.submit({ name: fields.get('name'), description: fields.get('description'), service_id: service },
        (id) => { location.hash = link(project.id, 'tasks', id) })
    }}>
      <label>Task name<Input name="name" defaultValue={sample ? "Add a shipped-order counter" : ""} required maxLength={100} /></label>
      <label>Description<Textarea name="description" defaultValue={sample ? "Return shipped_count from GET /orders and cover an empty order list." : ""} required maxLength={2000} /></label>
      {guestMode() && <p>Use sample text. Your plan is editable. The candidate and checks replay a fixed Northwind example.</p>}
      <p>Planning starts from the Development Base. Leave out production data and credentials.</p>
      <Submit {...action} text="Create task" />
    </form>
  </Modal>
}

export function HubRecords({ project, section }: { project: Project; section: 'tasks' | 'incidents' }) {
  const { route } = useHub()
  const { id } = route
  const result = useRead(id ? undefined : api(project, section))
  const title = label(section)
  const monitoring = result.data?.monitoring ?? project.monitoring
  if (id) return <HubDetail project={project} section={section} id={id} />
  return <>
    <Head title={title} note={section === 'incidents' && !monitoring ? 'Monitoring not connected' : undefined}>
      <Refresh name={title} onClick={result.refresh} />
      {section === 'tasks' && project.role !== 'viewer' &&
        <Button asChild><a href={link(project.id, 'services')}>Choose a service to start a task</a></Button>}
    </Head>
    <Read name={title} result={result}>{({ items }) => section === 'tasks' ?
      <TaskList project={project} items={items} /> :
      <Rows items={items} href={(item) => link(project.id, section, item.id)}
        note={(item) => [item.severity, item.reason, item.updated_at].filter(Boolean).join(' · ')}
        empty={monitoring ? 'No incidents reported' : 'Monitoring not connected'} />}
    </Read>
    {section === 'tasks' && <LegacyHistory project={project} />}
  </>
}

function TaskList({ project, items }: { project: Project; items: Item[] }) {
  const [board, setBoard] = useState(false)
  const tasks = [...new Map(items.map((i) => [i.id, i])).values()]
  const href = (item: Item) => link(project.id, 'tasks', item.id)
  const states = [...new Set(tasks.map((i) => i.status))]
  return <>
    {!!tasks.length && <div className="hubTools hubViews">
      <Button aria-pressed={!board} onClick={() => setBoard(false)}>List</Button>
      <Button aria-pressed={board} onClick={() => setBoard(true)}>Board</Button>
    </div>}
    {board ? <div className="hubBoard">{states.map((status) => (
      <section key={status} className="hubPanel">
        <h3>{label(status)}</h3>
        <Rows items={tasks.filter((i) => i.status === status)} href={href} empty="No tasks" />
      </section>
    ))}</div> : <Rows items={tasks} href={href} empty="No tasks yet" />}
  </>
}

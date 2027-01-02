import { lazy, Suspense, useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react'
import { ArrowLeft, ChevronRight, Layers, LogOut } from 'lucide-react'
import { Button } from './components/ui/button'
import { Input } from './components/ui/input'
import { SidebarProvider } from './components/ui/sidebar'
import { Loading } from './components/ui/skeleton'
import { ErrorState, EmptyState } from './ui'
import { RelayRail } from './RelayRail'
import {
  guestMode, accessLost, errorMessage, label, link, query, request, reviewLink, route, sections,
  returnFocus, SessionContext, useHub, type Directory, type Project, type Route, type Session,
} from './hubApi'
import { HubOverview, HubRecords, HubWorkspace } from './HubPages'
import { HubRuntime, HubSettings } from './HubServices'
import './hub.css'

const GuestBar = lazy(() => import('../showcase/GuestBar'))

const pages = [
  { key: 'projects', label: 'Projects' },
  { key: 'runs', label: 'Tasks' },
  { key: 'approvals', label: 'Reviews' },
  { key: 'compute', label: 'Compute' },
  { key: 'settings', label: 'Settings' },
]

function Login({ error, login }: { error: string; login: (token: string) => void }) {
  return (
    <main className="wrap hubLogin">
      <form className="box signIn" autoComplete="off" onSubmit={(event) => {
        event.preventDefault()
        const input = event.currentTarget.elements.namedItem('token') as HTMLInputElement
        const token = input.value.trim()
        input.value = ''
        if (token) login(token)
      }}>
        <div className="brand"><img src="/symbol.svg" alt="" width={33} height={33} />Relay</div>
        <h1>Open your workspace</h1>
        <label>Access token<Input name="token" type="password" autoComplete="off" required autoFocus /></label>
        <p>Your token stays in this tab until you reload or sign out.</p>
        {error && <p role="alert">{error}</p>}
        <Button variant="default" type="submit">Sign in</Button>
      </form>
    </main>
  )
}

export default function Hub() {
  const [token, login] = useState(guestMode() ? 'guest' : '')
  const [error, setError] = useState('')
  const signOut = useCallback((message = '') => {
    if (guestMode()) { location.assign('/'); return }
    returnFocus.href = ''
    login('')
    setError(message)
    document.title = 'Relay'
  }, [])
  useEffect(() => {
    // A document restored from the back-forward cache must not reveal a former session.
    const hide = () => { document.body.hidden = true }
    const show = (e: PageTransitionEvent) => {
      if (e.persisted) location.reload()
      else document.body.hidden = false
    }
    window.addEventListener('pagehide', hide)
    window.addEventListener('pageshow', show)
    return () => {
      window.removeEventListener('pagehide', hide)
      window.removeEventListener('pageshow', show)
    }
  }, [])
  return token ? <Authenticated token={token} signOut={signOut} /> : <Login login={login} error={error} />
}

function Authenticated({ token, signOut }: Pick<Session, 'token' | 'signOut'>) {
  const [drafts] = useState(() => new Map<string, string>())
  const [writeKeys] = useState(() => new Map<string, string>())
  const [hash, setHash] = useState(location.hash)
  const [attempt, setAttempt] = useState(0)
  const [online, setOnline] = useState(navigator.onLine)
  const [scope, setScope] = useState<{ workspace?: string; pid?: string; env?: string }>({})
  const [result, setResult] = useState<{ hash: string; attempt: number; directory?: Directory; error?: string }>()
  const refresh = () => setAttempt((n) => n + 1)
  useEffect(() => {
    const previous = history.scrollRestoration
    history.scrollRestoration = 'manual'
    const navigate = () => setHash(location.hash)
    const connectivity = () => {
      setOnline(navigator.onLine)
      if (navigator.onLine) refresh()
    }
    const save = (event: MouseEvent) => {
      const anchor = event.target instanceof Element ? event.target.closest('a') : null
      if (!anchor?.hash || event.metaKey || event.ctrlKey || event.defaultPrevented) return
      const links = [...document.querySelectorAll('main a')]
      history.replaceState({ hub: { href: anchor.hash, index: links.indexOf(anchor), y: scrollY } }, '')
    }
    window.addEventListener('click', save, true)
    window.addEventListener('hashchange', navigate)
    window.addEventListener('popstate', navigate)
    window.addEventListener('online', connectivity)
    window.addEventListener('offline', connectivity)
    return () => {
      history.scrollRestoration = previous
      window.removeEventListener('click', save, true)
      window.removeEventListener('hashchange', navigate)
      window.removeEventListener('popstate', navigate)
      window.removeEventListener('online', connectivity)
      window.removeEventListener('offline', connectivity)
    }
  }, [])
  useEffect(() => {
    const controller = new AbortController()
    const { signal } = controller
    request<Directory>(token, '', signal).then((directory) => {
      if (signal.aborted) return
      const target = route(hash)
      const project = directory.projects.find((p) => p.id === target?.pid)
      setScope((last) => ({
        workspace: project?.workspace_id ?? last.workspace ?? directory.workspaces[0]?.id,
        pid: project?.id,
        env: target?.params.get('env') ?? (last.pid === project?.id ? last.env : undefined),
      }))
      setResult({ hash, attempt, directory })
    }).catch((e) => {
      if (signal.aborted) return
      if (accessLost(e)) return signOut('This token is invalid or has expired.')
      setResult({ hash, attempt, error: errorMessage(e) })
    })
    return () => controller.abort()
  }, [token, hash, attempt, signOut])
  if (result?.hash !== hash || result.attempt !== attempt) return <Loading>Checking workspace access</Loading>
  const { directory, error } = result
  if (!directory) return <ErrorState page title="Workspace unavailable" description={error}
    action={<><Button onClick={refresh}>Retry</Button><Button onClick={() => signOut()}>Sign out</Button></>} />
  const current = route(hash)
  const workspace = directory.workspaces.find((w) => w.id === scope.workspace)
  if (!current || !workspace) return <ErrorState page title={workspace ? 'Page unavailable' : 'Workspace access required'}
    action={workspace ? <a href="#/projects">Projects</a> : <Button onClick={() => signOut()}>Sign out</Button>} />
  const projects = directory.projects.filter((p) => p.workspace_id === workspace.id)
  const ids = new Set(projects.map((p) => p.id))
  const reviews = [...new Map(directory.reviews.filter((r) => ids.has(r.project_id) && reviewLink(r))
    .map((r) => [r.id, r])).values()]
  const value: Session = { token, directory, workspace, projects, reviews, route: current, signOut, refresh, online,
    environment: scope.env, drafts, writeKeys }
  const switchWorkspace = (id: string) => {
    setScope({ workspace: id })
    location.hash = '#/projects'
    refresh()
  }
  return <SessionContext.Provider value={value}><WorkspaceShell change={switchWorkspace} /></SessionContext.Provider>
}

function WorkspaceShell({ change }: { change: (id: string) => void }) {
  const { workspace, projects, route: current, directory, reviews, online, signOut, environment } = useHub()
  const main = useRef<HTMLElement>(null)
  const { page, pid, section } = current
  const project = projects.find((p) => p.id === pid)
  const active = pid || page === 'fleet' ? 'projects' : page === 'tasks' ? 'runs' : page
  const heading = project ? label(section) + ' · ' + project.name : pages.find((p) => p.key === active)?.label
  useLayoutEffect(() => {
    document.title = (heading || 'Workspace') + ' · Relay'
    const root = main.current!
    const saved = returnFocus.href ? { href: returnFocus.href, y: scrollY } : history.state?.hub
    returnFocus.href = ''
    const observer = new MutationObserver(restore)
    function restore() {
      const anchors = [...root.querySelectorAll('a')]
      const focus = saved && anchors.find((a) => a.hash === saved.href)
      if (!focus && root.querySelector('[data-slot="loading"]')) return
      const target = focus || (saved && anchors[saved.index]) || root
      target.focus({ preventScroll: true })
      if (saved) window.scrollTo(0, saved.y)
      else if (!focus) window.scrollTo(0, 0)
      if (target !== root) target.scrollIntoView({ block: 'nearest', inline: 'nearest' })
      const tabs = root.querySelector('.hubTabs')
      const tab = tabs?.querySelector('[aria-current]')
      if (tabs && tab) tabs.scrollLeft += Math.max(0, tab.getBoundingClientRect().right - tabs.getBoundingClientRect().right)
      observer.disconnect()
    }
    observer.observe(root, { childList: true, subtree: true })
    restore()
    return () => observer.disconnect()
  }, [heading, current])
  const destinations = projects.flatMap((p) => sections.map((tab) => ({
    id: p.id + '-' + tab, label: tab === 'overview' ? p.name : p.name + ' · ' + label(tab),
    group: 'Go to' as const, href: link(p.id, tab),
  })))
  return (
    <SidebarProvider className="fleet clApp rxWorkspace hub">
      <RelayRail active={active} pages={pages} settings mode={workspace.name} role={directory.user.name}
        pending={reviews.length} destinations={destinations} scope={workspace.name}
        workspace={<label className="clSwitch hubScope">
          <span className="clMonogram"><Layers size={17} aria-hidden /></span>
          <select aria-label="Workspace" value={workspace.id} onChange={(e) => change(e.target.value)}>
            {directory.workspaces.map((w) => <option key={w.id} value={w.id}>{w.name}</option>)}
          </select>
        </label>}
        footer={guestMode() ? null : <Button aria-label="Sign out" onClick={() => signOut()}><LogOut /><span>Sign out</span></Button>} />
      <main ref={main} className="flWrap" tabIndex={-1}>
        {guestMode() && <Suspense fallback={null}><GuestBar /></Suspense>}
        {!online && <p role="alert">Offline. Reconnect to refresh and make changes.</p>}
        {!pid ? <HubWorkspace /> : !project ?
          <ErrorState page title="Project unavailable" description="Check project access with your workspace owner."
            action={<a href="#/projects">Projects</a>} /> :
          <>
            <div className="hubTrail">
              <a href="#/projects">Projects</a><ChevronRight size={14} aria-hidden />
              <span>{project.name}</span><span className="hubRole">{label(project.role)}</span>
            </div>
            <nav className="hubTabs" aria-label="Project">
              {sections.map((tab) => (
                <a key={tab} aria-current={section === tab ? 'page' : undefined}
                  href={query(link(pid, tab), { env: tab === 'services' || tab === 'deployments' ? environment : undefined })}>
                  {label(tab)}
                </a>
              ))}
            </nav>
            <ProjectContent project={project} route={current} />
          </>}
      </main>
    </SidebarProvider>
  )
}

function ProjectContent({ project, route: current }: { project: Project; route: Route }) {
  const { section, params } = current
  const { reviews } = useHub()
  const review = params.get('review')
  if (review && !reviews.some((r) => r.id === review && reviewLink(r) === location.hash)) {
    return <EmptyState title="Review no longer available" description="The target changed or another member handled it."
      action={<a href="#/approvals"><ArrowLeft size={14} /> Reviews</a>} />
  }
  switch (section) {
    case 'overview': return <HubOverview project={project} />
    case 'settings': return <HubSettings project={project} />
    case 'tasks':
    case 'incidents': return <HubRecords project={project} section={section} />
    default: return <HubRuntime project={project} section={section} />
  }
}

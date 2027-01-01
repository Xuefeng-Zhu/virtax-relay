import { Button } from './components/ui/button'
import { useLayoutEffect, useState } from 'react'
import {
  ArrowRight,
  ChevronRight,
  FlaskConical,
  History,
  LockKeyhole,
  Network,
  Server,
  ShieldCheck,
} from 'lucide-react'
import { Directory, ComputeSteps } from './Cloud'
import { Connection, extension, usePrivateLinks } from './FleetLinks'
import { NativeRecords } from './NativeRecords'
import { firstSampleHost, preferredPool, savedCompute } from './defaultCompute'
import { operates, readyPool, tenantName, type Workspace } from './workspace'
import type { Target } from './links'
import { LandingPage } from './LandingPage'
import './firstUse.css'

// Unscoped local Fleet has its own emulator. The workspace launcher offers
// Atlas instead. Neither path has authority to register a host or dispatch to one.
export function Welcome({ sample, enabled = [] }: { sample?: () => void; enabled?: Target[] }) {
  const owner = enabled.includes('single')
  return (
    <section className="fuWelcome" aria-label="Get started">
      <div className="ovTitle">
        <h1>Choose your compute</h1>
        <p>Run a task, compare two fixes and keep a tested file. Choose where the work happens.</p>
      </div>
      <div className="fuOptions">
        <section className="fuOwn">
          <h2>
            <Server /> Bring your own compute
          </h2>
          <p>
            Connect a dedicated Linux VM or a single Virtax server. You control the host and approve
            which worker can run jobs.
          </p>
          <Button asChild>
            <a className="button outline" href="#/compute/single">
              {owner ? 'Verify private link' : 'Set up a VM'} <ArrowRight />
            </a>
          </Button>
          <a className="fuPair" href="#/compute/pair">
            <Network />
            Two workers with shared storage <ChevronRight />
          </a>
        </section>
        <section className="fuAlternatives box">
          <div>
            <h2>
              <FlaskConical /> Local sample
            </h2>
            <p>
              {sample
                ? 'Run a synthetic job on the built-in emulator.'
                : 'Link a simulated worker as the Atlas owner and run a sample job.'}{' '}
              No cloud access or charges.
            </p>
            {sample ? (
              <Button className="outline" onClick={sample}>
                Try sample <ArrowRight />
              </Button>
            ) : (
              <Button asChild>
                <a className="button outline" href="/?profile=atlas-owner#/fleet">
                  Try sample <ArrowRight />
                </a>
              </Button>
            )}
          </div>
          <a className="fuArchive" href="#/evidence/single">
            <History />
            <div>
              <b>Explore recorded runs</b>
              <span>Past AWS trials · Read only</span>
            </div>
            <ChevronRight />
          </a>
        </section>
      </div>
      <p className="fuNote">
        <LockKeyhole />
        Real compute requires a private owner link. Relay never asks for SSH keys or installs
        software on your VM.
      </p>
    </section>
  )
}

// This surface only displays instructions and recorded evidence. Cloud
// simulations never acquire the private endpoints of the owner gateway.
export function StartPage() {
  const [hash, setHash] = useState(location.hash)
  const view = extension(hash)
  const links = usePrivateLinks(false)
  const profiles = hash === '#profiles'
  const guide = view?.page === 'compute'
  const evidence = view?.page === 'evidence'
  useLayoutEffect(() => {
    const onChange = () => setHash(location.hash)
    window.addEventListener('hashchange', onChange)
    return () => window.removeEventListener('hashchange', onChange)
  }, [])
  useLayoutEffect(() => {
    const title = guide
      ? 'Prepare compute'
      : evidence
        ? 'Recorded runs'
        : profiles
          ? 'Sample workspaces'
          : 'Software factory'
    document.title = title + ' · Relay'
    // The shared evidence viewer links back to #/compute in both launchers.
    const anchor = hash === '#/compute' ? '#compute' : hash
    const section = ['#how-it-works', '#evidence', '#compute', '#profiles'].includes(anchor)
      ? document.getElementById(anchor.slice(1))
      : null
    if (section) {
      section.focus({ preventScroll: true })
      section.scrollIntoView()
    } else {
      if (guide || evidence) document.getElementById('first-use')?.focus({ preventScroll: true })
      window.scrollTo(0, 0)
    }
  }, [hash, guide, evidence, profiles])
  if (!profiles && !guide && !evidence) return <LandingPage />
  return (
    <div className="fleet lnApp">
      <header>
        <nav className="flWrap fuNav" aria-label="Get started">
          <a className="brand" href="#/fleet" aria-label="Relay home">
            <img src="/symbol.svg" alt="" />
            Relay
          </a>
          <span>{guide ? 'Setup guide' : evidence ? 'Recorded AWS' : 'Get started'}</span>
          <a href={profiles ? '#/fleet' : '#profiles'}>
            {profiles ? 'Back to home' : 'Sample workspaces'} <ArrowRight />
          </a>
        </nav>
      </header>
      <main className="flWrap" tabIndex={-1} id="first-use">
        {guide ? (
          <Connection key={view.target} target={view.target} links={links} />
        ) : evidence ? (
          <NativeRecords key={view.target} target={view.target} />
        ) : (
          <div className="fuHome">
            <section id="profiles" tabIndex={-1} aria-label="Sample workspaces">
              <Directory compact />
            </section>
          </div>
        )}
      </main>
    </div>
  )
}

export function WorkspaceStart({
  ws,
  add,
  start,
  busy,
  offline,
}: {
  ws: Workspace
  add: () => void
  start: () => void
  busy: boolean
  offline: boolean
}) {
  const ready = ws.pools.filter(readyPool)
  const paused = ws.pools.filter((p) => p.status !== 'unlinked' && !readyPool(p))
  const linked = ready.length > 0
  const canRun = operates(ws.role) && (ws.role !== 'operator' || ws.operator_enabled)
  const owner = ws.role === 'owner'
  const target = ready.length === 1 ? ready[0] : undefined
  const name = ws.simulated ? tenantName[ws.tenant] : 'Private Virtax'
  if (ws.simulated && !offline && canRun && (linked || (owner && !ws.pools.length))) {
    const preferred = preferredPool(ws.profile, ready)
    const sample = !savedCompute(ws.profile) && firstSampleHost(ws)
    const hint = preferred
      ? `${preferred.name} is your default compute. You can change it in Compute.`
      : sample
        ? `Creating your first task links ${sample.name} for simulated runs.`
        : linked
          ? 'Set a new default in Compute before creating a task.'
          : 'Connect a simulated compute pool before saving your task.'
    return (
      <section className="fuStart">
        <div className="ovTitle">
          <h1>Start your first task</h1>
          <p>{name} · Local simulation · No cloud charges</p>
        </div>
        <div className="box fuTask fuExample">
          <div>
            <h2>Describe a change</h2>
            <p>Choose a project and enter your requirement. Review the plan before running it.</p>
          </div>
          <div className="fuActions">
            {busy ? (
              <Button variant="default" size="lg" disabled>New task</Button>
            ) : (
              <Button asChild variant="default" size="lg">
                <a href="#/tasks/new">New task <ArrowRight /></a>
              </Button>
            )}
            <Button asChild size="lg">
              <a href="#/projects">Open projects</a>
            </Button>
          </div>
          <div className="fuCompute">
            <Server size={16} aria-hidden />
            <p>{hint}</p>
            {linked ? (
              <Button asChild variant="link">
                <a href="#/compute">View compute</a>
              </Button>
            ) : (
              <Button variant="outline" disabled={busy} onClick={add}>Add compute</Button>
            )}
          </div>
        </div>
        {linked ? (
          <div className="fuActions fuSampleJobs">
            <span>Sample job · Duration parser</span>
            <Button disabled={busy} onClick={start}>Run first job</Button>
            <Button asChild variant="link">
              <a href="#/templates">Run a reviewed inventory template</a>
            </Button>
          </div>
        ) : (
          <div className="fuNextUp">
            <a href="/#/compute/single">Have your own VM? Open the setup guide <ArrowRight /></a>
          </div>
        )}
      </section>
    )
  }
  const next = offline
    ? 'Check the connection'
    : linked
      ? canRun
        ? 'Run your first job'
        : 'Compute is ready'
      : paused.length
        ? 'Reconnect your compute'
        : owner
          ? 'Add compute to ' + name
          : 'Waiting for compute'
  const action = linked
    ? target
      ? target.name +
        ' · ' +
        target.nodes.length +
        ' authorized ' +
        (target.nodes.length === 1 ? 'node' : 'nodes') +
        ' · ' +
        (target.capacity - target.used) +
        ' of ' +
        target.capacity +
        ' slots free'
      : ready.length + ' authorized pools. Choose one when creating the job.'
    : paused.length
      ? 'Dispatch is paused. Reconnect the original pool to use it again.'
      : ws.simulated
        ? 'Choose a sample cluster or Linux host, check compatibility and allow dispatch to selected nodes.'
        : 'Check worker-0 on the dedicated Virtax server, then grant dispatch for one synthetic job.'
  return (
    <section className="fuStart">
      <div className="ovTitle">
        <h1>{next}</h1>
        <p>
          {name} · {ws.role} ·{' '}
          {ws.simulated
            ? 'Local simulation. No cloud connection.'
            : 'Private owner link. Jobs can incur host charges.'}
        </p>
      </div>
      <div className="box fuTask">
        <ComputeSteps step={linked ? 4 : paused.length ? 2 : 1} />
        <div className="fuNext">
          {linked ? <ShieldCheck /> : <Server />}
          <div>
            <h2>
              {offline
                ? 'Last known state'
                : linked
                  ? 'Ready for dispatch'
                  : paused.length
                    ? 'Authorization needs attention'
                    : ws.pools.length
                      ? 'Compute unlinked'
                      : 'No authorized workers'}
            </h2>
            <p>
              {!owner && !linked
                ? 'Ask your workspace owner to ' +
                  (paused.length ? 'reconnect a pool.' : 'link a compute pool.')
                : action}
            </p>
            {!canRun && <p>Viewers can inspect jobs. Ask an operator or owner to start a run.</p>}
          </div>
          {linked && canRun ? (
            <Button variant="default" className="dark" disabled={busy} onClick={start}>
              Run first job <ArrowRight />
            </Button>
          ) : !linked && owner && !paused.length ? (
            <Button variant="default" className="dark" disabled={busy} onClick={add}>
              Add compute <ArrowRight />
            </Button>
          ) : (
            <Button asChild>
              <a href="#/compute" className="button outline">
                View compute <ArrowRight />
              </a>
            </Button>
          )}
        </div>
      </div>
      <div className="fuNextUp">
        {ws.simulated && (
          <>
            <h2>Review a software change</h2>
            <p>
              Keep the specification, checks, failed attempts and PR draft together in one project
              task.
            </p>
            <a href="#/projects">
              Open projects <ArrowRight />
            </a>
          </>
        )}
        <h2>{ws.simulated ? 'Sample job · Duration parser' : 'First task · Duration parser'}</h2>
        <p>
          Compare two changes to <code>duration.py</code> against eight tests. Select and download
          the passing file. No model calls or publication required.
        </p>
        {ws.simulated && linked && canRun && (
          <a href="#/templates">
            Run a reviewed inventory template <ArrowRight />
          </a>
        )}
        {ws.simulated && !linked && (
          <a href="/#/compute/single">
            Have your own VM? Open the setup guide <ArrowRight />
          </a>
        )}
      </div>
    </section>
  )
}

import { Badge } from './components/ui/badge'
import { Button } from './components/ui/button'
import { useState, type ReactNode } from 'react'
import { workTitle, taskHref, stageInfo, latestVersion, type useWorkIndex } from './WorkIndex'
import { Loading } from './components/ui/skeleton'
import {
  BookMarked,
  GitFork,
  FolderGit2,
  GitBranch,
  ChevronRight,
  ExternalLink,
  Plus,
  FileCode2,
  GitPullRequest,
} from 'lucide-react'
import './projectStudio.css'

type Pin = {
  repo: string
  branch: string
  revision: string
}

type Preset = {
  id: string
  label: string
  file: string
}

type ProjectStudioProps = {
  index: ReturnType<typeof useWorkIndex>
  imports?: boolean
  profile: string
  owner: boolean
  readOnly: boolean
  grants: { id: string; generation: number }[]
  pins: Pin[]
  pinsUnavailable: boolean
  presets: Preset[]
  current: string
  choose: (id: string) => void
  children: ReactNode
}

const REPO_PATTERN = /^[A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+$/
const REVISION_PATTERN = /^[0-9a-fA-F]{7,40}$/

function revisionUrl(pin: Pin): string | null {
  if (!REPO_PATTERN.test(pin.repo) || !REVISION_PATTERN.test(pin.revision)) {
    return null
  }
  return `https://github.com/${pin.repo}/tree/${pin.revision}`
}

export function ProjectStudio({
  pins,
  grants,
  imports,
  profile,
  owner,
  readOnly,
  index,
  pinsUnavailable,
  presets,
  current,
  choose,
  children,
}: ProjectStudioProps) {
  const [showAll, setShowAll] = useState(false)
  const sampleKey = 'relay-samples:' + profile
  const [expanded, expand] = useState(() => {
    try {
      return sessionStorage.getItem(sampleKey) === 'open'
    } catch {
      return false
    }
  })
  const catalogHint = pinsUnavailable
    ? 'Open the catalog to retry.'
    : imports === undefined
      ? 'Checking import availability…'
      : !imports
        ? 'Import is off in this workspace. Browse the local catalog and saved revisions.'
        : owner
          ? 'Pin a public revision for review. Importing does not run the code.'
          : 'Browse saved revisions. Only owners can import a repository.'
  return (
    <div className="fxPage rxStudio">
      <header className="rxHeader">
        <div className="rxHeaderText">
          <h1>Software projects</h1>
          <p className="rxSubtle">
            {readOnly
              ? 'Inspect saved tasks and verified outputs. This workspace is read-only.'
              : 'Choose a project and decide what a successful change looks like.'}
          </p>
        </div>
      </header>

      {index.briefGate && owner && <section className="rxStart" aria-labelledby="brief-title">
      <div className="rxSource"><FolderGit2 size={16}/> GitHub <Badge>Next.js · Agent CLI</Badge></div><div className="rxStartLine"><div><h2 id="brief-title">Public Next.js project</h2><p>Choose a GitHub branch and describe what should change. Review the plan before agents build and verify a fix.</p></div>
      {!index.briefGate.started && index.briefGate.available?<Button asChild variant="default" size="lg"><a href="#/projects/catalog"><Plus size={16}/>New GitHub task</a></Button>:<Button asChild><a href="#/tasks">Review tasks</a></Button>}</div>
      <div className="rxOutputs"><span>Read-only GitHub</span><span>Local build · real Chrome</span><span>{index.briefGate.started?'One task bound':index.briefGate.available?'One task available':'Session expired'}</span></div></section>}
      {index.nextFlow && owner && <section className="rxStart" aria-labelledby="flow-start-title">
        <div className="rxSource"><FolderGit2 size={16}/> GitHub <Badge>Next.js · Agent CLI</Badge></div>
        <div className="rxStartLine">
          <div><h2 id="flow-start-title">Fix a user journey</h2>
          <p>Describe the behavior you expect. QA explores the running app, then checks a proposed fix before it reaches you.</p></div>
          {index.nextFlow.available ? <Button asChild variant="default" size="lg"><a href="#/projects/catalog"><Plus size={16}/>New GitHub task</a></Button> : <Button asChild><a href="#/tasks">Review tasks</a></Button>}
        </div>
        <div className="rxOutputs"><span>{index.nextFlow.projects.length} reviewed public revisions</span><span>Local build · real Chrome</span><span>{index.nextFlow.available?'One launch available':'Launch permit unavailable'}</span></div>
      </section>}
      {index.shop && owner && <section className="rxStart" aria-labelledby="shop-start-title">
        <div className="rxSource">
          <FolderGit2 size={16}/> {index.shop.snapshot.repo} <Badge>Next.js · Agent CLI</Badge>
        </div>
        <div className="rxStartLine">
          <div>
            <h2 id="shop-start-title">Check and repair the shopping cart</h2>
            <p>Let QA investigate a repeat purchase in Chrome. Relay checks the proposed code, rebuilds the store and hands you the evidence for approval.</p>
          </div>
          {index.shop.available ? <Button asChild variant="default" size="lg"><a href="#/projects/catalog"><Plus size={16}/>New GitHub task</a></Button> : <Badge>Run permit unavailable</Badge>}
        </div>
        <div className="rxOutputs"><span>Public revision · {index.shop.snapshot.revision.slice(0,10)}</span><span>Local build</span><span>No publishing</span></div>
      </section>}
      {index.formAgent && owner && imports && (
        <section className="rxStart" aria-labelledby="gh-start-title">
          <div className="rxSource">
            <FolderGit2 size={16} /> Public GitHub <Badge>Agent CLI · Browser QA</Badge>
          </div>
          <div className="rxStartLine">
            <div>
              <h2 id="gh-start-title">
                {index.formAgent === 'pages'
                  ? 'Build a feature across pages'
                  : index.formAgent === 'journey'
                    ? 'Change a customer-facing form'
                    : index.formAgent === 'app'
                      ? 'Change how a React app behaves'
                      : 'Change a form in your repository'}
              </h2>
              <p>
                {index.formAgent === 'pages'
                  ? 'Pick the reviewed Next.js app. Describe how to reopen completed work, then follow QA through the production build in Chrome.'
                  : index.formAgent === 'journey'
                    ? 'Describe a rule for a public GitHub project. Check what customers can enter before and after the change in Chrome.'
                    : index.formAgent === 'app'
                      ? 'Pick a supported GitHub project. Describe when a new task counts as a duplicate, then compare the original and patched apps in Chrome.'
                      : 'Choose a public HTML page, describe a validation rule and check it in Chrome before approving a patch.'}
              </p>
            </div>
            <Button asChild variant="default" size="lg">
              <a href="#/projects/catalog">
                <Plus size={16} />
                New GitHub task
              </a>
            </Button>
          </div>
          <div className="rxOutputs">
            <span>Read-only GitHub</span>
            <span>Independent QA</span>
            <span>Local PR draft</span>
          </div>
        </section>
      )}
      <section className="rxStart" aria-labelledby="orders-start-title">
        <div className="rxSource">
          <GitBranch aria-hidden size={16} /> Northwind Orders <span>/</span>{' '}
          <code>exporter.py</code>
          <Badge>Local web app</Badge>
        </div>
        <div className="rxStartLine">
          <div>
            <h2 id="orders-start-title">Export filtered orders</h2>
            <p>
              Choose which orders belong in a CSV. Try both apps and inspect the files a browser
              actually downloaded.
            </p>
          </div>
          <Button asChild variant={index.formAgent ? 'outline' : 'default'} size="lg">
            <a href={readOnly ? '#/tasks' : '#/tasks/new/orders'}>
              {!readOnly && <Plus aria-hidden size={16} />}
              {readOnly ? 'View order tasks' : 'Create order task'}
            </a>
          </Button>
        </div>
        <div className="rxOutputs">
          <span>
            <GitFork aria-hidden size={15} /> Two previews
          </span>
          <span>
            <GitPullRequest aria-hidden size={15} /> Runnable PR draft
          </span>
          <span>Northwind adaptation · 766fd0d</span>
          <span>Synthetic data</span>
        </div>
      </section>
      <section className="rxStart" aria-labelledby="rx-start-title">
        <div className="rxSource">
          <GitBranch aria-hidden size={16} /> vercel/ms <span>/</span> <code>index.js</code>{' '}
          <Badge>Local replay</Badge>
        </div>
        <div className="rxStartLine">
          <div>
            <h2 id="rx-start-title">Support fortnight units</h2>
            <p>Define acceptance checks, compare two recorded fixes and export a local PR draft.</p>
          </div>
          <Button asChild variant="outline" size="lg">
            <a href={readOnly ? '#/tasks' : '#/tasks/new'}>
              {!readOnly && <Plus aria-hidden size={16} />}
              {readOnly ? 'View tasks' : 'New task'}
            </a>
          </Button>
        </div>
        <div className="rxOutputs">
          <span>
            <GitFork aria-hidden size={15} /> Two branches
          </span>
          <span>
            <GitPullRequest aria-hidden size={15} /> PR draft ZIP
          </span>
          <span>Fortnight v1 · 1c6264b</span>
          <span>No GitHub writes</span>
        </div>
      </section>
      {index.error ? (
        <p role="alert" className="rxAlert">
          Saved tasks unavailable.{' '}
          <Button size="sm" onClick={index.reload}>
            Retry
          </Button>
        </p>
      ) : index.loading && !index.items.length ? (
        <Loading rows={1}>Loading tasks…</Loading>
      ) : (
        index.items.length > 0 && (
          <section className="rxSection" aria-labelledby="rx-saved-heading">
            <div className="rxRecentTitle">
              <h2 id="rx-saved-heading">Recent tasks</h2>
              {index.items.length > 4 && (
                <Button
                  size="sm"
                  variant="link"
                  aria-expanded={showAll}
                  onClick={() => setShowAll(!showAll)}
                >
                  {showAll ? 'Show recent' : 'View all ' + index.items.length}
                </Button>
              )}
            </div>
            <ul className="rxList">
              {(showAll ? index.items : index.items.slice(0, 4)).map((item) => {
                const version = latestVersion(item)
                if (!version) return null
                const stage = stageInfo(version, item.task, grants)
                return (
                  <li key={item.id}>
                    <a
                      href={taskHref(item)}
                      data-run-id={version.run_id ?? undefined}
                      className="rxProjectRow"
                    >
                      <span>
                        {workTitle(item)}{' '}
                        <code>
                          v{version.number} · {item.id.slice(3, 11)}
                        </code>
                      </span>
                      <Badge
                        variant={
                          stage.tone === 'done'
                            ? 'positive'
                            : ['held', 'blocked'].includes(stage.tone)
                              ? 'warning'
                              : 'neutral'
                        }
                      >
                        {stage.label}
                      </Badge>
                      <ChevronRight size={16} aria-hidden />
                    </a>
                  </li>
                )
              })}
            </ul>
          </section>
        )
      )}

      <section className="rxSection" aria-labelledby="rx-workflows-heading">
        <h2 id="rx-workflows-heading">Other ways to start</h2>
        <div className="rxList">
          <div className="rxRow">
            <span className="rxRowIcon">
              <FolderGit2 size={18} aria-hidden />
            </span>
            <div className="rxRowBody">
              <a
                className="rxRowLink"
                href="#/projects/repo"
                aria-label="Public repository · vercel/ms exercise"
              >
                Public repository
              </a>
              <p className="rxRowText">
                Inspect the pinned vercel/ms source and available agent options.
              </p>
            </div>
            <ChevronRight size={17} aria-hidden className="rxChevron" />
          </div>
          <div className="rxRow">
            <span className="rxRowIcon">
              <BookMarked size={18} aria-hidden />
            </span>
            <div className="rxRowBody">
              <a className="rxRowLink" href="#/projects/catalog">
                {owner && imports ? 'Connect GitHub' : 'GitHub catalog'}
              </a>
              <p className="rxRowText">{catalogHint}</p>
            </div>
            <ChevronRight size={17} aria-hidden className="rxChevron" />
          </div>
          <details
            className="rxSamples"
            open={expanded}
            onToggle={(event) => {
              const open = event.currentTarget.open
              expand(open)
              try {
                sessionStorage.setItem(sampleKey, open ? 'open' : 'closed')
              } catch {
                /* optional preference */
              }
            }}
          >
            <summary className="rxRow">
              <span className="rxRowIcon">
                <FileCode2 size={18} aria-hidden />
              </span>
              <span className="rxRowBody">
                <strong>Single-file samples</strong>
                <span className="rxRowText">
                  Try Timers or Parking on simulated compute. Download a Python file and optionally
                  send a test CI report.
                </span>
              </span>
              <ChevronRight size={17} aria-hidden className="rxChevron" />
            </summary>
            <div className="rxSamplesBody">
              <div className="rxTabs" role="group" aria-label="Project">
                {presets.map((preset) => (
                  <Button
                    variant="plain"
                    key={preset.id}
                    type="button"
                    className="rxTab"
                    aria-pressed={current === preset.id}
                    onClick={() => choose(preset.id)}
                  >
                    {preset.label}
                  </Button>
                ))}
              </div>

              <div className="rxEditorRegion">{children}</div>
            </div>
          </details>
        </div>
      </section>
      {pinsUnavailable && (
        <p className="rxAlert" role="alert">
          Saved GitHub revisions are unavailable right now. Workflows and sample tasks are still
          accessible.
        </p>
      )}

      {pins.length > 0 && (
        <section className="rxSection" aria-labelledby="rx-pins-heading">
          <h2 id="rx-pins-heading">Saved GitHub revisions</h2>
          <ul className="rxList">
            {pins.map((pin) => {
              const url = revisionUrl(pin)
              const body = (
                <>
                  <span className="rxMono rxPinRepo">{pin.repo}</span>
                  <span className="rxPinBranch">
                    <GitBranch size={14} aria-hidden="true" />
                    {pin.branch}
                  </span>
                  <code className="rxPinHash">{pin.revision.slice(0, 7)}</code>
                  {url && <ExternalLink size={14} aria-hidden="true" className="rxPinExternal" />}
                </>
              )
              return (
                <li key={`${pin.repo}/${pin.branch}@${pin.revision}`} className="rxPinRow">
                  {url ? (
                    <a className="rxPinLink" href={url} target="_blank" rel="noreferrer">
                      {body}
                    </a>
                  ) : (
                    <span className="rxPinLink rxPinStatic">{body}</span>
                  )}
                </li>
              )
            })}
          </ul>
        </section>
      )}
    </div>
  )
}

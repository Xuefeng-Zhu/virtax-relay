import { Badge } from './components/ui/badge'
import { Button } from './components/ui/button'
import type { ReactNode } from 'react'
import { Link2, GitFork, FolderGit2, GitBranch, ChevronRight, ExternalLink } from 'lucide-react'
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
  pinsUnavailable,
  presets,
  current,
  choose,
  children,
}: ProjectStudioProps) {
  return (
    <div className="fxPage rxStudio">
      <header className="rxHeader">
        <div className="rxHeaderText">
          <h1>Software projects</h1>
          <p className="rxSubtle">Pin a GitHub revision or start with a sample project.</p>
        </div>
        <Button asChild variant="default">
          <a className="rxConnect" href="#/projects/catalog">
            <Link2 size={16} aria-hidden="true" />
            Connect GitHub
          </a>
        </Button>
      </header>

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

      <section className="rxSection" aria-labelledby="rx-workflows-heading">
        <h2 id="rx-workflows-heading">Repository workflows</h2>
        <ul className="rxList">
          <li className="rxRow">
            <span className="rxRowIcon" aria-hidden="true">
              <GitFork size={18} />
            </span>
            <div className="rxRowBody">
              <a className="rxRowLink" href="#/projects/workstreams" aria-label="Workstreams">
                Workstreams
              </a>
              <p className="rxRowText">Write a spec, compare fixes and export a PR draft.</p>
              <div className="rxRowMeta">
                <span className="rxMono">vercel/ms</span>
                <Badge className="rxTag">Local replay</Badge>
              </div>
            </div>
            <ChevronRight size={17} aria-hidden="true" className="rxChevron" />
          </li>
          <li className="rxRow">
            <span className="rxRowIcon" aria-hidden="true">
              <FolderGit2 size={18} />
            </span>
            <div className="rxRowBody">
              <a
                className="rxRowLink"
                href="#/projects/repo"
                aria-label="Public repository · vercel/ms exercise"
              >
                Public repository
              </a>
              <p className="rxRowText">Review the pinned source and available agent options.</p>
              <div className="rxRowMeta">
                <span className="rxMono">vercel/ms</span>
              </div>
            </div>
            <ChevronRight size={17} aria-hidden="true" className="rxChevron" />
          </li>
        </ul>
      </section>

      <section className="rxSection" aria-labelledby="rx-samples-heading">
        <h2 id="rx-samples-heading">Sample tasks</h2>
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
        <p className="rxNote">Compare preset fixes on simulated compute.</p>
      </section>

      <div className="rxEditorRegion">{children}</div>
    </div>
  )
}

import { Loading } from './components/ui/skeleton'
import { EmptyState } from './ui'
import { Input } from './components/ui/input'
import { Button } from './components/ui/button'
import { NativeSelect, NativeSelectOption } from './components/ui/native-select'
import { useId, useRef, useState } from 'react'
import type { KeyboardEvent } from 'react'
import {
  ExternalLink,
  FileSearch,
  GitBranch,
  FolderGit2,
  ArrowRight,
  Bookmark,
  BookMarked,
  Search,
} from 'lucide-react'
import './githubPicker.css'

export type Pin = { repo: string; revision: string; path: string; branch?: string }

export type BookmarkRow = { repo: string; branch: string; revision: string }
type Inventory = { login: string; repos: string[]; more: boolean }
type Props = {
  app?: boolean
  html?: boolean
  journey?: boolean
  account: boolean
  pins: BookmarkRow[]
  onPins: (rows: BookmarkRow[]) => void
  locked: boolean
  api: <T>(url: string, method: string, body: unknown, key: string) => Promise<T>
  tenant: string
  onPick: (pin: Pin | null) => void
}

type Inspect = { repo: string; default_branch: string; branches: string[] }
type Files = {
  repo: string
  branch: string
  revision: string
  paths: string[]
  truncated?: boolean
  reason?: string
  framework?: string
  signals?: string[]
  license_path?: string
}

const OTHER = ':custom'
const seg = (s: string) => s.split('/').map(encodeURIComponent).join('/')

export function GitHubPicker({
  app = false,
  html = false,
  journey = false,
  locked,
  api,
  tenant,
  account,
  onPick,
  pins,
  onPins,
}: Props) {
  const example = journey
    ? 'yegor256/tacit'
    : app
      ? 'mee-akankshaa/nextjs-todo-app'
      : html
        ? 'StartBootstrap/startbootstrap-clean-blog'
        : 'microsoft/vscode'
  const uid = useId()
  const [repoInput, setRepoInput] = useState('')
  const [inspect, setInspect] = useState<Inspect | null>(null)
  const [branch, setBranch] = useState('')
  const [customBranch, setCustomBranch] = useState('')
  const [files, setFiles] = useState<Files | null>(null)
  const [filter, setFilter] = useState('')
  const [picked, setPicked] = useState('')
  const [pending, setPending] = useState(false)
  const [error, setError] = useState('')
  const [status, setStatus] = useState('')
  const seq = useRef(0)
  const [mine, setMine] = useState(account)
  const [inventory, setInventory] = useState<Inventory>()
  const [query, setQuery] = useState('')
  const [page, setPage] = useState(0)
  const chosen = inspect?.repo
  const results =
    inventory?.repos.filter((name) => name.toLowerCase().includes(query.trim().toLowerCase())) ?? []
  const pinned =
    files &&
    pins.some(
      (item) =>
        item.repo === files.repo &&
        item.revision === files.revision &&
        item.branch === files.branch,
    )
  async function load(pageNumber: number) {
    if (busy) return
    reset('Reading public repositories…')
    setPending(true)
    try {
      const next = await api<Inventory>(
        '/api/repository/github/owned',
        'POST',
        { page: pageNumber, consent: true },
        newKey(),
      )
      const repos =
        pageNumber > 1 && inventory?.login === next.login
          ? [...new Set([...inventory.repos, ...next.repos])]
          : next.repos
      setInventory({ ...next, repos })
      setPage(pageNumber)
      setStatus('')
    } catch (e) {
      setInventory(undefined)
      setPage(0)
      setError(e instanceof Error ? e.message : 'Unable to load repositories.')
      setStatus('')
    } finally {
      setPending(false)
    }
  }
  async function bookmark() {
    if (busy || !files || pinned) return
    const { repo, branch, revision } = files
    setError('')
    setPending(true)
    setStatus('Confirming branch head…')
    try {
      const data = await api<{ pins: BookmarkRow[] }>(
        '/api/repository/github/pin',
        'POST',
        { repo, branch, revision, consent: true },
        newKey(),
      )
      onPins(data.pins)
      setStatus('Saved to this workspace. No source files imported.')
    } catch (e) {
      invalidate()
      setError(e instanceof Error ? e.message : 'Could not save this version.')
    } finally {
      setPending(false)
    }
  }

  const busy = pending || locked
  const newKey = () => 'relay.ui1:' + tenant + ':owner:' + crypto.randomUUID()
  const noSubmit = (e: KeyboardEvent<HTMLElement>) => {
    if (e.key === 'Enter') e.preventDefault()
  }

  function invalidate() {
    seq.current += 1
    setPending(false)
    setFiles(null)
    setFilter('')
    setPicked('')
    setError('')
    setStatus('')
    onPick(null)
  }

  function reset(message = '') {
    setInspect(null)
    setBranch('')
    setCustomBranch('')
    invalidate()
    setStatus(message)
  }

  async function findBranches(repo = repoInput.trim()) {
    if (!repo || busy) return
    reset('Reading public GitHub metadata anonymously…')
    const my = ++seq.current
    setPending(true)
    try {
      const res = await api<Inspect>(
        '/api/repository/github/inspect',
        'POST',
        { repo, consent: true },
        newKey(),
      )
      if (seq.current !== my) return
      setInspect(res)
      setBranch(res.default_branch)
      setStatus('')
    } catch (err) {
      if (seq.current !== my) return
      setError(err instanceof Error ? err.message : 'Could not read public repository metadata.')
      setStatus('')
      onPick(null)
    } finally {
      if (seq.current === my) setPending(false)
    }
  }

  async function findFiles() {
    const name = branch === OTHER ? customBranch.trim() : branch
    if (!inspect || !name || busy) return
    invalidate()
    const my = ++seq.current
    setPending(true)
    setStatus('Listing candidate paths…')
    try {
      const res = await api<Files>(
        app
          ? '/api/repository/github/app-files'
          : html
            ? '/api/repository/github/html-files'
            : '/api/repository/github/files',
        'POST',
        { repo: inspect.repo, branch: name, consent: true },
        newKey(),
      )
      if (seq.current !== my) return
      setFiles(res)
      setStatus('')
    } catch (err) {
      if (seq.current !== my) return
      const message = err instanceof Error ? err.message : 'Could not list repository files.'
      setError(
        app && message.includes('no matching reviewed project')
          ? 'This branch does not match a reviewed app. Choose another branch or select Change to try Next.js Todo App or React TodoMVC. No dependencies were installed.'
          : message,
      )
      setStatus('')
      onPick(null)
    } finally {
      if (seq.current === my) setPending(false)
    }
  }

  const branchOptions = inspect?.branches ?? []
  const effectiveBranch = branch === OTHER ? customBranch.trim() : branch
  const visiblePaths = files
    ? files.paths.filter((p) => p.toLowerCase().includes(filter.trim().toLowerCase()))
    : []
  const commitUrl = files
    ? 'https://github.com/' + seg(files.repo) + '/commit/' + encodeURIComponent(files.revision)
    : ''
  const fileUrl =
    files && picked
      ? 'https://github.com/' +
        seg(files.repo) +
        '/blob/' +
        encodeURIComponent(files.revision) +
        '/' +
        seg(picked)
      : ''

  return (
    <section className="ghp" aria-labelledby={uid + '-title'}>
      <div className="ghp-head">
        <FolderGit2 size={18} aria-hidden />
        <h2 className="ghp-title" id={uid + '-title'}>
          {chosen || 'Choose a repository'}
        </h2>
        {chosen && (
          <Button
            variant="link"
            type="button"
            className="ghp-reset"
            disabled={busy}
            onClick={() => reset()}
          >
            Change
          </Button>
        )}
      </div>
      {!chosen && (
        <>
          {account && (
            <div className="ghp-modes" role="group" aria-label="Repository source">
              <Button
                variant="plain"
                type="button"
                disabled={busy}
                aria-pressed={mine}
                onClick={() => {
                  setMine(true)
                  reset()
                }}
              >
                My repositories
              </Button>
              <Button
                variant="plain"
                type="button"
                disabled={busy}
                aria-pressed={!mine}
                onClick={() => {
                  setMine(false)
                  reset()
                }}
              >
                Public URL
              </Button>
            </div>
          )}
          {mine ? (
            inventory ? (
              <>
                <div className="ghp-inline">
                  <strong>@{inventory.login}</strong>
                  <span className="ghp-note">
                    {inventory.repos.length} public repositories loaded
                  </span>
                  <Button
                    variant="link"
                    type="button"
                    className="ghp-reset"
                    disabled={busy}
                    onClick={() => void load(1)}
                  >
                    Refresh
                  </Button>
                </div>
                <Input
                  type="search"
                  aria-label="Filter my repositories"
                  autoComplete="off"
                  placeholder="Filter loaded repositories…"
                  value={query}
                  onKeyDown={noSubmit}
                  onChange={(e) => setQuery(e.target.value)}
                />
                <div className="ghp-list" aria-label="Public repositories">
                  {results.map((repo) => (
                    <Button
                      variant="plain"
                      key={repo}
                      type="button"
                      className="ghp-repo"
                      disabled={busy}
                      onClick={() => void findBranches(repo)}
                    >
                      <FolderGit2 size={16} aria-hidden />
                      <span>{repo.split('/')[1]}</span>
                      <ArrowRight size={15} aria-hidden />
                    </Button>
                  ))}
                  {!results.length && !pending && (
                    <EmptyState
                      compact
                      icon={<Search />}
                      title="No matches in this list."
                      description={`Only public repositories owned by @${inventory.login} appear here.`}
                    />
                  )}
                </div>
                {inventory.more && (
                  <Button
                    type="button"
                    className="ghp-btn"
                    disabled={busy}
                    onClick={() => void load(page + 1)}
                  >
                    Load more repositories
                  </Button>
                )}
              </>
            ) : (
              <div className="ghp-intro">
                <h3>Use your signed-in GitHub account</h3>
                <p>
                  Relay uses GitHub CLI on this computer to list public repositories you own.
                  Private and organization repositories stay out of the list.
                </p>
                <Button
                  variant="default"
                  type="button"
                  className="ghp-btn ghp-btn-accent"
                  disabled={busy}
                  onClick={() => void load(1)}
                >
                  Show my repositories <ArrowRight size={15} aria-hidden />
                </Button>
              </div>
            )
          ) : (
            <div className="ghp-row">
              <label className="ghp-label" htmlFor={uid + '-repo'}>
                GitHub repository
              </label>
              <div className="ghp-inline">
                <Input
                  id={uid + '-repo'}
                  className="ghp-input"
                  type="text"
                  value={repoInput}
                  placeholder={example}
                  disabled={busy}
                  autoComplete="off"
                  spellCheck={false}
                  onChange={(e) => {
                    setRepoInput(e.target.value)
                    reset()
                  }}
                  onKeyDown={(e) => {
                    if (e.key === 'Enter') {
                      e.preventDefault()
                      void findBranches()
                    }
                  }}
                />
                <Button
                  type="button"
                  className="ghp-btn"
                  disabled={busy}
                  onClick={() => {
                    setRepoInput(example)
                    reset()
                  }}
                >
                  {journey
                    ? 'Try Tacit'
                    : app
                      ? 'Try Next.js'
                      : html
                        ? 'Try Clean Blog'
                        : 'Try VS Code'}
                </Button>
                {journey && (
                  <Button
                    type="button"
                    className="ghp-btn"
                    disabled={busy}
                    onClick={() => {
                      setRepoInput('picocss/examples')
                      reset()
                    }}
                  >
                    Try Pico
                  </Button>
                )}
                {app && (
                  <Button
                    type="button"
                    className="ghp-btn"
                    disabled={busy}
                    onClick={() => {
                      setRepoInput('tastejs/todomvc')
                      reset()
                    }}
                  >
                    Try React
                  </Button>
                )}
                <Button
                  variant="default"
                  type="button"
                  className="ghp-btn ghp-btn-accent"
                  disabled={busy || !repoInput.trim()}
                  onClick={() => void findBranches()}
                >
                  <GitBranch size={13} aria-hidden="true" />
                  Find branches
                </Button>
              </div>
              <p className="ghp-note">
                Use owner/repo or a public github.com URL. Metadata is read anonymously.
              </p>
            </div>
          )}
        </>
      )}
      {inspect && (
        <div className="ghp-row">
          <label className="ghp-label" htmlFor={uid + '-branch'}>
            GitHub branch
          </label>
          <div className="ghp-inline">
            <NativeSelect
              id={uid + '-branch'}
              className="ghp-select"
              value={branch}
              disabled={busy}
              onChange={(e) => {
                setBranch(e.target.value)
                invalidate()
              }}
            >
              {branchOptions.map((b) => (
                <NativeSelectOption key={b} value={b}>
                  {b}
                  {b === inspect.default_branch ? ' (default)' : ''}
                </NativeSelectOption>
              ))}
              <NativeSelectOption value={OTHER}>Other branch…</NativeSelectOption>
            </NativeSelect>
            <Button
              variant="default"
              type="button"
              className="ghp-btn ghp-btn-accent"
              disabled={busy || !effectiveBranch}
              onClick={() => void findFiles()}
            >
              <FileSearch size={13} aria-hidden="true" />
              Review revision
            </Button>
          </div>
          {branch === OTHER && (
            <Input
              className="ghp-input"
              type="text"
              value={customBranch}
              placeholder="Type a branch name"
              aria-label="Custom branch name"
              disabled={busy}
              autoComplete="off"
              spellCheck={false}
              onChange={(e) => {
                setCustomBranch(e.target.value)
                invalidate()
              }}
              onKeyDown={(e) => {
                if (e.key === 'Enter') {
                  e.preventDefault()
                  void findFiles()
                }
              }}
            />
          )}
          <p className="ghp-note">
            Choose a branch to check its current commit and available{' '}
            {app ? 'reviewed entry points' : html ? 'HTML pages' : 'UI text files'}.
          </p>
        </div>
      )}

      {files && (
        <div className="ghp-row">
          <div className="ghp-revision">
            <div>
              <span className="ghp-note">Reviewed commit</span>
              <a className="ghp-link ghp-mono" href={commitUrl} target="_blank" rel="noreferrer">
                {files.revision.slice(0, 12)} <ExternalLink size={12} aria-hidden />
              </a>
            </div>
            <Button
              type="button"
              className="ghp-btn"
              disabled={busy || !!pinned}
              onClick={() => void bookmark()}
            >
              {pinned ? <BookMarked size={15} /> : <Bookmark size={15} />}{' '}
              {pinned ? 'Saved to projects' : 'Save revision'}
            </Button>
          </div>
          {files.truncated && (
            <p className="ghp-note">
              GitHub or Relay limited this list.{' '}
              {!html && !app && 'Use manual entry for a missing file.'}
            </p>
          )}
          {journey && (
            <div className="jCapabilities">
              <strong>
                {files.framework === 'static'
                  ? 'Static HTML'
                  : files.framework === 'node'
                    ? 'Node project'
                    : files.framework + ' configuration'}{' '}
                · {files.paths.length} HTML {files.paths.length === 1 ? 'page' : 'pages'}
              </strong>
              <p>
                {files.signals?.slice(0, 4).join(' · ') || 'No recognized build files'} ·{' '}
                {files.license_path ? files.license_path + ' found' : 'Root license missing'}
              </p>
              {files.reason ? (
                <p role="alert">
                  Read only · {files.reason}. Try a smaller repository with a root MIT license and a
                  plain HTML form.
                </p>
              ) : (
                <p>
                  Chrome can test a native field after import. Builds, scripts and server-side
                  checks are off. The license is verified when you import.
                </p>
              )}
            </div>
          )}
          {journey && files.reason ? null : !files.paths.length ? (
            <EmptyState
              compact
              title="You can save this revision for review."
              description={
                <>
                  This branch has no supported{' '}
                  {app ? 'reviewed entry points' : html ? 'HTML pages' : 'UI text files'} in the
                  returned tree.
                </>
              }
            />
          ) : (
            <>
              {files.paths.length > 10 && (
                <div className="ghp-row">
                  <label className="ghp-label" htmlFor={uid + '-filter'}>
                    Filter paths
                  </label>
                  <div className="ghp-inline">
                    <Search size={13} className="ghp-icon" aria-hidden="true" />
                    <Input
                      id={uid + '-filter'}
                      className="ghp-input"
                      type="search"
                      value={filter}
                      placeholder="Filter paths"
                      disabled={busy}
                      onKeyDown={noSubmit}
                      onChange={(e) => {
                        setFilter(e.target.value)
                        if (picked) {
                          setPicked('')
                          onPick(null)
                        }
                      }}
                    />
                  </div>
                </div>
              )}
              <label className="ghp-label" htmlFor={uid + '-file'}>
                GitHub file
              </label>
              <NativeSelect
                id={uid + '-file'}
                className="ghp-select"
                value={picked}
                disabled={busy || visiblePaths.length === 0}
                onChange={(e) => {
                  const v = e.target.value
                  setPicked(v)
                  if (files && v)
                    onPick({
                      repo: files.repo,
                      revision: files.revision,
                      path: v,
                      ...(html || app ? { branch: files.branch } : {}),
                    })
                  else onPick(null)
                }}
              >
                <NativeSelectOption value="">
                  {visiblePaths.length
                    ? 'Select a file (' + visiblePaths.length + ')'
                    : 'No matching paths'}
                </NativeSelectOption>
                {visiblePaths.map((p) => (
                  <NativeSelectOption key={p} value={p}>
                    {p}
                  </NativeSelectOption>
                ))}
              </NativeSelect>
              {picked && (
                <p className="ghp-note">
                  <a
                    className="ghp-link"
                    href={fileUrl}
                    target="_blank"
                    rel="noreferrer"
                    aria-label={'View ' + picked + ' on GitHub (opens in a new tab)'}
                  >
                    View chosen file on GitHub
                    <ExternalLink size={12} aria-hidden="true" />
                  </a>
                </p>
              )}
              <p className="ghp-note">
                {app
                  ? 'Verification reads the reviewed files at this commit and checks their hashes, including the lockfile and MIT license. Nothing runs yet.'
                  : 'Relay checks the file format and MIT notice when you confirm import.'}
              </p>
            </>
          )}
        </div>
      )}

      {error && (
        <p className="ghp-error" role="alert">
          {error}
        </p>
      )}
      {pending ? (
        <Loading rows={0}>{status}</Loading>
      ) : (
        <p className="ghp-status" role="status">{status}</p>
      )}
    </section>
  )
}

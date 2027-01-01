import { Trail } from './components/ui/breadcrumb'
import { Hint } from './components/ui/tooltip'
import { Input } from './components/ui/input'
import { Button } from './components/ui/button'
import { useEffect, useId, useRef, useState } from 'react'
import type { ReactNode } from 'react'
import { CheckTable, CheckMark, EmptyState, StatusTag } from './ui'
import { ViewTabs } from './ViewTabs'
import {
  Check,
  CheckCircle,
  ChevronDown,
  GitBranch,
  PlayCircle,
  Search,
  XCircle,
} from 'lucide-react'
import './reviewDesk.css'

type ReviewItem = {
  id: string
  href: string
  title: string
  subtitle: string
  done: boolean
}

type CheckResult = {
  group: string
  input: string
  expected: unknown
  after: unknown
  passed: boolean
}

type Attempt = {
  sha256: string
  diff: string
  passed: boolean
  checks: CheckResult[]
}

type Branch = {
  name: string
  attempts: Attempt[]
}

type Example = {
  input: string
  expected: number
}

type ReviewDeskProps = {
  items: ReviewItem[]
  current: string
  title: string
  repo: string
  file: string
  description: string
  mode: string
  version?: number
  taskPanels?: { id: string; label: string; content: ReactNode }[]
  workflow?: ReactNode
  progress?: ReactNode
  branches: Branch[]
  examples: Example[]
  selected?: string
  actions: ReactNode
  activity: ReactNode
  history: ReactNode
  notice?: ReactNode
  inboxFooter?: ReactNode
}

type FinalEntry = {
  branch: Branch
  attempt: Attempt | undefined
}

type CompareRow = {
  key: string
  input: string
  expected: unknown
  group?: string
}

type PatchLine = {
  kind: 'context' | 'addition' | 'deletion'
  text: string
  oldLine: number | null
  newLine: number | null
  hunk: number
}

const valuesEqual = Object.is

function formatValue(value: unknown): string {
  if (value === undefined || value === null) return 'No match'
  if (typeof value === 'string') return value
  if (typeof value === 'number' || typeof value === 'boolean' || typeof value === 'bigint') {
    return String(value)
  }
  try {
    return JSON.stringify(value) ?? String(value)
  } catch {
    return String(value)
  }
}

function shortBranchName(name: string): string {
  return name.trim().replace(/^branch\s+/i, '')
}

function branchLabel(name: string): string {
  const trimmed = name.trim()
  return /^branch\s+/i.test(trimmed) ? trimmed : `Branch ${trimmed}`
}

function findCheck(
  attempt: Attempt | undefined,
  input: string,
  expected: unknown,
  group: string = 'Requested',
): CheckResult | undefined {
  return attempt?.checks.find(
    (check) =>
      check.input === input &&
      valuesEqual(check.expected, expected) &&
      (group === undefined || check.group === group),
  )
}

function checkCount(attempt: Attempt | undefined): { passed: number; total: number } {
  const checks = attempt?.checks ?? []
  return {
    passed: checks.filter((check) => check.passed).length,
    total: checks.length,
  }
}

function parseUnifiedDiff(diff: string): PatchLine[] {
  const lines: PatchLine[] = []
  let oldLine: number | null = null
  let newLine: number | null = null
  let hunk = -1

  for (const line of diff.split(/\r?\n/)) {
    const hunkMatch = line.match(/^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@/)
    if (hunkMatch) {
      oldLine = Number(hunkMatch[1])
      newLine = Number(hunkMatch[2])
      hunk += 1
      continue
    }

    if (oldLine === null || newLine === null) continue

    if (line.startsWith('+')) {
      lines.push({ kind: 'addition', text: line.slice(1), oldLine: null, newLine, hunk })
      newLine += 1
    } else if (line.startsWith('-')) {
      lines.push({ kind: 'deletion', text: line.slice(1), oldLine, newLine: null, hunk })
      oldLine += 1
    } else if (line.startsWith(' ')) {
      lines.push({ kind: 'context', text: line.slice(1), oldLine, newLine, hunk })
      oldLine += 1
      newLine += 1
    }
  }

  return lines
}

function patchExcerpt(diff: string): PatchLine[] {
  const parsed = parseUnifiedDiff(diff)
  const source = parsed.length > 0 ? parsed : fallbackPatchLines(diff)
  const repair = source.findIndex(
    (line) => line.kind === 'addition' && line.text.includes("case 'ftn'"),
  )
  if (repair > 0 && source[repair - 1].hunk === source[repair].hunk)
    return source.slice(repair - 1, repair + 1)
  const additionIndex = source.findIndex(
    (line) => line.kind === 'addition' && line.text.trim().length > 0,
  )
  const selectedIndex =
    additionIndex >= 0 ? additionIndex : source.findIndex((line) => line.text.trim().length > 0)

  if (selectedIndex < 0) return []
  const selected = source[selectedIndex]
  let context: PatchLine | undefined

  for (let index = selectedIndex - 1; index >= 0; index -= 1) {
    const candidate = source[index]
    if (candidate.hunk !== selected.hunk) break
    if (candidate.kind === 'context') {
      context = candidate
      break
    }
  }

  return context ? [context, selected] : [selected]
}

function fallbackPatchLines(diff: string): PatchLine[] {
  const lines: PatchLine[] = []
  for (const line of diff.split(/\r?\n/)) {
    if (line.startsWith('+++') || line.startsWith('---') || line.startsWith('@@')) continue
    if (line.startsWith('+')) {
      lines.push({ kind: 'addition', text: line.slice(1), oldLine: null, newLine: null, hunk: 0 })
    } else if (line.startsWith('-')) {
      lines.push({ kind: 'deletion', text: line.slice(1), oldLine: null, newLine: null, hunk: 0 })
    } else if (line.startsWith(' ')) {
      lines.push({ kind: 'context', text: line.slice(1), oldLine: null, newLine: null, hunk: 0 })
    }
  }
  return lines
}

export function ReviewDesk({
  items,
  current,
  title,
  repo,
  file,
  description,
  mode,
  version,
  taskPanels,
  workflow,
  progress,
  branches,
  examples,
  selected,
  actions,
  activity,
  history,
  notice,
  inboxFooter,
}: ReviewDeskProps) {
  const [showAll, setShowAll] = useState(false)
  const [searchOpen, setSearchOpen] = useState(false)
  const [query, setQuery] = useState('')
  const [inboxOpen, setInboxOpen] = useState(false)
  const searchInputRef = useRef<HTMLInputElement>(null)
  const searchButtonRef = useRef<HTMLButtonElement>(null)

  const id = useId().replace(/:/g, '')
  const inboxContentId = `rd-inbox-${id}`
  const searchId = `rd-search-${id}`

  useEffect(() => {
    if (searchOpen) searchInputRef.current?.focus()
  }, [searchOpen])

  const normalizedQuery = query.trim().toLowerCase()
  const filteredItems = items.filter((item) =>
    `${item.title} ${item.subtitle} ${item.id}`.toLowerCase().includes(normalizedQuery),
  )
  const needsReview = filteredItems.filter((item) => !item.done)
  const completed = filteredItems.filter((item) => item.done)

  const finals: FinalEntry[] = branches.map((branch) => ({
    branch,
    attempt: branch.attempts.at(-1),
  }))
  const passing = finals.filter((entry) => entry.attempt?.passed === true)
  const selectedEntry = finals.find(
    ({ branch }) =>
      branch.name === selected ||
      shortBranchName(branch.name) === selected ||
      branchLabel(branch.name) === selected,
  )
  const selectedPassing = selectedEntry?.attempt?.passed ? selectedEntry : undefined
  const winner = selectedPassing ?? (passing.length === 1 ? passing[0] : undefined)
  const hasFinalAttempt = finals.some((entry) => entry.attempt !== undefined)

  let verdict = 'No verdict available'
  if (hasFinalAttempt && passing.length === 0) {
    verdict = finals.length === 2 ? 'Neither branch passed' : 'No branches passed'
  } else if (selectedPassing) {
    verdict = `${branchLabel(selectedPassing.branch.name)} selected`
  } else if (passing.length > 1) {
    verdict = 'Both branches passed'
  } else if (winner?.attempt) {
    const count = checkCount(winner.attempt)
    verdict =
      count.total > 0 && count.passed === count.total
        ? `${branchLabel(winner.branch.name)} passes all ${count.total} checks`
        : `${branchLabel(winner.branch.name)} passed`
  }

  let verdictSubline = 'No final attempts are available.'
  if (hasFinalAttempt && passing.length === 0) {
    verdictSubline = 'Review the final attempts and check actuals.'
    for (const entry of finals) {
      const missed = examples.find((example) => {
        const check = findCheck(entry.attempt, example.input, example.expected)
        return check !== undefined && !check.passed
      })
      if (missed) {
        verdictSubline = `${shortBranchName(entry.branch.name)} missed the ${missed.input} example.`
        break
      }
    }
  } else if (passing.length > 1 && !selectedPassing) {
    verdictSubline = 'All final attempts passed.'
  } else if (winner) {
    const other = finals.find((entry) => entry !== winner)
    if (!other?.attempt) {
      verdictSubline = other
        ? `${shortBranchName(other.branch.name)} has no final attempt.`
        : 'Only one final attempt is available.'
    } else if (other.attempt.passed) {
      verdictSubline = 'All final attempts passed.'
    } else {
      const missed = examples.find((example) => {
        const winnerCheck = findCheck(winner.attempt, example.input, example.expected)
        const otherCheck = findCheck(other.attempt, example.input, example.expected)
        return winnerCheck?.passed === true && otherCheck?.passed !== true
      })
      verdictSubline = missed
        ? `${shortBranchName(other.branch.name)} missed the ${missed.input} example.`
        : `${shortBranchName(other.branch.name)} did not pass its final attempt.`
    }
  }

  if (selectedPassing)
    verdictSubline =
      workflow ? 'Selecting a result or downloading a ZIP never authorizes a repository write.' :
      'Local ZIP with PR.md, patch, source, license and test evidence. Nothing is published.'
  const attempt = winner?.attempt
  const exampleRows: CompareRow[] = examples.map((example, index) => ({
    key: `example-${index}`,
    group: 'Requested',
    input: example.input,
    expected: example.expected,
  }))
  const unionRows: CompareRow[] = []
  finals.forEach(({ attempt }) => {
    attempt?.checks.forEach((check) => {
      const exists = unionRows.some(
        (row) =>
          row.group === check.group &&
          row.input === check.input &&
          valuesEqual(row.expected, check.expected),
      )
      if (!exists) {
        unionRows.push({
          key: `union-${unionRows.length}`,
          group: check.group,
          input: check.input,
          expected: check.expected,
        })
      }
    })
  })

  const allRows = unionRows
  const visibleRows = showAll ? allRows : exampleRows
  const viewAllCount = allRows.length
  const patchEntry =
    (winner?.attempt?.diff ? winner : undefined) ??
    finals.find(
      (entry) =>
        shortBranchName(entry.branch.name).toLowerCase() === 'b' && Boolean(entry.attempt?.diff),
    ) ??
    finals.find(
      (entry) =>
        shortBranchName(entry.branch.name).toLowerCase() === 'a' && Boolean(entry.attempt?.diff),
    ) ??
    finals.find((entry) => Boolean(entry.attempt?.diff))
  const excerpt = patchExcerpt(patchEntry?.attempt?.diff ?? '')

  const handleSearchToggle = () => {
    if (searchOpen) {
      setSearchOpen(false)
      setQuery('')
      setInboxOpen(false)
    } else {
      setSearchOpen(true)
      setInboxOpen(true)
    }
  }

  const renderGroup = (label: string, groupItems: ReviewItem[]) => {
    if (groupItems.length === 0) return null
    return (
      <section className="rdGroup" aria-label={label}>
        <h3>{label}</h3>
        <ul>
          {groupItems.map((item) => {
            const active = item.id === current
            return (
              <li key={item.id}>
                <a
                  className={active ? 'rdReviewLink rdActive' : 'rdReviewLink'}
                  href={item.href}
                  aria-current={active ? 'page' : undefined}
                >
                  <span className="rdReviewTitle">{item.title}</span>
                  <span className="rdReviewSubtitle">{item.subtitle}</span>
                </a>
              </li>
            )
          })}
        </ul>
      </section>
    )
  }

  return (
    <div className="rdWrapper">
      <aside className={inboxOpen ? 'rdInbox rdInboxOpen' : 'rdInbox'} aria-label="Reviews">
        <div className="rdInboxHeader">
          <h2>Reviews</h2>
          <div className="rdInboxTools">
            <Hint label={searchOpen ? 'Close review search' : 'Search reviews'}>
              <Button
                variant="ghost"
                size="icon-sm"
                ref={searchButtonRef}
                type="button"
                className={searchOpen ? 'rdIconButton rdSearchActive' : 'rdIconButton'}
                aria-label={searchOpen ? 'Close review search' : 'Search reviews'}
                aria-expanded={searchOpen}
                aria-controls={searchId}
                onClick={handleSearchToggle}
              >
                <Search size={20} aria-hidden="true" />
              </Button>
            </Hint>
            <Hint label={inboxOpen ? 'Collapse reviews' : 'Expand reviews'}>
              <Button
                variant="ghost"
                size="icon-sm"
                type="button"
                className="rdIconButton rdInboxToggle"
                aria-label={inboxOpen ? 'Collapse reviews' : 'Expand reviews'}
                aria-expanded={inboxOpen}
                aria-controls={inboxContentId}
                onClick={() => setInboxOpen((open) => !open)}
              >
                <ChevronDown size={20} aria-hidden="true" />
              </Button>
            </Hint>
          </div>
        </div>

        {searchOpen && (
          <div className="rdSearch" id={searchId}>
            <label className="rdSrOnly" htmlFor={`${searchId}-input`}>
              Search reviews
            </label>
            <Input
              ref={searchInputRef}
              id={`${searchId}-input`}
              type="search"
              value={query}
              placeholder="Search reviews"
              autoComplete="off"
              onChange={(event) => setQuery(event.target.value)}
              onKeyDown={(event) => {
                if (event.key === 'Escape') {
                  setSearchOpen(false)
                  setQuery('')
                  setInboxOpen(false)
                  searchButtonRef.current?.focus()
                }
              }}
            />
          </div>
        )}

        <div className="rdInboxContent" id={inboxContentId}>
          {renderGroup('Needs review', needsReview)}
          {renderGroup('Completed', completed)}
          {filteredItems.length === 0 && normalizedQuery && (
            <EmptyState compact className="rdEmpty" icon={<Search />} title="No matching reviews." />
          )}
          {inboxFooter}
        </div>
      </aside>

      <section className="rdDetail" aria-label={title}>
        <div className="rdBreadcrumbRow">
          <Trail
            className="rdBreadcrumb"
            items={[
              {
                label: (
                  <>
                    <GitBranch size={18} aria-hidden="true" />
                    {repo}
                  </>
                ),
                href: '#/projects',
                ariaLabel: 'Project ' + repo,
              },
              { label: <span className="rdFileName">{file}</span> },
              ...(taskPanels ? [{ label: 'Task ' + current.slice(3, 11) }] : []),
            ]}
          />
          <StatusTag className="rdModeBadge" icon={<PlayCircle size={18} aria-hidden />}>
            {mode}
          </StatusTag>
        </div>

        <h1>{title}</h1>
        <p className="rdDescription">{description}</p>
        {notice !== undefined && notice !== null && <div className="rdNotice">{notice}</div>}

        {workflow}
        <ViewTabs
          label="Review views"
          listClass="rdTabs"
          tabClass="rdTab"
          activeClass="rdTabActive"
          common={
            <section className="rdVerdict" aria-label="Verdict summary">
              <span
                className={passing.length > 0 ? 'rdVerdictIcon' : 'rdVerdictIcon rdVerdictNegative'}
              >
                {passing.length > 0 ? (
                  <Check size={23} strokeWidth={2.5} aria-hidden="true" />
                ) : (
                  <XCircle size={23} aria-hidden="true" />
                )}
              </span>
              <div className="rdVerdictCopy">
                <h2>{verdict}</h2>
                <p>
                  {verdictSubline}
                  {taskPanels &&
                    winner &&
                    !selectedPassing &&
                    ' Selection approves this exact file for local export only.'}
                </p>
                <div className="rdDigest">
                  {progress}
                  {version && <span>Spec v{version}</span>}
                  {attempt && winner && (
                    <>
                      <span>
                        {shortBranchName(winner.branch.name)}
                        {winner.branch.attempts.length}
                      </span>
                      <Hint label={attempt.sha256}>
                        <code tabIndex={0}>SHA-256 {attempt.sha256.slice(0, 12)}</code>
                      </Hint>
                    </>
                  )}
                </div>
              </div>
              <div className="rdActions">{actions}</div>
            </section>
          }
          tabs={[
            {
              id: 'review',
              label: 'Review',
              content: (
                <>
                  <section className="rdAcceptance" aria-labelledby={`rd-checks-${id}`}>
                    <div className="rdChecksHead">
                      <h2 className="rdSectionHeading" id={`rd-checks-${id}`}>
                        Acceptance checks
                      </h2>
                      {(showAll ||
                        allRows.length > exampleRows.length ||
                        viewAllCount > exampleRows.length) && (
                        <Button
                          variant="link"
                          type="button"
                          className="rdViewAll"
                          aria-expanded={showAll}
                          aria-controls={`rd-checks-${id}`}
                          onClick={() => setShowAll((visible) => !visible)}
                        >
                          {showAll ? 'Show examples only' : `View all ${viewAllCount}`}
                        </Button>
                      )}
                    </div>
                    <CheckTable
                      label="Acceptance checks table"
                      className="rdTableScroll"
                      headers={[
                        'Input',
                        'Expected',
                        ...finals.map(({ branch, attempt }) => {
                          const count = checkCount(attempt)
                          return `${branch.name} · ${count.passed}/${count.total}`
                        }),
                      ]}
                      highlight={finals.flatMap(({ attempt }, n) =>
                        attempt?.passed ? [n + 2] : [],
                      )}
                      rows={visibleRows.map((row) => ({
                        key: row.key,
                        cells: [
                          <Hint label={row.group ?? 'Requested'}>
                            <span aria-label={(row.group ?? 'Requested') + ' · ' + row.input}>
                              {row.input}
                            </span>
                          </Hint>,
                          formatValue(row.expected),
                          ...finals.map(({ attempt }) => {
                            const check = findCheck(attempt, row.input, row.expected, row.group)
                            return check ? (
                              <CheckMark passed={check.passed} failure={formatValue(check.after)} />
                            ) : (
                              'Not tested'
                            )
                          }),
                        ],
                      }))}
                    />
                  </section>

                  <section className="rdPatchSection" aria-label="Patch excerpt">
                    <div className="rdPatch">
                      <div className="rdCodeHeader">
                        {file}
                        {patchEntry?.attempt && (
                          <span>
                            {branchLabel(patchEntry.branch.name)} · Attempt{' '}
                            {patchEntry.branch.attempts.length} ·{' '}
                            {patchEntry.attempt.passed ? 'Passed' : 'Failed'}
                          </span>
                        )}
                      </div>
                      {excerpt.length > 0 ? (
                        <div
                          className="rdPatchScroll"
                          tabIndex={0}
                          role="region"
                          aria-label="Patch excerpt code"
                        >
                          <code className="rdPatchCode">
                            {excerpt.map((line, index) => (
                              <span
                                className={
                                  line.kind === 'addition'
                                    ? 'rdPatchLine rdPatchAddition'
                                    : line.kind === 'deletion'
                                      ? 'rdPatchLine rdPatchDeletion'
                                      : 'rdPatchLine'
                                }
                                key={`${line.hunk}-${line.oldLine}-${line.newLine}-${index}`}
                              >
                                <span className="rdLineNumber">{line.newLine ?? line.oldLine}</span>
                                <span className="rdPatchText">
                                  {line.kind === 'addition'
                                    ? '+'
                                    : line.kind === 'deletion'
                                      ? '-'
                                      : ' '}
                                  {line.text}
                                </span>
                              </span>
                            ))}
                          </code>
                        </div>
                      ) : (
                        <EmptyState compact className="rdCodeEmpty" title="No patch excerpt available." />
                      )}
                    </div>
                  </section>

                  <details className="rdHistory">
                    <summary>
                      <span>Run history</span>
                      <ChevronDown size={18} aria-hidden="true" />
                    </summary>
                    {history}
                  </details>
                </>
              ),
            },
            {
              id: 'changes',
              label: 'Changes',
              content: (
                <div className="rdTabPanel">
                  {branches.map((branch) => (
                    <section
                      className="rdBranchChanges"
                      key={branch.name}
                      aria-label={branchLabel(branch.name)}
                    >
                      <h2 className="rdSectionHeading">{branchLabel(branch.name)}</h2>
                      {branch.attempts.map((attempt, attemptIndex) => (
                        <article className="rdAttempt" key={`${attempt.sha256}-${attemptIndex}`}>
                          <div className="rdAttemptHeader">
                            <h3>
                              Attempt {attemptIndex + 1} · {checkCount(attempt).passed}/
                              {checkCount(attempt).total} checks
                            </h3>
                            <span
                              className={attempt.passed ? 'rdAttemptPassed' : 'rdAttemptFailed'}
                            >
                              {attempt.passed ? (
                                <CheckCircle size={16} aria-hidden="true" />
                              ) : (
                                <XCircle size={16} aria-hidden="true" />
                              )}
                              {attempt.passed ? 'Passed' : 'Failed'}
                            </span>
                          </div>
                          <code className="rdHash">{attempt.sha256 || 'No hash supplied'}</code>
                          {attempt.diff ? (
                            <pre
                              className="rdChangeDiff"
                              tabIndex={0}
                              aria-label={`Attempt ${attemptIndex + 1} diff`}
                            >
                              <code>
                                {attempt.diff.split(/\r?\n/).map((line, lineIndex) => {
                                  const kind = line.startsWith('+')
                                    ? 'rdDiffAddition'
                                    : line.startsWith('-')
                                      ? 'rdDiffDeletion'
                                      : line.startsWith('@@')
                                        ? 'rdDiffHunk'
                                        : ''
                                  return (
                                    <span className={kind} key={`${lineIndex}-${line}`}>
                                      {line}
                                      {'\n'}
                                    </span>
                                  )
                                })}
                              </code>
                            </pre>
                          ) : (
                            <EmptyState compact title="No diff supplied." />
                          )}
                        </article>
                      ))}
                      {branch.attempts.length === 0 && (
                        <EmptyState compact title="No attempts supplied." />
                      )}
                    </section>
                  ))}
                  {branches.length === 0 && <EmptyState compact title="No attempts supplied." />}
                </div>
              ),
            },
            ...(taskPanels ?? []),
            {
              id: 'activity',
              label: 'Activity',
              content: <div className="rdTabPanel">{activity}</div>,
            },
          ]}
        />
      </section>
    </div>
  )
}

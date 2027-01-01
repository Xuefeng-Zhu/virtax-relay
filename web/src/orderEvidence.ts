import type { Version } from './Workstream'

type Attempt = NonNullable<Version['report']>['branches'][number]['attempts'][number]
export type State = 'Passed' | 'Failed' | 'Not run' | 'Unreadable'
export const sampleKey: Record<string, string> = {
  filter: 'shipped',
  pagination: 'second',
  format: 'pending',
  empty: 'empty',
  challenge: 'challenge',
  columns: 'shipped',
  consistency: 'second',
}
const columns: Record<string, string> = {
  id: 'Order ID',
  customer: 'Customer',
  city: 'City',
  status: 'Status',
  total: 'Total',
  items: 'Items',
}
export const money = (cents: number) => '$' + (cents / 100).toFixed(2)

// Decode the browser download. Keep the original string for byte comparison and saving.
export function readCSV(text?: string) {
  if (
    typeof text !== 'string' ||
    !text ||
    text.length > 128_000 ||
    text.includes('\0') ||
    /[\uD800-\uDFFF]/u.test(text)
  )
    return
  const records: string[][] = []
  let row: string[] = [],
    cell = '',
    quoted = false,
    closed = false
  for (let i = 0; i < text.length; i++) {
    const ch = text[i]
    if (quoted) {
      if (ch !== '"') cell += ch
      else if (text[i + 1] === '"') {
        cell += '"'
        i++
      } else {
        quoted = false
        closed = true
      }
    } else if (ch === ',' || ch === '\n' || ch === '\r') {
      row.push(cell)
      cell = ''
      closed = false
      if (ch !== ',') {
        if (ch === '\r' && text[++i] !== '\n') return
        records.push(row)
        row = []
      }
    } else if (closed) return
    else if (ch === '"') {
      if (cell) return
      quoted = true
    } else cell += ch
  }
  if (quoted) return
  if (row.length || cell || closed) records.push([...row, cell])
  const header = records.shift()
  if (
    !header ||
    header[0] !== 'Order ID' ||
    new Set(header).size !== header.length ||
    !header.includes('Total') ||
    header.some((x) => !Object.values(columns).includes(x))
  )
    return
  const seen = new Set<string>()
  let cents = 0
  const rows = []
  for (const fields of records) {
    const id = fields[0],
      amount = fields[header.indexOf('Total')]
    if (
      fields.length !== header.length ||
      !/^\d+$/.test(id) ||
      seen.has(id) ||
      !/^\d+\.\d{2}$/.test(amount)
    )
      return
    const value = Number(amount.replace('.', ''))
    cents += value
    if (!Number.isSafeInteger(cents)) return
    seen.add(id)
    rows.push({ id, value, fields })
  }
  return { header, rows, cents, ids: [...seen], n: rows.length, total: money(cents) }
}

export function orderChecks(v: Version) {
  return [
    'filter',
    'pagination',
    ...(v.guidance?.consistent ? ['consistency'] : []),
    'format',
    'empty',
    ...(v.blueprint === 'orders_live' ? ['challenge', 'columns'] : []),
    'access',
    'list',
  ]
}
export function ids(value: unknown) {
  return typeof value === 'string' && /^\d+(, \d+)*$/.test(value) ? value.split(', ') : []
}

export function inspectCheck(key: string, a: Attempt | undefined, live: boolean) {
  const file = sampleKey[key]
  const parsed = file ? readCSV(a?.samples?.[file]) : undefined
  const rows = Array.isArray(a?.checks) ? a.checks.filter((c) => c?.input === key) : []
  const check = rows[0]
  function result(state: State, expected?: string, actual?: string) {
    return { key, state, expected, actual, parsed, file }
  }
  if (key === 'consistency') {
    if (!a) return result('Not run')
    if (!parsed || !readCSV(a.samples?.shipped)) return result('Unreadable')
    const same = a.samples?.shipped === a.samples?.second
    return result(
      same ? 'Passed' : 'Failed',
      'Identical bytes',
      same ? 'Identical bytes' : 'Different bytes',
    )
  }
  if (!rows.length) return result('Not run')
  if (
    rows.length !== 1 ||
    typeof check.expected !== 'string' ||
    !check.expected ||
    typeof check.after !== 'string' ||
    typeof check.passed !== 'boolean'
  )
    return result('Unreadable')
  const { expected, after } = check
  if (file) {
    const layout = live
      ? Array.isArray(a?.columns)
        ? a.columns.map((k) => columns[k])
        : undefined
      : Object.values(columns)
    if (!parsed || !layout || layout.join(', ') !== parsed.header.join(', '))
      return result('Unreadable', expected)
    if (key === 'columns' && parsed.header.join(', ') !== after)
      return result('Unreadable', expected)
    if (key === 'empty' && check.passed && parsed.rows.length) return result('Unreadable', expected)
    if (key !== 'columns' && key !== 'empty' && parsed.ids.join(', ') !== after)
      return result('Unreadable', expected)
  }
  if (check.passed && expected !== after) return result('Unreadable', expected, after)
  return result(check.passed ? 'Passed' : 'Failed', expected, after)
}

export function reviewBranch(v: Version, name: string) {
  const records = v.report?.branches?.filter((b) => b.name === name) ?? []
  const result = records.length === 1 ? records[0].attempts?.at(-1) : undefined
  const live = v.blueprint === 'orders_live'
  const keys = orderChecks(v)
  const checks = keys.map((k) => inspectCheck(k, result, live))
  const complete =
    !!result &&
    !!v.approved_by &&
    !!v.run_id &&
    v.report?.mode === 'local-fork' &&
    v.report.proof?.isolated === true &&
    !!result.sha256 &&
    /^[a-f0-9]{64}$/.test(result.sha256) &&
    v.guidance?.answer !== null &&
    (!v.guidance || v.guidance.answer === v.scope) &&
    (!live || !!v.report.probe) &&
    checks.every((c) => c.state === 'Passed' || c.state === 'Failed')
  const passed =
    complete &&
    result?.passed === true &&
    checks.every((c) => c.state === 'Passed') &&
    result.checks.every((c) => c?.passed === true && keys.includes(c.input))
  return { name, result, checks, complete, passed }
}

export function reviewEvidence(v: Version) {
  const branches = ['A', 'B'].map((name) => reviewBranch(v, name))
  const attempts =
    v.report?.branches?.flatMap((b) =>
      (b.attempts ?? []).map((result, index) => ({ result, step: b.name + (index + 1) })),
    ) ?? []
  const reviews = v.report?.reviews
  const complete =
    v.report?.branches?.length === 2 &&
    branches.every((b) => b.complete) &&
    (v.blueprint !== 'orders_live' ||
      (Array.isArray(reviews) &&
        reviews.length === attempts.length &&
        attempts.every(({ step, result }, i) => {
          const record = reviews[i],
            verdict = record?.verdict
          return (
            record?.step === step &&
            verdict?.decision === (result.passed ? 'pass' : 'repair') &&
            Array.isArray(verdict.missing_ids) &&
            Number.isSafeInteger(verdict.shortfall_cents)
          )
        })))
  const winners = complete
    ? branches.filter((b) => b.passed && (v.blueprint !== 'orders_live' || b.name === 'B'))
    : []
  const chosen = v.selection
    ? winners.find(
        (b) => b.name === v.selection!.branch && b.result?.sha256 === v.selection!.sha256,
      )
    : v.stage === 'selected'
      ? undefined
      : winners[0]
  return { branches, complete, winners, chosen }
}
export type ReviewBranch = ReturnType<typeof reviewBranch>

// Describe one download. Pagination views overlap and must never be summed.
export function orderImpact(v: Version) {
  const { chosen, complete, branches } = reviewEvidence(v)
  if (!complete) return 'Review the missing or unreadable evidence before deciding.'
  if (!chosen) return 'Neither branch satisfies this plan. Inspect the failed checks.'
  const other = branches.find((b) => b.name !== chosen.name)!
  const pages = chosen.checks.filter((c) => c.key === 'filter' || c.key === 'pagination')
  const same =
    v.scope === 'matching' &&
    pages[0].parsed?.ids.join() === pages[1].parsed?.ids.join() &&
    pages[0].parsed?.cents === pages[1].parsed?.cents
  for (const [i, { key, parsed: winner }] of pages.entries()) {
    const failed = other.checks.find((c) => c.key === key)
    if (!winner || failed?.state !== 'Failed' || !failed.parsed) continue
    const loser = failed.parsed
    const missing = winner.ids.filter((id) => !loser.ids.includes(id))
    const extra = loser.ids.filter((id) => !winner.ids.includes(id))
    const delta = winner.cents - loser.cents
    const rows = [
      missing.length && 'missing #' + missing.join(', #'),
      extra.length && 'extra #' + extra.join(', #'),
    ]
      .filter(Boolean)
      .join(' and ')
    const value = delta ? ' · ' + money(Math.abs(delta)) + (delta > 0 ? ' short' : ' over') : ''
    const scope = same ? 'either page' : 'page ' + (i + 1)
    return (
      chosen.name +
      ' · ' +
      winner.n +
      (winner.n === 1 ? ' order' : ' orders') +
      ', ' +
      winner.total +
      ' on ' +
      scope +
      '. ' +
      other.name +
      ' · page ' +
      (i + 1) +
      ' ' +
      (rows || 'differs') +
      value +
      '.'
    )
  }
  return 'Review the verified downloads for branch ' + chosen.name + '.'
}

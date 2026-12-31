import { useEffect, useRef, useState } from 'react'
import { Download, ArrowUpRight } from 'lucide-react'
import { Button } from './components/ui/button'
import { money, ids, readCSV, type ReviewBranch } from './orderEvidence'

export type Drill = { branch: string; key: string }
type Props = { branches: ReviewBranch[]; inspect: (branch: string, key: string) => void }

function difference(check: ReviewBranch['checks'][number], peer: ReviewBranch['checks'][number]) {
  if (
    check.state !== 'Failed' ||
    peer.state !== 'Passed' ||
    peer.expected !== check.expected ||
    !peer.parsed ||
    !check.parsed
  )
    return
  const delta = peer.parsed.cents - check.parsed.cents
  const count = peer.parsed.n - check.parsed.n
  if (!delta && !count) return 'Check file contents'
  return [
    count === 0
      ? ''
      : Math.abs(count) +
        (Math.abs(count) === 1 ? ' order' : ' orders') +
        (count > 0 ? ' missing' : ' extra'),
    delta === 0 ? '' : money(Math.abs(delta)) + (delta > 0 ? ' short' : ' over'),
  ]
    .filter(Boolean)
    .join(' · ')
}

export function ShipmentSummary({ branches, inspect }: Props) {
  return (
    <section className="shipReport" aria-label="Shipment totals">
      {['filter', 'pagination'].map((key, page) => {
        const [a, b] = branches.map((branch) => branch.checks.find((c) => c.key === key)!)
        const delta = difference(a, b) ?? difference(b, a)
        return (
          <div className="shipPage" key={key}>
            <div>
              <b>Page {page + 1}</b>
              <small>
                {delta ??
                  ([a, b].every((c) => c.state === 'Passed') ? 'Both match' : 'See checks below')}
              </small>
            </div>
            {branches.map((branch, i) => {
              const c = [a, b][i]
              return (
                <button
                  key={branch.name}
                  type="button"
                  data-state={c.state}
                  aria-label={'Inspect ' + branch.name + ' page ' + (page + 1) + ' CSV'}
                  onClick={() => inspect(branch.name, key)}
                >
                  <span>{branch.name}</span>
                  {c.parsed && c.state !== 'Unreadable' ? (
                    <>
                      <b>{c.parsed.total}</b>
                      <small>
                        {c.parsed.n} {c.parsed.n === 1 ? 'order' : 'orders'}
                      </small>
                    </>
                  ) : (
                    <strong>{c.state}</strong>
                  )}
                  <ArrowUpRight size={14} />
                </button>
              )
            })}
          </div>
        )
      })}
    </section>
  )
}

function FileBytes({ csv, page, name }: { csv?: string; page: number; name: string }) {
  const [digest, setDigest] = useState('')
  const readable = !!readCSV(csv)
  useEffect(() => {
    if (!readable || !csv) return
    let active = true
    const hash = async () => {
      try {
        const bytes = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(csv))
        if (active)
          setDigest(
            Array.from(new Uint8Array(bytes), (n) => n.toString(16).padStart(2, '0')).join(''),
          )
      } catch {
        if (active) setDigest('Unavailable')
      }
    }
    void hash()
    return () => {
      active = false
    }
  }, [csv, readable])
  return (
    <div className="ordSample">
      <div className="ordTop">
        <b>Page {page}</b>
        {readable && csv && (
          <Button asChild variant="outline" size="sm">
            <a
              download={'branch-' + name + '-' + (page === 1 ? 'shipped' : 'second') + '.csv'}
              href={'data:text/csv;charset=utf-8,' + encodeURIComponent(csv)}
            >
              <Download /> Save CSV
            </a>
          </Button>
        )}
      </div>
      {readable && csv ? (
        <>
          <p className="fileHash">
            {new TextEncoder().encode(csv).byteLength} bytes · SHA-256
            <code>{digest || 'Computing…'}</code>
          </p>
          <pre tabIndex={0} aria-label={'Page ' + page + ' raw CSV'}>
            {csv}
          </pre>
        </>
      ) : (
        <p className="ordBad">{csv == null ? 'No file recorded.' : 'Unreadable CSV.'}</p>
      )}
    </div>
  )
}

export function FileProof({
  branches,
  sample,
  drill,
}: {
  branches: ReviewBranch[]
  sample: string
  drill?: Drill
}) {
  const ref = useRef<HTMLDivElement>(null)
  useEffect(() => {
    if (!drill || !ref.current) return
    const target = ref.current.querySelector<HTMLElement>('[data-relevant=true]') ?? ref.current
    target.focus({ preventScroll: true })
    target.scrollIntoView({ block: 'center', inline: 'nearest' })
  }, [drill, sample])
  const selected = branches.find((b) => b.name === drill?.branch)
  const check = selected?.checks.find((c) => c.key === drill?.key)
  if (selected && check?.key === 'consistency') {
    const samples = selected.result?.samples
    return (
      <div tabIndex={-1} ref={ref}>
        <p className="proofNotice" data-state={check.state}>
          <strong>
            Branch {selected.name} · {check.state}
          </strong>
          {check.actual ??
            (check.state === 'Not run'
              ? 'No attempt recorded'
              : 'Both files must be readable')}{' '}
          · Shipped, page 1 vs page 2
        </p>
        <div className="proofGrid">
          <FileBytes
            key={selected.name + '1'}
            name={selected.name}
            csv={samples?.shipped}
            page={1}
          />
          <FileBytes
            key={selected.name + '2'}
            name={selected.name}
            csv={samples?.second}
            page={2}
          />
        </div>
      </div>
    )
  }
  const wanted =
    check?.state === 'Failed' && ['filter', 'pagination', 'format', 'challenge'].includes(check.key)
      ? ids(check.expected)
      : []
  const actual = check?.parsed?.ids ?? []
  const missing = wanted.filter((id) => !actual.includes(id))
  const extra = wanted.length ? actual.filter((id) => !wanted.includes(id)) : []
  return (
    <>
      {selected && check && (
        <p className="proofNotice">
          <strong>
            Branch {selected.name} · {check.state}
          </strong>{' '}
          {check.state === 'Unreadable'
            ? 'The file could not be verified.'
            : check.state === 'Not run'
              ? 'This check has no recorded observation.'
              : missing.length
                ? 'Missing ' +
                  missing.map((id) => '#' + id).join(', ') +
                  '. Compare the highlighted rows.'
                : extra.length
                  ? 'Unexpected ' +
                    extra.map((id) => '#' + id).join(', ') +
                    '. See the highlighted rows.'
                  : 'Expected ' + check.expected + ' · Observed ' + check.actual}
        </p>
      )}
      <div className="proofGrid">
        {branches.map(({ name, result }) => {
          const csv = result?.samples?.[sample],
            parsed = readCSV(csv)
          const active = drill?.branch === name
          return (
            <div
              className="ordSample"
              key={name}
              ref={active ? ref : undefined}
              data-focus={active}
              tabIndex={-1}
            >
              <div className="ordTop">
                <b>
                  Branch {name} {parsed && '· ' + parsed.total}
                </b>
                {parsed && csv && (
                  <Button asChild variant="outline" size="sm">
                    <a
                      download={'branch-' + name + '-' + sample + '.csv'}
                      href={'data:text/csv;charset=utf-8,' + encodeURIComponent(csv)}
                    >
                      <Download />
                      Save CSV
                    </a>
                  </Button>
                )}
              </div>
              {parsed ? (
                <>
                  <div className="proofRows">
                    {parsed.rows.map((row, i) => (
                      <div
                        key={row.id}
                        tabIndex={-1}
                        data-relevant={(active ? extra : missing).includes(row.id)}
                      >
                        <small>Row {i + 2}</small>
                        <code>#{row.id}</code>
                        <strong>{money(row.value)}</strong>
                      </div>
                    ))}
                    {!parsed.n && <p>Header only</p>}
                    {active &&
                      missing.map((id) => (
                        <div data-relevant="true" key={id} tabIndex={-1}>
                          <small>Absent</small>
                          <code>#{id}</code>
                          <strong>Missing</strong>
                        </div>
                      ))}
                  </div>
                  <pre aria-label={'Branch ' + name + ' raw CSV'} tabIndex={0}>
                    {csv}
                  </pre>
                </>
              ) : (
                <p className="ordBad">{csv == null ? 'No file recorded.' : 'Unreadable CSV.'}</p>
              )}
            </div>
          )
        })}
      </div>
    </>
  )
}

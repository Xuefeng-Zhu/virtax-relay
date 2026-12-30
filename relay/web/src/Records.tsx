import { Button } from './components/ui/button'
import { useState, type ReactNode } from 'react'
import { Check, ChevronDown, CodeXml, Download, FileText, GitFork, Minus } from 'lucide-react'
import './records.css'

declare const __RELAY_RECORDS__: Record<string, string[]>

type Trial = {
  id: string
  origin: 'Native' | 'Local'
  title: string
  outcome: string
  context: ReactNode
}

const trials: Trial[] = [
  {
    id: 'agent_point',
    origin: 'Native',
    title: 'Agent continuation',
    outcome: 'A fresh VM restored the original pipe bytes and finished the fee calculation.',
    context: (
      <>
        The host reported the Point ready in 417.310 ms on local storage. The full run took 146.835
        s, including two DeepSeek calls brokered outside the VM. No model request was in flight at
        capture.
      </>
    ),
  },
  {
    id: 'native',
    origin: 'Native',
    title: 'Branch isolation',
    outcome:
      '30 checks across 40 operations. Revoked reporting stayed blocked after wake and restore.',
    context:
      'Three branches passed four isolation checks. The selected parser passed 8/8 tests. Two Points and five machines were released. The mock reporting service had no external account.',
  },
  {
    id: 'egress',
    origin: 'Native',
    title: 'Outbound TCP',
    outcome:
      'After the move, the guest confirmed 295 more replies on the same socket to a third host.',
    context: (
      <>
        ACKs 1–390 were consecutive. New connections changed origin. The old socket kept the source
        address, and a separate socket to the destination worker timed out. Placement took 310.909
        ms including polling. Downtime was unmeasured. Keep the source available (
        <code>safe_to_drain=false</code>).
      </>
    ),
  },
  {
    id: 'pair',
    origin: 'Native',
    title: 'Worker loss',
    outcome: 'A replacement recovered the shared Point. One edit had to be redone.',
    context:
      'In the abrupt stop trial, detection took about 24.20 s. A supervisor verified the restored guest 643.55 ms after detection. Control and storage stayed online. A later two-worker trial automated recovery for one fixed task.',
  },
  {
    id: 'invoice',
    origin: 'Local',
    title: 'Purchase order',
    outcome: 'A $25 quantity difference became a $6 price difference. The old approval was denied.',
    context:
      'The same Python process advanced through steps 1–3. Each synthetic receiver stored one revised exception. One run recovered its receipt. The other held one unit after two failed lookups and cancellation. No payments were made.',
  },
  {
    id: 'ci',
    origin: 'Local',
    title: 'Controller crash',
    outcome:
      'A synthetic CI publish survived a lost reply and restart with one receipt and one charge.',
    context:
      'The receiver committed to SQLite before the controller was killed. PostgreSQL retained the operation. After both processes restarted, a lookup recovered the receipt. The later VM rewind was simulated.',
  },
  {
    id: 'races',
    origin: 'Local',
    title: 'Delayed delivery',
    outcome:
      'A delayed request committed after an empty lookup. Relay held the unit until confirmation.',
    context:
      'Four races used a private gateway and a cooperative receiver. An empty read could not rule out an in-flight request. Two ambiguous refusals stayed held for review.',
  },
  {
    id: 'fleet',
    origin: 'Local',
    title: 'Fleet scheduling',
    outcome: 'Four jobs reached review in 397.564 ms with one slot and 242.384 ms with two.',
    context:
      'Each batch passed 34/34 fixture checks. Times include submission and polling. One sample per setting, in fixed order, measures the emulator only.',
  },
]

const paths = [
  ['Wake', 'fcfacb46', '541.926'],
  ['Point restore', 'fcfacb46', '530.778'],
  ['Cold disk boot', '90820b3e', '1,808.882'],
]

function PipeComparison() {
  return (
    <section className="recFeature" aria-labelledby="recProof">
      <div className="recStory">
        <p className="recOrigin">
          <GitFork aria-hidden /> Native Virtax · AWS · One worker
        </p>
        <h2 id="recProof">A new VM resumed the Python agent</h2>
        <p>
          The agent paused at step 3. The restored agent added a daily fee cap. At step 7 it passed{' '}
          <strong>9/9 checks</strong> across 1,441 inputs.
        </p>
      </div>
      <figure>
        <figcaption>
          All three paths kept the same file, session and PID. Only wake and Point restore returned
          the original pipe bytes.
        </figcaption>
        <div className="recAxis">
          <span>Original pipe</span>
          <code>fcfacb46</code>
          <span>Proof (ms)</span>
        </div>
        <ul>
          {paths.map(([name, hash, time]) => {
            const matched = hash === 'fcfacb46'
            const Icon = matched ? Check : Minus
            return (
              <li key={name} data-match={matched}>
                <span>{name}</span>
                <code>
                  <Icon aria-label={matched ? 'Matched' : 'Changed'} role="img" />
                  {hash}
                </code>
                <span>{time}</span>
              </li>
            )
          })}
        </ul>
        <p>SHA-256 prefixes · Timed from wake intent or disk copy intent to a fresh response.</p>
      </figure>
    </section>
  )
}

function TrialRow({ trial }: { trial: Trial }) {
  const [open, setOpen] = useState(false)
  const [raw, ...support] = __RELAY_RECORDS__[trial.id]
  const verifier = `scripts/verify_${trial.id}.py`
  const panel = 'rec-' + trial.id
  return (
    <article className="recTrial" aria-label={trial.title}>
      <div className="recRow">
        <Button
          variant="plain"
          className="recToggle"
          type="button"
          onClick={() => setOpen(!open)}
          aria-expanded={open}
          aria-controls={panel}
          aria-label={trial.title + ' details'}
          aria-describedby={panel + '-claim'}
        >
          <ChevronDown aria-hidden />
          <span className="recSource" data-origin={trial.origin}>
            {trial.origin}
          </span>
          <span className="recClaim">
            <strong>{trial.title}</strong>
            <span id={panel + '-claim'}>{trial.outcome}</span>
          </span>
        </Button>
        <div className="recLinks">
          <a
            href={'/archive/' + raw}
            download={raw.split('/').slice(-2).join('-')}
            aria-label={'Download raw log for ' + trial.title}
          >
            <Download aria-hidden /> Raw log
          </a>
          <a
            href={'/archive/' + verifier}
            download
            aria-label={'Download verifier for ' + trial.title}
          >
            <CodeXml aria-hidden /> Verifier
          </a>
        </div>
      </div>
      <div hidden={!open} id={panel} className="recPanel">
        <p>{trial.context}</p>
        <div className="recCommand">
          <span>From the Relay checkout</span>
          <code>python3 -I -S {verifier}</code>
        </div>
        {support.length > 0 && (
          <div className="recFiles">
            {support.map((path) => (
              <a key={path} href={'/archive/' + path} download aria-label={'Download ' + path}>
                <FileText aria-hidden />
                {path.split('/').at(-1)}
              </a>
            ))}
          </div>
        )}
      </div>
    </article>
  )
}

export default function Records({ highlights }: { highlights?: ReactNode } = {}) {
  const [filter, setFilter] = useState<'All' | Trial['origin']>('All')
  const visible = trials.filter((trial) => filter === 'All' || trial.origin === filter)
  return (
    <div className="records">
      <h1>Evidence</h1>
      <p className="recIntro">Archived trials, raw logs and offline checks.</p>
      {highlights}
      <PipeComparison />
      <section aria-labelledby="recTitle">
        <div className="recToolbar">
          <h2 id="recTitle">
            Trial archive <span aria-live="polite">{visible.length}</span>
          </h2>
          <div role="group" aria-label="Filter records">
            {(['All', 'Native', 'Local'] as const).map((name) => (
              <Button
                variant="plain"
                key={name}
                type="button"
                aria-pressed={filter === name}
                onClick={() => setFilter(name)}
              >
                {name}
              </Button>
            ))}
          </div>
        </div>
        <div className="recList">
          {visible.map((trial) => (
            <TrialRow key={trial.id} trial={trial} />
          ))}
        </div>
        <p className="recFoot">
          Native trials used Virtax 0.1.25 on AWS. Local trials used synthetic fixtures. Expand a
          record for limits and its verification command. The scripts check consistency of unsigned
          logs and cannot attest to their origin.
        </p>
      </section>
    </div>
  )
}

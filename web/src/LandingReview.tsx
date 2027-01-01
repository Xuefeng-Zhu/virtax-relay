import { useId } from 'react'
import { Badge } from './components/ui/badge'
import { ViewTabs } from './ViewTabs'
import { CheckTable, CheckMark, StatusTag } from './ui'
import { GitBranch, ArrowUpRight, Check } from 'lucide-react'
import './landingReview.css'
type CheckRow = readonly [input: string, expectedMs: number, aPass: boolean, bPass: boolean]

const ROWS: readonly CheckRow[] = [
  ['250ms', 250, true, true],
  ['1m30s', 90000, false, true],
  ['1h2m3s4ms', 3723004, false, true],
]

export function LandingReview() {
  const titleId = useId()
  return (
    <section className="lr" aria-labelledby={titleId}>
      <div className="lr-card">
        <div className="lr-top">
          <span className="lr-file">
            <GitBranch size={14} strokeWidth={2} aria-hidden="true" />
            <code className="lr-file-name">duration.py</code>
          </span>
          <StatusTag>Recorded AWS</StatusTag>
        </div>

        <h2 className="lr-title" id={titleId}>
          Parse compound durations
        </h2>

        <ViewTabs
          label="Recorded run detail"
          listClass="lr-tabs"
          tabClass="lr-tab"
          activeClass="lr-active"
          panelClass="lr-panel"
          tabs={[
            {
              id: 'checks',
              label: 'Checks',
              content: (
                <CheckTable
                  label="Recorded test sample"
                  headers={['Input', 'Expected (ms)', 'A · 6/8', 'B · 8/8']}
                  highlight={[3]}
                  rows={ROWS.map(([input, expected, a, b]) => ({
                    key: input,
                    cells: [input, expected, <CheckMark passed={a} />, <CheckMark passed={b} />],
                  }))}
                />
              ),
            },
            {
              id: 'outcome',
              label: 'Outcome',
              content: (
                <ul className="lr-facts">
                  <li>Candidate B passed all 8 checks.</li>
                  <li>Candidate A rejected both compound inputs.</li>
                  <li className="lr-fact-file">
                    <span className="lr-fact-label">Selected file</span>
                    <span className="lr-fact-row">
                      <code className="lr-code">duration.py</code>
                      <span className="lr-fact-sub">
                        SHA-256 prefix <code className="lr-code">d7aedc448402</code>
                      </span>
                    </span>
                  </li>
                </ul>
              ),
            },
          ]}
        />
        <div className="lr-foot">
          <a className="lr-link" href="#/evidence/single">
            Inspect recorded run
            <ArrowUpRight size={14} strokeWidth={2} aria-hidden="true" />
          </a>
          <Badge className="lr-selected" variant="positive">
            <Check size={14} strokeWidth={2.5} aria-hidden="true" />B selected
          </Badge>
        </div>
      </div>
    </section>
  )
}

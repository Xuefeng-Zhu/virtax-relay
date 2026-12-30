import { Button } from './components/ui/button'
import { LandingMenu } from './LandingMenu'
import {
  ArrowRight,
  ArrowUpRight,
  Check,
  Download,
  GitBranch,
  Layers,
  Network,
  Play,
  Server,
  Timer,
} from 'lucide-react'
import { LandingReview } from './LandingReview'
import './landing.css'

const sample = '/?profile=atlas-owner#/fleet'

function Brand() {
  return (
    <a className="lpBrand" href="#/fleet" aria-label="Relay home">
      <img src="/symbol.svg" alt="" width="35" height="35" />
      Relay
    </a>
  )
}

const sections = [
  { label: 'How it works', href: '#how-it-works' },
  { label: 'Evidence', href: '#evidence' },
  { label: 'Compute', href: '#compute' },
] as const
function Navigation() {
  return (
    <header className="lpHeader">
      <div className="lpWrap lpBar">
        <Brand />
        <LandingMenu links={sections} />
        <nav id="landing-nav" aria-label="Main">
          {sections.map(({ label, href }) => (
            <a key={href} href={href}>
              {label}
            </a>
          ))}
        </nav>
        <Button asChild>
          <a className="lpWorkspaces" href="#profiles">
            Sample workspaces <ArrowUpRight />
          </a>
        </Button>
      </div>
    </header>
  )
}

const steps = [
  {
    title: 'Plan a task',
    Icon: Layers,
    text: 'Define the spec. Approve the test cases and repair limit, then start the run.',
  },
  {
    title: 'Compare branches',
    Icon: GitBranch,
    text: 'Run both patches against the same revision. See which checks failed and what changed.',
  },
  {
    title: 'Export a PR draft',
    Icon: Download,
    text: 'Select a passing branch. Get the patch, test evidence and a PR description in one ZIP.',
  },
]

// A read-only preview of the archived byoc-web record. The landing test checks
// these values against the same JSON served by the evidence viewer.
const branches = [
  { name: 'main', passed: 3 },
  { name: 'candidate-a', passed: 6 },
  { name: 'candidate-b', passed: 8 },
]

function RecordedRun() {
  return (
    <section className="lpProof" id="evidence" tabIndex={-1} aria-labelledby="evidence-title">
      <div className="lpCase">
        <div>
          <div className="lpEyebrow">
            <i /> Recorded AWS run · Single worker
          </div>
          <h2 id="evidence-title">One run, two fixes.</h2>
          <p>
            The private link went down for 52 seconds during a parser test. The VM stayed up, but
            new work stopped until the owner renewed access. Two fixes shared a starting Point. Only
            one passed all eight tests.
          </p>
          <a className="lpTextLink" href="#/evidence/single">
            Inspect the run <ArrowRight />
          </a>
        </div>
        <div className="lpBranches">
          <div className="lpFile">
            <GitBranch /> duration.py <span>Tests passed</span>
          </div>
          {branches.map(({ name, passed }) => (
            <div key={name} className="lpBranch">
              <span className="lpNode" aria-hidden="true" />
              {name}
              <span className="lpChecks" aria-hidden="true">
                {Array.from({ length: 8 }, (_, j) => (
                  <i key={j} data-pass={j < passed} />
                ))}
              </span>
              {passed}/8
            </div>
          ))}
          <div className="lpSelected">
            <Check /> Selected candidate-b <code>d7aedc448402</code>
          </div>
        </div>
      </div>
      <div className="lpMore">
        <a href="#/evidence/pair">
          <Network />
          <div>
            <b>Two-worker recovery</b>
            <p>
              Worker lost at step 3. Restored at step 2 from the last shared Point. One step
              replayed.
            </p>
          </div>
          <ArrowUpRight />
        </a>
        <a href="#/evidence/priority">
          <Timer />
          <div>
            <b>Intermission</b>
            <p>
              A batch made room for urgent work, then resumed. 48 trials with a prepared guest and
              one scheduling slot.
            </p>
          </div>
          <ArrowUpRight />
        </a>
      </div>
    </section>
  )
}

export function LandingPage() {
  return (
    <div className="lp">
      <Navigation />
      <main className="lpWrap" id="first-use" tabIndex={-1}>
        <section className="lpHero" aria-labelledby="landing-title">
          <div className="lpCopy">
            <div className="lpEyebrow">
              <i /> Relay software factory
            </div>
            <h1 id="landing-title">
              Define the fix.
              <span>Verify the result.</span>
            </h1>
            <p>
              Track one task from spec to PR draft. Compare two fixes, inspect failed tests and
              approve the exact patch you want.
            </p>
            <div className="lpActions">
              <Button asChild variant="default" size="lg">
                <a className="lpPrimary" href="/?profile=atlas-owner#/projects">
                  Open projects <ArrowRight />
                </a>
              </Button>
              <Button asChild size="lg">
                <a href="#/compute/single">Set up a VM</a>
              </Button>
            </div>
            <div className="lpHint">
              Local replay · No GitHub writes. <a href={sample}>Try sample</a>
            </div>
          </div>
          <LandingReview />
        </section>
        <section className="lpSteps" id="how-it-works" tabIndex={-1} aria-label="How it works">
          {steps.map(({ title, Icon, text }) => (
            <div key={title}>
              <h2>
                <Icon />
                {title}
              </h2>
              <p>{text}</p>
            </div>
          ))}
        </section>
        <RecordedRun />
        <section className="lpCompute" id="compute" tabIndex={-1} aria-labelledby="compute-title">
          <div>
            <div className="lpEyebrow">
              <i /> Get started
            </div>
            <h2 id="compute-title">Choose your compute</h2>
            <p>
              Connect through a private owner link and authorize specific workers. Relay never asks
              for SSH keys or installs software on your host.
            </p>
          </div>
          <div className="lpChoices">
            <a href="#/compute/single">
              <Server />
              Single Linux VM or Virtax server
              <ArrowRight />
            </a>
            <a href="#/compute/pair">
              <Network />
              Two workers with shared storage
              <ArrowRight />
            </a>
            <a href={sample}>
              <Play />
              Local sample workspace
              <ArrowRight />
            </a>
          </div>
        </section>
      </main>
      <footer className="lpWrap lpFoot">
        <a href="#/fleet">
          <img src="/symbol.svg" alt="" width="24" height="24" />
          Relay
        </a>
        <a href="#/evidence/single">
          Explore recorded runs <ArrowUpRight />
        </a>
      </footer>
    </div>
  )
}

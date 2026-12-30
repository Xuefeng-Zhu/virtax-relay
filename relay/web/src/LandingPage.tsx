import { useRef, useState } from 'react'
import {
  ArrowRight,
  ArrowUpRight,
  Check,
  Download,
  GitBranch,
  Layers,
  Menu,
  Network,
  Play,
  Server,
  Timer,
  X,
} from 'lucide-react'
import { ComputeStack } from './ComputeStack'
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

function Navigation() {
  const [open, setOpen] = useState(false)
  const toggle = useRef<HTMLButtonElement>(null)
  return (
    <header
      className="lpHeader"
      onClick={(event) => {
        if ((event.target as Element).closest('a')) setOpen(false)
      }}
      onBlur={(event) => {
        if (!event.currentTarget.contains(event.relatedTarget)) setOpen(false)
      }}
      onKeyDown={(event) => {
        if (open && event.key === 'Escape') {
          setOpen(false)
          toggle.current?.focus()
        }
      }}
    >
      <div className="lpWrap lpBar">
        <Brand />
        <button
          className="lpMenu"
          ref={toggle}
          aria-controls="landing-nav"
          aria-expanded={open}
          aria-label={open ? 'Close menu' : 'Open menu'}
          onClick={() => setOpen(!open)}
        >
          {open ? <X /> : <Menu />}
        </button>
        <nav id="landing-nav" aria-label="Main" data-open={open}>
          <a href="#how-it-works">How it works</a>
          <a href="#evidence">Evidence</a>
          <a href="#compute">Compute</a>
        </nav>
        <a className="lpWorkspaces" href="#profiles">
          Sample workspaces <ArrowUpRight />
        </a>
      </div>
    </header>
  )
}

const steps = [
  {
    title: 'Define',
    Icon: Layers,
    text: 'Specify that 2m15s should return 135000 milliseconds.',
  },
  {
    title: 'Compare',
    Icon: GitBranch,
    text: 'Check each fix against your examples and the original tests.',
  },
  {
    title: 'Download',
    Icon: Download,
    text: 'Keep the verified file. Sending a report to test CI needs separate approval.',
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
              <i /> Software factory
            </div>
            <h1 id="landing-title">
              Define the fix.
              <br />
              <span>Verify the result.</span>
            </h1>
            <p>
              Describe a change, set acceptance examples and review the patch against the original
              code. Export a local PR draft when the checks pass.
            </p>
            <div className="lpActions">
              <a className="lpPrimary" href="/?profile=atlas-owner#/projects">
                Open projects <ArrowRight />
              </a>
              <a href="#/compute/single">Set up a VM</a>
            </div>
            <div className="lpHint">
              Try preset fixes offline or review a public repo with Vibe Pro.{' '}
              <a href={sample}>Try sample</a>
            </div>
          </div>
          <ComputeStack />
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

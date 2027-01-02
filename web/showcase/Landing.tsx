import { ArrowRight, ArrowUpRight, GitBranch, Server, Play, Activity } from 'lucide-react'
import { useEffect } from 'react'
import { Button } from '../src/components/ui/button'
import { ComputeStack } from '../src/ComputeStack'
import { LandingMenu } from '../src/LandingMenu'
import '../src/landing.css'
import './demo.css'

const repo = 'https://github.com/Xuefeng-Zhu/virtax-relay/tree/codex/relay-software-hub'
const links = [
  { label: 'How it works', href: '#how-it-works' },
  { label: 'Virtax', href: '#virtax' },
  { label: 'GitHub', href: repo },
]

export default function Landing() {
  useEffect(() => { document.getElementById(location.hash.slice(1))?.scrollIntoView() }, [])
  return <div className="lp guestLanding">
    <header className="lpHeader"><div className="lpWrap lpBar">
      <a className="lpBrand" href="/" aria-label="Relay home"><img src="/symbol.svg" alt="" width="35" height="35" />Relay</a>
      <LandingMenu links={links} />
      <nav id="landing-nav" aria-label="Main">{links.map(({href,label}) =>
        <a key={href} href={href}>{label}</a>)}</nav>
      <Button asChild><a className="lpWorkspaces" href="/app#/projects">Open workspace <ArrowUpRight /></a></Button>
    </div></header>
    <main className="lpWrap">
      <section className="lpHero" aria-labelledby="landing-title">
        <div className="lpCopy">
          <div className="lpEyebrow"><i />Built on Virtax</div>
          <h1 id="landing-title">Ship a change.<br /><span>Fork a failure.</span></h1>
          <p>Host your services, build with an agent and investigate incidents on a copy of the running system. All in Relay.</p>
          <div className="lpActions">
            <Button asChild variant="default" size="lg"><a className="lpPrimary" href="/app#/p/northwind">Try Relay <ArrowRight /></a></Button>
            <Button asChild size="lg"><a href="https://youtu.be/uPLXt1qWlR0" target="_blank" rel="noreferrer"><Play /> Watch demo</a></Button>
          </div>
          <div className="lpHint">Private demo workspace · No sign-up required</div>
        </div>
        <ComputeStack />
      </section>
      <section className="lpSteps" id="how-it-works" aria-label="How it works">
        <div><h2><Server />Host services</h2><p>Explore the Northwind order system. Trace the API’s connections to its workers, PostgreSQL and Redis.</p></div>
        <div><h2><GitBranch />Build a feature</h2><p>Ask the Software Factory to count shipped orders. Steer the plan, inspect the patch and approve the release.</p></div>
        <div><h2><Activity />Resolve an incident</h2><p>Find out why 16 orders stopped moving. Review the fix and decide when to retry the delayed shipments.</p></div>
      </section>
      <section className="lpCompute" id="virtax" aria-labelledby="virtax-title">
        <div><div className="lpEyebrow"><i />Inside a Virtax Point</div>
          <h2 id="virtax-title">What happened to order 1105?</h2>
          <p>PostgreSQL marked it incompatible. Redis still showed it as pending. In a two-worker trial, Relay preserved both records and a live memory marker on another host.</p>
          <p>The demo saves your approvals. Agent edits, GitHub and infrastructure operations are replays.</p>
        </div>
        <div className="lpChoices">
          <a href="/app#/p/northwind/services"><Server />Explore the service map <ArrowRight /></a>
          <a href="/app#/compute"><Activity />Configure sample compute <ArrowRight /></a>
          <a href={repo+'/docs/hub-repair.md'}><GitBranch />Inspect the native trial <ArrowUpRight /></a>
        </div>
      </section>
    </main>
    <footer className="lpWrap lpFoot">
      <a href="/"><img src="/symbol.svg" alt="" width="24" height="24" />Relay</a>
      <a href={repo}>Source on GitHub <ArrowUpRight /></a>
    </footer>
  </div>
}

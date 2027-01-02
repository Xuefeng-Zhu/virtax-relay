import { useEffect, useState } from 'react'
import { createRoot } from 'react-dom/client'
import { ArrowRight, ArrowUpRight, CircleCheck, GitFork, Layers, List, Network, RotateCcw } from 'lucide-react'
import '../src/style.css'
import '../src/ui.css'
import '../src/fleet.css'
import '../src/workspaceShell.css'
import '../src/cloud.css'
import '../src/relaySystem.css'
import '../src/controls.css'
import '../src/navigation.css'
import '../src/motion.css'
import { SidebarProvider } from '../src/components/ui/sidebar'
import { Button } from '../src/components/ui/button'
import { TooltipProvider } from '../src/components/ui/tooltip'
import { RelayRail } from '../src/RelayRail'
import { ServiceMap } from '../src/HubServices'
import { Status, Head, Facts } from '../src/HubShared'
import type { Item } from '../src/hubApi'
import '../src/hub.css'
import './demo.css'

const source = 'https://github.com/Xuefeng-Zhu/virtax-relay/tree/codex/relay-software-hub'
const video = 'https://youtu.be/uPLXt1qWlR0'
const pages = [
  {key:'projects', label:'Projects'}, {key:'runs', label:'Tasks'},
  {key:'approvals', label:'Reviews'}, {key:'compute', label:'Compute'},
]
const tabs = ['Overview','Services','Tasks','Deployments','Incidents','Evidence']
const actions = {
  create: ['Create task', 'Add a shipped-order counter', 'Start a Software Factory task in a private copy of Development Base.'],
  deploy: ['Approve deployment', 'Review the order counter', 'The agent replay added shipped_count to GET /orders. All seven checks passed.'],
  investigate: ['Fork incident', '16 express orders are stuck', 'All six services are healthy. The shipping monitor found orders without carrier receipts.'],
  release: ['Approve fix', 'The repair passed QA and Preview', 'Ship the corrected message format. Existing orders stay queued until you approve a retry.'],
  retry: ['Retry 16 orders', 'New orders are shipping', 'Approve a separate retry for the 16 orders still waiting in the queue.'],
}
type Action = keyof typeof actions
type Run = {status: string; steps: Record<string, {status: string; result?: Record<string, number|string>}>}
type Evidence = {marker: string; report: string; postgres: string; redis: string; disks: string[]}
const jobs: Record<string,string> = {
  prepare:'Build feature', deploy:'Approve release', monitor:'Check shipments', investigate:'Authorize fork',
  fork:'Inspect Point', repair:'Test repair', release:'Approve fix', check:'Verify new orders',
  retry:'Authorize retry', recover:'Reconcile orders',
}
function services(release: number): Item[] {
  const data = [
    ['web','Storefront','api'], ['api','Orders API','postgres','redis'],
    ['worker','Shipment consumer','redis','postgres'], ['cron','Order monitor','api'],
    ['postgres','Order records'], ['redis','Shipment queue'],
  ]
  return data.map(([id, description,...deps])=>({
    id,name:id==='postgres'?'PostgreSQL':id==='redis'?'Redis':id, kind:id, status:'healthy',
    version:id==='api'?release:1, updated_at:description,
    dependencies:deps.map(service_id=>({service_id,kind:'declared'})),
  }))
}

function Topology({items, selected}: {items:Item[]; selected?:string}) {
  const [list,setList]=useState(()=>window.innerWidth<780)
  const service=items.find(s=>s.id===selected)
  return <>
    <div className="demoHeading"><h2>Services</h2>
      <Button size="sm" onClick={()=>setList(!list)}>{list?<><Network/> Map</>:<><List/> List</>}</Button>
    </div>
    {list?<div className="demoRows">{items.map(s=><a key={s.id} href={'#/services/'+s.id}>
      <strong>{s.name}</strong><span>{s.updated_at}</span><Status value="healthy"/></a>)}</div>:
      <ServiceMap items={items} active={selected} href={id=>'#/services/'+id}/>}
    {service&&<section className="demoBox"><h2>{service.name} · {service.updated_at}</h2>
      <Facts data={[[ 'Environment','Production · replay'],['Version','v'+service.version],
        ['Dependencies', service.dependencies?.map(x=>x.service_id).join(', ')||'None']]}/>
    </section>}
  </>
}

function Trial({e}:{e:Evidence}) {
  return <section className="demoBox">
    <div className="demoHeading"><h2>Order #1105</h2><span className="demoTag">Azure trial · replay</span></div>
    <p>In a separate two-host trial, the investigation VM preserved the original disagreement.</p>
    <div className="demoCompare">
      <strong>Evidence</strong><strong>worker-1</strong><strong>worker-0</strong>
      <span>PostgreSQL</span><span>{e.postgres}</span><span>{e.postgres}</span>
      <span>Redis</span><span>{e.redis}</span><span>{e.redis}</span>
      <span>Memory</span><code>{e.marker}</code><code>{e.marker}</code>
    </div>
    <details><summary>View offline verification</summary>
      <pre>{'$ python3 -I -B -S scripts/verify_hub_trial.py\n\n'+e.report}</pre>
      <a href={source+'/results/hub-handoff'}>Inspect the archived records ↗</a>
    </details>
  </section>
}

function Demo(){
  const [hash,route]=useState(location.hash)
  const [run,setRun]=useState<Run>()
  const [proof,setProof]=useState<Evidence>()
  const [pending,busy]=useState(false)
  const [error,setError]=useState('')
  const [reset,confirmReset]=useState(false)
  const [view,setView]=useState('Preview')
  const [,raw,selected]=hash.split('/')
  const page=raw==='runs'?'tasks':raw==='approvals'?'reviews':raw==='compute'?'evidence':
    tabs.some(t=>t.toLowerCase()===raw)?raw:'overview'
  const s=run?.steps??{}
  const done=(key:string)=>s[key]?.status==='succeeded'
  const finished=run?.status==='succeeded'
  const action: Action|undefined=run?.status==='new'?'create':
    (Object.keys(actions) as Action[]).find(key=>s[key]?.status==='waiting')
  const incident=done('monitor'),fixed=done('check')
  const items=services(fixed?5:incident?4:3)
  const current=Object.keys(jobs).find(k=>s[k]&&!done(k))
  const working=!!run&&!action&&run.status==='running'
  const open=(page:string)=>{ location.hash='#/'+page; window.scrollTo(0,0) }
  async function load(command?:Action|'reset'){
    if (command) busy(true)
    try{
      const res=await fetch('/demo/'+(command??'state'),command?{method:'POST',headers:{'X-Relay-Demo':'1'}}:{})
      if(!res.ok) throw Error(res.status===429?'Demo at capacity. Try again shortly.':'Could not update this session. Refresh to continue.')
      const next:Run=await res.json()
      setRun(next);setError('')
      if(command){
        setView('Preview')
        open(command==='create'?'tasks':command==='reset'?'overview':'incidents')
      }
    } catch(err){setError(err instanceof Error?err.message:'Connection interrupted')}
    finally{if(command)busy(false)}
  }
  useEffect(()=>{
    void load()
    void fetch('/demo/evidence').then(r=>r.json()).then(setProof).catch(()=>setError('Evidence unavailable.'))
    function navigate(){route(location.hash);confirmReset(false)}
    window.addEventListener('hashchange',navigate)
    return ()=>window.removeEventListener('hashchange',navigate)
  },[])
  useEffect(()=>{
    if(working&&!error&&!pending){
      const timer=setTimeout(()=>void load(),650)
      return ()=>clearTimeout(timer)
    }
  },[run,working,error,pending])
  const showTask=page==='tasks'||(page==='reviews'&&action==='deploy')
  const showIncident=page==='incidents'||(page==='reviews'&&incident)
  return <SidebarProvider className="fleet clApp rxWorkspace hub showcase">
    <RelayRail active={page==='tasks'?'runs':page==='reviews'?'approvals':page==='evidence'?'compute':'projects'}
      pages={pages} scope="Northwind" mode="Demo mode" role="Guest" pending={Number(!!action&&action!=='create')}
      workspace={<div className="clSwitch"><Layers size={16}/> Northwind</div>}
      destinations={tabs.map(label=>({label,group:'Go to',id:label,href:'#/'+label.toLowerCase()}))}/>
    <main className="flWrap">
      <div className="hubTrail"><a href="#/overview">Projects</a><span>/</span><strong>Northwind</strong>
        <span className="demoTag">Demo mode</span>
        <Button className="hubRole" size="sm" variant="ghost" disabled={pending||working} onClick={()=>confirmReset(!reset)}><RotateCcw/> Reset</Button>
      </div>
      {reset&&<div className="demoNotice">Start over in this browser? Your current progress will be cleared.
        <Button size="sm" onClick={()=>confirmReset(false)}>Cancel</Button>
        <Button size="sm" variant="default" onClick={()=>{confirmReset(false);void load('reset')}}>Reset demo</Button></div>}
      <nav className="hubTabs" aria-label="Project">{tabs.map(label=><a key={label} href={'#/'+label.toLowerCase()}
        aria-current={page===label.toLowerCase()?'page':undefined}>{label}</a>)}</nav>
      <Head title={page==='overview'?'Northwind Orders':page==='evidence'?'Virtax evidence':page[0].toUpperCase()+page.slice(1)}
        note="Interactive workflow · Agent edits and infrastructure actions are replays.">
        <Button asChild size="sm"><a href={video} target="_blank" rel="noreferrer">Watch demo <ArrowUpRight/></a></Button>
      </Head>
      {error?<p role="alert">{error} <Button onClick={()=>location.reload()}>Refresh</Button></p>:
        <section className="demoNext" aria-live="polite">
          <div><strong>{finished?'18 orders verified':action?actions[action][1]:current?jobs[current]+'…':'Opening your workspace…'}</strong>
            <p>{finished?'All 16 delayed shipments recovered. Both control orders passed. Incident closed.':
              action?actions[action][2]:'Relay is loading the next step from PostgreSQL.'}</p></div>
          {action&&<Button disabled={pending} variant="default" onClick={()=>void load(action)}>{actions[action][0]} <ArrowRight/></Button>}
          {finished&&<Button onClick={()=>void load('reset')} disabled={pending}>Run again</Button>}
        </section>}
      {page==='overview'&&<div className="demoSummary">
        {[['Services','6 healthy'],['Tasks',done('repair')?'2 tasks':done('prepare')?'1 task':'No tasks'],['Incidents',finished?'Resolved':incident?'1 open · P1':'None open']].map(([label,value])=>
          <a key={label} href={'#/'+label.toLowerCase()}><span>{label} <ArrowUpRight size={15}/></span><strong>{value}</strong></a>)}
      </div>}
      {(page==='overview'||page==='services')&&<Topology items={items} selected={selected}/>}
      {showTask&&<div className="demoColumns">
        <section className="demoBox"><h2>Software Factory</h2>
          <p>Count shipped orders in the response from GET /orders.</p>
          {done('prepare')?<><p><GitFork size={16}/> Development Base → task VM</p>
            <p>Agent replay · Updated api.py in an isolated environment and ran the order tests.</p>
            <strong><CircleCheck size={16}/> {s.prepare.result?.checks}/7 checks passed</strong></>:<p>Use Create task to begin the guided feature.</p>}
          {done('repair')&&<p><a href="#/incidents">View repair task →</a></p>}
        </section>
        <section className="demoBox"><div className="hubTools">{['Preview','Code','Tests'].map(k=><Button key={k} size="sm" variant={view===k?'default':'outline'} onClick={()=>setView(k)}>{k}</Button>)}</div>
          {!done('prepare')?<p>The task results will appear here.</p>:view==='Tests'?<p>All seven checks passed, including the API response and order count.</p>:
           <pre>{view==='Code'?'+ shipped = sum(state == "shipped" for _, state in rows)\n+ response["shipped_count"] = shipped':
             'GET /orders   200 OK\n\n'+JSON.stringify({orders:[[1121,'shipped']],shipped_count:s.prepare.result?.shipped_count},null,2)}</pre>}
        </section>
      </div>}
      {page==='reviews'&&!showTask&&!showIncident&&<p>No pending decisions.</p>}
      {showIncident&&<>
        <section className="demoBox"><div className="demoHeading"><h2>{incident?'Express orders missing shipments':'Order monitor'}</h2>
          <Status value={finished?'resolved':incident?'P1':'healthy'}/></div>
          <p>{!incident?'Approve the feature deployment to run the shipment monitor.':
            finished?'16 orders requeued and 18 verified. No remaining backlog.':
            'The queue and carrier receipts disagree. The worker expects format 1 but the API sent format 2.'}</p>
          {done('repair')&&<><h3>Repair task · API only</h3>
            <pre>{'- enqueue(order, 2)\n+ enqueue(order, 1)'}</pre>
            <p>Prepared patch replay · Independent QA and Preview forks each shipped orders 7101 and 7102 once.</p></>}
        </section>
        {done('fork')&&proof&&<Trial e={proof}/>}
      </>}
      {page==='deployments'&&<section className="demoRows">
        {[[5,'API · Restore queue compatibility',fixed],[4,'API · Shipped order count',incident],[3,'Northwind · Six services',true]]
          .map(([version,title,live])=><a key={String(version)} href={version===5?'#/incidents':version===4?'#/tasks':'#/services'}>
            <code>v{version}</code><strong>{title}</strong><Status value={live?'deployed':'pending'}/></a>)}
      </section>}
      {page==='evidence'&&proof&&<Trial e={proof}/>}
      <details className="demoLog"><summary>Durable Workflow Engine · {Object.keys(s).filter(done).length} of 10 steps complete</summary>
        {Object.entries(jobs).map(([key,name])=><div key={key}>{name}<Status value={s[key]?.status??'pending'}/></div>)}</details>
      <footer className="demoFoot">Private guest session · 24 hours <a href={source} target="_blank" rel="noreferrer">Source & verification ↗</a></footer>
    </main>
  </SidebarProvider>
}
createRoot(document.getElementById('root')!).render(<TooltipProvider><Demo/></TooltipProvider>)

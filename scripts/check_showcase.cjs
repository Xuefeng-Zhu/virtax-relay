// Run with a loopback or explicitly selected public Northwind demo URL.
const {chromium} = require('../web/node_modules/playwright')
const assert = require('node:assert/strict')
const path = require('node:path')
const [url, output] = process.argv.slice(2)
;(async()=>{
  const chrome = await chromium.launch({channel:'chrome'})
  try {
    const a = await chrome.newPage({viewport:{width:1400,height:925}})
    const b = await chrome.newPage({viewport:{width:390,height:844}, isMobile:true, hasTouch:true})
    const errors = []
    for (const page of [a,b]) {
      page.on('pageerror',e=>errors.push(e.message))
      page.on('response', r=>{if(r.status()>=400) errors.push([r.status(),r.url()])})
    }
    const wait = (page,name)=>page.getByRole('button',{name,exact:true}).waitFor({timeout:20000})
    const click = async (page,name)=>{await wait(page,name); await page.getByRole('button',{name,exact:true}).click()}
    const shot = async (page,label)=>{
      console.log(label)
      await page.evaluate(()=>document.fonts.ready)
      await page.screenshot({path:path.join(output,label+'.png'),fullPage:true})
      assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1),'overflow '+label)
    }
    for(const p of [a,b]) {await p.goto(url,{timeout:90000});await wait(p,'Create task')}
    await shot(a,'home')
    await shot(b,'mobile')
    await a.getByRole('region',{name:'Service map'}).getByText('PostgreSQL',{exact:true}).click()
    await a.getByText('PostgreSQL · Order records').waitFor({timeout:5000})
    for (const p of [a,b]){
      const id=p===a?'desktop':'mobile'
      await click(p,'Create task')
      await wait(p,'Approve deployment')
      await shot(p,id+'-preview')
      await click(p,'Code')
      await click(p,'Tests')
      await click(p,'Approve deployment')
      await click(p,'Fork incident')
      await wait(p,'Approve fix')
      await p.reload()
      await wait(p,'Approve fix')
      await p.getByText('Order #1105',{exact:true}).waitFor()
      await shot(p,id+'-fork')
      await click(p,'Approve fix')
      await click(p,'Retry 16 orders')
      await wait(p,'Run again')
      await p.getByText('18 orders verified',{exact:true}).waitFor()
      await shot(p,id+'-final')
      if(p===a){await b.reload();await wait(b,'Create task')}
      await click(p,'Run again')
      await wait(p,'Create task')
    }
    assert.deepEqual(errors,[])
    console.log('PASS desktop + mobile, isolated progress, review after reload, retry and reset')
  }finally{await chrome.close()}
})().catch(e=>{console.error(e);process.exitCode=1})

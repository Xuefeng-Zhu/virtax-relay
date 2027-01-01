// Operator-side UI driver for the reviewed Shopfront static export.
// JSON actions address visible controls only, never code, URLs or selectors.
const {chromium}=require('../web/node_modules/playwright')
const {createServer}=require('node:http')
const readline=require('node:readline')
const {createHash}=require('node:crypto')
const fs=require('node:fs')
const path=require('node:path')
const assert=require('node:assert/strict')
const prefix='/shopfront-next/'
const types={'.html':'text/html; charset=utf-8','.css':'text/css','.js':'text/javascript','.txt':'text/plain','.ico':'image/x-icon','.woff2':'font/woff2'}
function serve(directory) {
 const root=fs.realpathSync(directory)
 return createServer((req,res)=>{
  try{
   assert(req.method==='GET'&&req.headers.host==='127.0.0.1:'+req.socket.localPort)
   const url=new URL(req.url,'http://127.0.0.1')
   assert(url.pathname.startsWith(prefix))
   let name=decodeURIComponent(url.pathname.slice(prefix.length))
   if(name.endsWith('/')||!name)name+='index.html'
   assert(/^[a-zA-Z0-9_./()@\[\]-]+$/.test(name)&&!name.includes('..'))
   const type=types[path.extname(name)],f=fs.realpathSync(path.join(root,name))
   assert(type&&f.startsWith(root+'/')&&fs.statSync(f).size<6000000&&fs.statSync(f).isFile())
   const bytes=fs.readFileSync(f)
   res.writeHead(200,{'Content-Type':type,'Cache-Control':'no-store','X-Content-Type-Options':'nosniff','Content-Security-Policy':"default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; connect-src 'self'; frame-src 'none'; base-uri 'none'; object-src 'none'; form-action 'none'; frame-ancestors 'none'"})
   res.end(bytes)
  }catch{res.writeHead(404);res.end()}
 })
}
const selector='a[href],button,input,select'
async function snapshot(page){
 return page.evaluate((sel)=>{
 const compact=s=>(s||'').replace(/\s+/g,' ').trim().slice(0,94)
 const visible=e=>e.getClientRects().length>0&&getComputedStyle(e).visibility==='visible'
 const controls=[]
 Array.from(document.querySelectorAll(sel)).forEach((e,i)=>{
  if(!visible(e)||e.matches('a')&&e.origin!==location.origin)return
  const item=e.closest('article,li')
  const context=compact(item?.querySelector('h2,h3,h4')?.innerText)
  const name=compact(e.getAttribute('aria-label')||e.labels?.[0]?.innerText||e.innerText||e.id||e.placeholder)
  if(!name||name==='Skip to main content')return
  const t=e.tagName==='A'?'link':e.tagName==='BUTTON'?'button':e.type
  const c={id:i,type:t,name}
  if(context&&context!==name)c.item=context
  if(e.disabled)c.disabled=true
  if(e.checked)c.checked=true
  if(e.options)c.options=Array.from(e.options).map(o=>[o.value,compact(o.text)])
  if(e.value&&/^(number|radio|select-one|range)$/.test(t))c.value=e.value
  controls.push(c)
 })
 return {url:location.pathname+location.search,text:document.body.innerText.trim().slice(0,5300),controls:controls.slice(0,86)}
 },selector)
}
const sha=b=>createHash('sha256').update(b).digest('hex')
async function main(){
 const server=serve(process.argv[2])
 const preview=process.argv[3]==='--preview'
 await new Promise(resolve=>server.listen(preview?18971:0,'127.0.0.1',resolve))
 const base='http://127.0.0.1:'+server.address().port
 if(preview){console.log(base+prefix);return}
 const folder=fs.realpathSync(process.argv[3])
 const browser=await chromium.launch({channel:'chrome',args:['--disable-background-networking','--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1']})
 try{
 const width=Number(process.argv[4]||1280)
 assert([1280,390,320].includes(width))
 const context=await browser.newContext({viewport:{width,height:840},serviceWorkers:'block',acceptDownloads:false,reducedMotion:'reduce'})
 const errors=[]
 context.on('page',p=>p.on('pageerror',e=>errors.push(e.message.slice(0,155))))
 await context.route('**/*',r=>r.request().method()==='GET'&&r.request().url().startsWith(base+prefix)?r.continue():r.abort())
 context.setDefaultTimeout(3200)
 let page=await context.newPage()
 const tabs=[page]
 await page.goto(base+prefix)
 const write=o=>process.stdout.write(JSON.stringify(o)+'\n')
 let seq=0
 const observe=async(action,error='')=>{
  await page.waitForTimeout(740)
  const f=await snapshot(page)
  const png=await page.screenshot({fullPage:true,animations:'disabled'})
  const file=String(seq).padStart(3,'0')+'.png'
  fs.writeFileSync(path.join(folder,file),png,{flag:'wx'})
  const state={seq:seq++,tab:tabs.indexOf(page),action,...f,error,errors:errors.splice(0),file,sha256:sha(png)}
  fs.writeFileSync(path.join(folder,file.replace('png','json')),JSON.stringify(state),{flag:'wx'})
  write(state)
 }
 await observe(['start'])
 for await(const line of readline.createInterface({input:process.stdin})){
  const act=JSON.parse(line)
  if(act[0]==='stop')break
  assert(seq<=75&&Array.isArray(act)&&act.length<=3)
  const [op,id,value]=act
  let error=''
  try{
   if(op==='reload')await page.reload()
   else if(op==='back')await page.goBack()
   else if(op==='forward')await page.goForward()
   else if(op==='tab'){assert(tabs[id]&&Number.isInteger(id));page=tabs[id];await page.bringToFront()}
   else{
    const control=(await snapshot(page)).controls.find(c=>c.id===id)
    assert(control&&!control.disabled&&!/place order|pay now|submit order/i.test(control.name))
    const el=page.locator(selector).nth(id)
    if(op==='click'){
     if(control.type==='radio')await el.locator('..').click()
     else await el.click()
    }else if(op==='open'){
     const href=await el.getAttribute('href')
     assert(control.type==='link'&&tabs.length<3&&href.startsWith(prefix))
     page=await context.newPage();tabs.push(page);await page.goto(base+href)
    }else if(op==='select'){
     assert(control.options?.some(o=>o[0]===value));await el.selectOption(value)
    }else if(op==='fill'){
     assert(['number','text','search','tel','email'].includes(control.type))
     assert(typeof value==='string'&&/^[a-zA-Z0-9 .,()-]{0,32}$/.test(value)&&!/[0-9]{9}/.test(value))
     assert(!/card|payment|cvc|cvv|expir/i.test(control.name))
     await el.fill(value);await el.blur()
    }else throw Error('unsupported')
   }
  }catch(e){error='Action unavailable on this screen. Inspect controls again.'}
  await observe(act,error)
 }
 }finally{await browser.close();server.close()}
}
main().catch(e=>{console.error(e.message.slice(0,210));process.exit(1)})

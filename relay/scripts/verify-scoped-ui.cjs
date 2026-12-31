// Standalone acceptance. Run with Node from the extracted relay/ directory.
const {chromium} = require(process.cwd()+'/web/node_modules/playwright')
const assert = require('node:assert/strict')
const src = require('node:fs').readFileSync('scripts/flow-browser.cjs','utf8')
const check=(yes,name)=>{assert(yes,name);console.log('PASS',name)}
;(async()=>{
 const chrome = await chromium.launch({channel:'chrome'})
 try {
  const page=await chrome.newPage({offline:true})
  await page.setContent(`<main>
    <section><h2>Inventory</h2>
    <dl><dt>Count</dt><dd>41</dd><dt>Reserved</dt><dd>37</dd></dl>
    <div><strong>Active</strong><output>73</output></div>
    <div><div>Balance</div><div>€64.02</div></div>
    <p>Backlog<br>10</p>
    <label>Sort by<select><option value="a">Volume</option><option value="b">Cost</option></select></label>
    <p hidden>Count 63</p><button>Count 999</button><div role="button">Restricted</div>
    <p>Sales <strong>26</strong><span style="display:none">fake</span><button>extra</button></p></section>
    <section><h2>Returns</h2><p>Count 63</p></section>
    <section aria-label="Backoffice"><div><span>Quality</span><span>55%</span></div></section>
    <section><header><h3>Adjustments</h3></header><p>Change 12</p></section>
    <label for="filter">Filter</label><select id="filter"><option>Everything</option></select>
  </main>`)
  await page.addScriptTag({content:src.slice(src.indexOf('function observations()'),src.indexOf('let expectedHost'))})
  const result=await page.evaluate(()=>({areas:observations(),selects:[...document.querySelectorAll('select')].map(inspect)}))
  const rows=name=>result.areas.find(x=>x.name===name)?.rows ?? []
  const stock=rows('Inventory')
  check(stock.includes('Count 41')&&stock.includes('Reserved 37'),'dt/dd stay paired')
  check(stock.includes('Active 73')&&stock.includes('Balance €64.02'),'adjacent components retain numeric labels')
  check(stock.includes('Backlog 10'),'line break within a component')
  check(stock.includes('Sales 26'),'hidden and interactive descendants excluded')
  check(!stock.includes('Count 63')&&rows('Returns').includes('Count 63'),'sibling scopes stay separate')
  check(rows('Backoffice').includes('Quality 55%'),'named region')
  check(rows('Adjustments').includes('Change 12'),'heading in wrapper')
  check(!/Volume|Restricted|999|fake|extra|Everything/.test(JSON.stringify(result.areas)),'no control values or hidden copy')
  check(result.selects.map(x=>x.name).join('|')==='Sort by|Filter','nested and linked label names')
  check(result.selects[0].options[1].value==='b'&&result.selects[0].options[1].label==='Cost','options retained separately')
 } finally {await chrome.close()}
})().catch(e=>{console.error(e);process.exitCode=1})

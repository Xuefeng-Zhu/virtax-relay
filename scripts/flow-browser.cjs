#!/usr/bin/env node
'use strict'
const http = require('http')
const fs = require('fs')
const path = require('path')
const crypto = require('crypto')
const readline = require('readline')
let ROOT, SHOTS
try {
  if (!process.argv[2] || !process.argv[3]) throw new Error('usage')
  ROOT = fs.realpathSync(path.resolve(process.argv[2]))
  SHOTS = path.resolve(process.argv[3])
  if (!fs.statSync(ROOT).isDirectory()) throw new Error('bad root')
} catch (e) {
  process.stderr.write('flow-browser: bad arguments\n')
  process.exit(2)
}
const { chromium } = require('../web/node_modules/playwright')
const TYPES = {
  '.html': 'text/html; charset=utf-8',
  '.js': 'text/javascript; charset=utf-8',
  '.css': 'text/css; charset=utf-8',
  '.txt': 'text/plain; charset=utf-8',
  '.woff2': 'font/woff2',
  '.ico': 'image/x-icon',
  '.svg': 'image/svg+xml',
  '.png': 'image/png',
  '.json': 'application/json; charset=utf-8',
}
const CSP =
  "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; font-src 'self' data:; media-src 'self'; connect-src 'self'; frame-src 'none'; worker-src 'none'; object-src 'none'; form-action 'none'; base-uri 'none'"
const SEL = 'a[href],button,input,select,textarea,[role="button"]'
const BLOCKED_TYPES = new Set(['file', 'hidden', 'password'])
const MAX_CONTROLS = 50,
  MAX_SEQ = 24,
  SETTLE_MS = 420
const cap = (s, n) => {
  s = String(s == null ? '' : s)
  return s.length > n ? s.slice(0, n) : s
}
function observations() {
  const MAXR = 50, MAXN = 240, MAXC = 16000;
  const R = [];
  let rows = 0, chars = 0, over = false;
  const clean = s => (s || '').replace(/\s+/g, ' ').trim();
  const SKIP = new Set(['INPUT', 'TEXTAREA', 'SELECT', 'OPTION', 'BUTTON', 'A', 'LABEL', 'SCRIPT', 'STYLE', 'NOSCRIPT', 'TEMPLATE']);
  const bad = e => {
    for (let n = e; n && n !== document.body; n = n.parentElement) {
      if (SKIP.has(n.tagName) || /^(button|textbox|combobox|listbox|option|checkbox|radio|switch|link|menuitem)$/.test(n.getAttribute("role")) || n.isContentEditable || n.hidden) return true;
      if (n.getAttribute('aria-hidden') === 'true') return true;
      const s = getComputedStyle(n);
      if (s.display === 'none' || s.visibility === 'hidden') return true;
      const r = n.getBoundingClientRect();
      if (s.opacity === '0' || (s.display !== 'contents' && !r.width && !r.height)) return true;
    }
    return false;
  };
  const add = (reg, text) => {
    const t = clean(text);
    if (!t || over) return;
    if (rows >= MAXN || chars + t.length > MAXC) { over = true; return; }
    reg.rows.push(t); rows++; chars += t.length;
  };
  const isHead = e => /^H[1-6]$/.test(e.tagName) || e.getAttribute('role') === 'heading';
  const headName = h => {
    for (const n of h.childNodes) if (n.nodeType === 3 && clean(n.textContent)) return clean(n.textContent);
    return clean(visibleText(h)) || 'Untitled';
  };
  function pair(el) {
    if (!/^(DIV|LI|P|TD)$/.test(el.tagName)) return '';
    const kids = [...el.children].filter(c => !bad(c));
    if (kids.length !== 2) return '';
    for (const n of el.childNodes)
      if (n.nodeType === 3 && n.nodeValue.trim()) return '';
    const texts = [];
    for (const k of kids) {
      if (isHead(k) || k.closest('a,button,input,select,textarea,form,[role=button]')) return '';
      if (k.children.length && ![...k.children].every(c =>
        /^(SPAN|STRONG|B|EM|I|SMALL|OUTPUT|LABEL)$/.test(c.tagName) && !c.children.length && !bad(c)))
        return '';
      const t = clean(visibleText(k));
      if (!t || t.length > 90) return '';
      texts.push(t);
    }
    const [label, amount] = texts;
    if (!/\p{L}/u.test(label)) return '';
    if (/[\d.,]?\s*[-+]?[$€£¥%]?\s*[\d.,]+%?$/.test(label) && /[-+]?[$€£¥]?\s*[\d]/.test(label)) return '';
    if (!/^[-+]?([$€£¥]\s?)?\d+([.,]\d{3})*([.,]\d+)?\s?(%|[€$£¥])?$/.test(amount)) return '';
    return label + ' ' + amount;
  }

  function nextRegion(el, reg) {
    const n = R.length;
    walk(el, reg);
    if (R.length !== n + 1) return reg;
    const tag = el.tagName;
    if (tag !== 'HEADER' && tag !== 'DIV') return reg;
    const kids = [...el.children].filter(c => !bad(c));
    if (!kids.length || kids.some(c => /^(DIV|SECTION|ARTICLE|FORM|UL|OL|TABLE)$/.test(c.tagName))) return reg;
    if (kids.some(c => c.closest('a,button,input,select,textarea,[role=button]'))) return reg;
    const head = kids.find(c => isHead(c));
    if (!head || kids.filter(c => isHead(c)).length !== 1) return reg;
    const rest = kids.filter(c => c !== head);
    if (rest.length > 1) return reg;
    if (rest.length === 1) {
      const r = rest[0];
      const ok = r.tagName === 'P' ||
        ((/^(SPAN|SMALL|OUTPUT)$/.test(r.tagName)) && !r.children.length &&
         clean(visibleText(r)).length <= 60);
      if (!ok) return reg;
    }
    return R.at(-1);
  }

  function namedRegion(el){
    const t=el.tagName.toLowerCase(),r=el.getAttribute('role');
    if(!/^(section|aside|article|nav)$/.test(t)&&r!=='region')return '';
    for(const c of el.children)if(isHead(c))return '';
    const lb=el.getAttribute('aria-labelledby');
    if(lb){
      const target=document.getElementById(lb);
      if(!target||bad(target))return '';
      const txt=visibleText(target);
      return txt?clean(txt):'';
    }
    const al=el.getAttribute('aria-label');
    return al?clean(al):'';
  }
  // Keep visible item titles in their parent list for scoped order checks.
  function orderedGroup(el) {
    if (bad(el) || !/^(SECTION|DIV)$/.test(el.tagName)) return false;
    const kids = [...el.children];
    if (kids.length !== 2 || kids.some(c => bad(c))) return false;
    if ([...el.childNodes].some(n => n.nodeType === 3 && clean(n.nodeValue))) return false;
    if (el.querySelector('[role="region"],section')) return false;
    const [head, list] = kids;
    if (!/^(HEADER|DIV)$/.test(head.tagName)) return false;
    const hk = [...head.children];
    if (hk.length !== 2 || hk.some(c => bad(c))) return false;
    if ([...head.childNodes].some(n => n.nodeType === 3 && clean(n.nodeValue))) return false;
    const [h, cnt] = hk;
    if (!/^H[1-5]$/.test(h.tagName) || h.children.length || h.getAttribute('role') === 'button') return false;
    if (!/^(SPAN|OUTPUT|SMALL)$/.test(cnt.tagName) || cnt.children.length) return false;
    const name = clean(visibleText(h)), num = clean(visibleText(cnt));
    if (!name || !/^\d+$/.test(num)) return false;
    if (!/^(DIV|UL|OL)$/.test(list.tagName)) return false;
    if (list.getAttribute('aria-label') || list.getAttribute('aria-labelledby') || list.getAttribute('role') === 'region') return false;
    if ([...list.childNodes].some(n => n.nodeType === 3 && clean(n.nodeValue))) return false;
    const items = [...list.children];
    if (items.length < 1 || items.length > 24 || items.some(c => bad(c))) return false;
    const titles = [];
    let bottom = -Infinity;
    for (const it of items) {
      if (!/^(DIV|ARTICLE|LI)$/.test(it.tagName)) return false;
      const hs = [...it.children].filter(c => !bad(c) && /^H[1-6]$/.test(c.tagName));
      if (hs.length !== 1 || hs[0].children.length || hs[0].getAttribute('role') === 'button') return false;
      if (it.querySelectorAll('h1,h2,h3,h4,h5,h6').length !== 1) return false;
      const pn = parseInt(h.tagName.slice(1), 10), cn = parseInt(hs[0].tagName.slice(1), 10);
      if (cn !== pn + 1) return false;
      const kids = Array.from(it.children).filter(k => !bad(k));
      if (kids[0] !== hs[0]) return false;
      if (it.hasAttribute('aria-label') || it.hasAttribute('aria-labelledby')) return false;
      if (it.querySelector('[role="heading"], [role="region"]')) return false;
      for (const n of it.childNodes) {
        if (n.nodeType === 3 && clean(n.textContent)) return false;
      }
      const t = clean(visibleText(hs[0]));
      if (!t || t === name || titles.includes(t)) return false;
      const r = hs[0].getBoundingClientRect();
      if (r.height <= 0 || r.top < bottom) return false;
      bottom = r.bottom;
      titles.push(t);
    }
    const hr = h.getBoundingClientRect(), lr = list.getBoundingClientRect();
    if (hr.height <= 0 || lr.height <= 0 || hr.bottom > lr.top) return false;
    if (R.length >= MAXR) { over = true; return true; }
    const reg = { name, rows: [] };
    add(reg, name + ' ' + num);
    for (const t of titles) add(reg, t);
    R.push(reg);
    walk(list, reg);
    return true;
  }

  function enterRegion(el,reg){
    if (orderedGroup(el)) return reg;
    const name=namedRegion(el);
    if(!name)return nextRegion(el,reg);
    if(R.length>=MAXR){over=true;return reg;}
    const nr={name,rows:[]};
    R.push(nr);
    walk(el,nr);
    return reg;
  }

  function visibleText(el) {
    let out = "";
    for (const child of el.childNodes) {
      if (child.nodeType === 3) {
        out += " " + child.nodeValue;
      } else if (child.nodeType === 1 && !bad(child)) {
        out += " " + visibleText(child);
      }
    }
    return clean(out);
  }
  const walk = (el, reg) => {
    const kids = [...el.children];
    for (let i = 0; i < kids.length; i++) {
      if (over) return;
      const c = kids[i];
      if (bad(c)) continue;
      if (isHead(c)) {
        if (R.length >= MAXR) { over = true; return; }
        reg = { name: headName(c), rows: [] };
        R.push(reg);
        add(reg, visibleText(c));
        continue;
      }
      const t = c.tagName;
      const joined = pair(c);
      if (joined) { add(reg, joined); continue; }
      if (t === 'P') { add(reg, visibleText(c)); continue; }
      if (t === "TR") {
        const cells = [];
        for (const cell of c.children) {
          const t = cell.tagName;
          if ((t === "TH" || t === "TD") && !bad(cell)) {
            cells.push(clean(visibleText(cell)));
          }
        }
        if (cells.length) add(reg, cells.join(" | "));
        continue;
      }
      if (t === 'DT') {
        const nx = c.nextElementSibling;
        if (nx && nx.tagName === 'DD' && !bad(nx)) { add(reg, clean(visibleText(c)) + ' ' + clean(visibleText(nx))); i++; }
        else add(reg, visibleText(c));
        continue;
      }
      if (t === 'SPAN') {
        const sibs = [...el.children];
        if (sibs.length <= 4 && sibs.every(x => x.tagName === 'SPAN' && !bad(x))) {
          const txt = clean(visibleText(el));
          if (txt && txt.length <= 200) { add(reg, txt); break; }
        }
      }
      if (!c.children.length) { add(reg, visibleText(c)); continue; }
      reg = enterRegion(c, reg);
    }
  };
  const page = { name: 'Page', rows: [] };
  R.push(page);
  walk(document.body, page);
  if (over) return [];
  const out = R.filter(r => r.rows.length);
  return out.length ? out : [page];
}

function inspect(node) {
  function labelText(n) {
      const clone = n.cloneNode(true);
      clone.querySelectorAll('input, select, textarea, option, button').forEach(c => c.remove());
      clone.querySelectorAll('[hidden], [aria-hidden="true"]').forEach(c => c.remove());
      return clone.textContent;
  }

  function fallbackName(node) {
    if (!node) return '';
    var tag = (node.tagName || '').toLowerCase();
    if (tag === 'select') return '';
    var ph = node.getAttribute ? node.getAttribute('placeholder') : null;
    return ph || node.title || node.innerText || node.textContent || node.value || '';
  }
  const cap = (s, n) => {
    s = String(s == null ? '' : s)
    return s.length > n ? s.slice(0, n) : s
  }
  const clean = (s, n) =>
    cap(
      String(s || '')
        .replace(/\s+/g, ' ')
        .trim(),
      n || 120,
    )
  const tag = node.tagName.toLowerCase()
  const type = (node.getAttribute('type') || (tag === 'input' ? 'text' : '')).toLowerCase()
  let name = clean(node.getAttribute('aria-label'))
  const lb = node.getAttribute('aria-labelledby')
  if (!name && lb)
    name = clean(
      lb
        .split(/\s+/)
        .map((id) => {
          const e = document.getElementById(id)
          return e ? labelText(e) : ''
        })
        .join(' '),
    )
  if (!name && node.id) {
    const l = Array.from(document.querySelectorAll('label')).find((x) => x.htmlFor === node.id)
    if (l) name = clean(labelText(l))
  }
  if (!name) {
    const w = node.closest('label')
    if (w) name = clean(labelText(w))
  }
  if (!name)
    name = clean(fallbackName(node))
  const p = node.parentElement
  const kind = tag === 'input' ? type || 'text' : tag
  const value = cap(
    tag === 'select'
      ? node.value
      : 'value' in node
        ? node.value
        : node.innerText || node.textContent,
    200,
  )
  const checked = type === 'checkbox' || type === 'radio' ? !!node.checked : null
  const disabled = !!node.disabled || node.getAttribute('aria-disabled') === 'true'
  const options =
    tag === 'select'
      ? Array.from(node.options)
          .slice(0, 50)
          .map((o) => ({ value: cap(o.value, 100), label: cap(o.text, 100) }))
      : null
  const href = tag === 'a' ? cap(node.getAttribute('href') || '', 300) : null
  return {
    tag,
    type,
    kind: cap(kind, 40),
    name: cap(name, 160),
    context: tag === 'select' ? name : p ? clean(p.innerText || p.textContent, 160) : '',
    value,
    checked,
    disabled,
    options,
    href,
  }
}
let expectedHost = ''
function reply(res, code, body, type) {
  res.writeHead(code, {
    'Content-Security-Policy': CSP,
    'X-Content-Type-Options': 'nosniff',
    'Content-Type': type || 'text/plain; charset=utf-8',
  })
  res.end(body)
}
function serve(req, res) {
  try {
    if (req.method !== 'GET') return reply(res, 405, 'method not allowed')
    if (req.headers.host !== expectedHost) return reply(res, 403, 'bad host')
    let pathname, real, st
    try {
      pathname = decodeURIComponent(new URL(req.url, 'http://' + expectedHost).pathname)
    } catch (e) {
      return reply(res, 400, 'bad url')
    }
    if (pathname.indexOf('\0') !== -1) return reply(res, 403, 'bad path')
    const rel = path.normalize(pathname).replace(/^[/\\]+/, '')
    if (rel.split(/[/\\]/).indexOf('..') !== -1) return reply(res, 403, 'traversal')
    try {
      real = fs.realpathSync(path.join(ROOT, rel))
    } catch (e) {
      return reply(res, 404, 'not found')
    }
    if (real !== ROOT && !real.startsWith(ROOT + path.sep)) return reply(res, 403, 'outside root')
    st = fs.statSync(real)
    if (st.isDirectory()) {
      try {
        real = fs.realpathSync(path.join(real, 'index.html'))
        st = fs.statSync(real)
      } catch (e) {
        return reply(res, 404, 'not found')
      }
      if (!real.startsWith(ROOT + path.sep)) return reply(res, 403, 'outside root')
    }
    if (!st.isFile()) return reply(res, 404, 'not found')
    const type = TYPES[path.extname(real).toLowerCase()]
    if (!type) return reply(res, 403, 'type not allowed')
    res.writeHead(200, {
      'Content-Security-Policy': CSP,
      'X-Content-Type-Options': 'nosniff',
      'Content-Type': type,
      'Content-Length': st.size,
    })
    fs.createReadStream(real).pipe(res)
  } catch (e) {
    try {
      reply(res, 500, 'error')
    } catch (e2) {}
  }
}
async function main() {
  fs.mkdirSync(SHOTS, { recursive: true })
  const server = http.createServer(serve)
  let browser = null
  try {
    await new Promise((res, rej) => {
      server.once('error', rej)
      server.listen(0, '127.0.0.1', res)
    })
    expectedHost = '127.0.0.1:' + server.address().port
    const origin = 'http://' + expectedHost
    browser = await chromium.launch({
      channel: 'chrome',
      args: [
        '--disable-background-networking',
        '--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1',
      ],
    })
    const context = await browser.newContext({
      viewport: { width: 1280, height: 860 },
      serviceWorkers: 'block',
      acceptDownloads: false,
      permissions: [],
    })
    const page = await context.newPage()
    const errors = []
    const pushErr = (s) => {
      if (errors.length < 20) errors.push(cap(s, 300))
    }
    page.on('pageerror', (e) => pushErr('pageerror: ' + (e && e.message ? e.message : String(e))))
    page.on('dialog', (d) => {
      d.dismiss().catch(() => {})
    })
    context.on('page', (p) => {
      if (p !== page) {
        pushErr('popup: ' + cap(p.url(), 200))
        p.close().catch(() => {})
      }
    })
    await context.route('**/*', (route) => {
      const req = route.request(),
        url = req.url()
      if (url.startsWith('data:') || url.startsWith('about:')) return route.continue()
      if (req.method() === 'GET' && url.startsWith(origin + '/')) return route.continue()
      pushErr(
        (url.startsWith(origin + '/') ? 'blocked-method: ' : 'external: ') +
          req.method() +
          ' ' +
          cap(url, 200),
      )
      return route.abort()
    })
    let seq = 0
    const relPath = () => new URL(page.url()).pathname
    const sameOriginHref = (href) => {
      try {
        const u = new URL(href, origin + '/')
        return (u.protocol === 'http:' || u.protocol === 'https:') && u.host === expectedHost
      } catch (e) {
        return false
      }
    }
    async function enumerate() {
      const loc = page.locator(SEL)
      const limit = Math.min(await loc.count(), 300)
      const out = []
      for (let i = 0; i < limit && out.length < MAX_CONTROLS; i++) {
        const el = loc.nth(i)
        let d = null
        try {
          if (!(await el.isVisible())) continue
          d = await el.evaluate(inspect)
        } catch (e) {
          continue
        }
        if (!d) continue
        if (d.tag === 'input' && BLOCKED_TYPES.has(d.type)) continue
        if (d.tag === 'a' && !sameOriginHref(d.href)) continue
        out.push({
          id: i,
          kind: d.kind,
          name: d.name,
          context: d.context,
          value: d.value,
          checked: d.checked,
          disabled: d.disabled,
          options: d.options,
        })
      }
      return out
    }
    let lastControls = []
    let allowed = new Set()
    async function emit(action) {
      const controls = await enumerate()
      lastControls = controls
      allowed = new Set(controls.map((c) => c.id))
      let text = ''
      text = await page.evaluate(() => document.body.innerText)
      if (!text.trim() || text.length > 3500) throw Error('Page text outside observation bounds')
      const areas = await page.evaluate(observations);
      const text_sha256 = crypto.createHash('sha256').update(JSON.stringify([text, areas]), 'utf8').digest('hex');
      const png = await page.screenshot({ type: 'png' })
      const currentText = await page.evaluate(() => document.body.innerText);
      if (currentText !== text) {
        throw new Error('document.body.innerText changed after screenshot');
      }
      fs.writeFileSync(path.join(SHOTS, seq + '.png'), png)
      const frame = {
        seq,
        action,
        path: relPath(),
        text,
        controls,
        areas,
        text_sha256,
        errors: errors.splice(0, errors.length),
        sha256: crypto.createHash('sha256').update(png).digest('hex'),
      }
      process.stdout.write(JSON.stringify(frame) + '\n')
      seq++
    }
    async function act(a) {
      if (a.op === 'reload') {
        await page.reload({ waitUntil: 'domcontentloaded', timeout: 20000 })
        return
      }
      if (!Number.isInteger(a.id) || !allowed.has(a.id)) throw new Error('invalid id')
      const entry = lastControls.find((c) => c.id === a.id)
      if (!entry) throw new Error('no enumerated control for id ' + a.id)
      if (lastControls.filter((c) => c.id === a.id).length !== 1)
        throw new Error('ambiguous control id ' + a.id)
      const locator = page.locator(SEL).nth(a.id)
      if ((await locator.count()) !== 1) throw new Error('expected a unique element for id ' + a.id)
      const loc = await locator.elementHandle()
      if (!loc) throw new Error('missing element handle for id ' + a.id)
      if (!(await loc.evaluate((n) => n.isConnected)))
        throw new Error('element for id ' + a.id + ' is not connected')
      if (!(await loc.isVisible())) throw new Error('element for id ' + a.id + ' is not visible')
      const d = await loc.evaluate(inspect)
      const same = (x, y) => x === y || (x == null && y == null)
      if (
        !same(d.kind, entry.kind) ||
        !same(d.name, entry.name) ||
        !same(d.context, entry.context) ||
        !same(d.checked, entry.checked) ||
        !same(d.disabled, entry.disabled) ||
        !same(d.value, entry.value)
      ) {
        throw new Error('control ' + a.id + ' changed since enumeration')
      }
      if (d.tag === 'input' && BLOCKED_TYPES.has(d.type)) throw new Error('blocked input type')
      if (d.tag === 'a' && !sameOriginHref(d.href)) throw new Error('cross-origin link blocked')
      if (d.disabled) throw new Error('control disabled')
      if (
        !(await loc.isVisible().catch(() => false)) ||
        !(await loc.isEnabled().catch(() => false))
      )
        throw new Error('control not actionable')
      const timeout = 5000
      if (a.op === 'click') await loc.click({ timeout })
      else if (a.op === 'fill') await loc.fill(a.value, { timeout })
      else if (a.op === 'select') await loc.selectOption(a.value, { timeout })
      else if (a.op === 'enter') await loc.press('Enter', { timeout })
      else throw new Error('unknown op')
    }
    await page.goto(origin + '/', { waitUntil: 'domcontentloaded', timeout: 30000 })
    await page.waitForTimeout(SETTLE_MS)
    await emit({ op: 'start' })
    const rl = readline.createInterface({ input: process.stdin, terminal: false })
    for await (const line of rl) {
      const t = line.trim()
      if (!t) continue
      let a
      try {
        a = JSON.parse(t)
      } catch (e) {
        throw new Error('invalid action json')
      }
      if (!a || typeof a !== 'object' || typeof a.op !== 'string') throw new Error('invalid action')
      if (a.op === 'stop' || seq > MAX_SEQ) break
      await act(a)
      await page.waitForTimeout(SETTLE_MS)
      await emit(a)
    }
  } finally {
    if (browser) await browser.close().catch(() => {})
    try {
      if (server.closeAllConnections) server.closeAllConnections()
    } catch (e) {}
    await new Promise((res) => server.close(() => res()))
  }
}
main().then(
  () => process.exit(0),
  () => {
    try {
      process.stderr.write('flow-browser: fatal\n')
    } catch (e) {}
    process.exit(1)
  },
)

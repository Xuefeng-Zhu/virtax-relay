#!/usr/bin/env node
'use strict';

const { chromium } = require('../web/node_modules/playwright');

const ALLOWED_ATTRS = ['required', 'min', 'max', 'minlength', 'maxlength', 'type', 'name', 'id'];
const ISSUE_FLAGS = [
  'valueMissing', 'typeMismatch', 'patternMismatch', 'tooLong', 'tooShort',
  'rangeUnderflow', 'rangeOverflow', 'stepMismatch', 'badInput', 'customError',
];
const ACTIONS = new Set(['type', 'replace', 'clear', 'paste']);
const INPUT_RE = /^(?:-?\d+|[A-Za-z ]*)$/;
const KINDS = new Set(['text', 'textarea', 'search', 'tel', 'number']);
const SELECT_ALL = process.platform === 'darwin' ? 'Meta+a' : 'Control+a';

const PAGE_HTML = `<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; form-action 'none'; base-uri 'none'">
<title>Field preview</title>
<style>
  html,body{margin:0;padding:0;background:#ffffff;}
  body{font:14px/1.45 -apple-system,'Segoe UI',Roboto,Helvetica,Arial,sans-serif;color:#1c1c1e;display:flex;justify-content:center;padding:24px;}
  #mini{width:500px;box-sizing:border-box;background:#ffffff;border:1px solid #e4e4e7;border-radius:10px;padding:20px 22px;}
  #caption{font-size:12px;letter-spacing:.08em;text-transform:uppercase;color:#6b6b70;margin:0 0 14px;}
  label{display:block;font-weight:600;margin:0 0 6px;}
  input,textarea{box-sizing:border-box;width:100%;padding:8px 10px;border:1px solid #c9c9cf;border-radius:6px;font:inherit;color:inherit;background:#ffffff;}
  textarea{min-height:72px;resize:vertical;}
  input:focus,textarea:focus{outline:2px solid #e8830c;outline-offset:1px;border-color:#e8830c;}
  #divider{height:1px;background:#e4e4e7;margin:16px 0;}
  #check{appearance:none;border:1px solid #1c1c1e;background:#1c1c1e;color:#ffffff;border-radius:6px;padding:8px 14px;font:inherit;font-weight:600;cursor:pointer;}
  #check:focus{outline:2px solid #e8830c;outline-offset:2px;}
  #status{margin:12px 0 0;padding:8px 10px;border-radius:6px;font-weight:600;display:none;}
  #status.ok{display:block;background:#e7f6ec;color:#146c2e;border:1px solid #bfe6cb;}
  #status.bad{display:block;background:#fdecec;color:#9b1c1c;border:1px solid #f5c6c6;}
  #preview{margin:10px 0 0;padding:8px 10px;border:1px dashed #c9c9cf;border-radius:6px;background:#fafafa;font:12px/1.5 ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;white-space:pre-wrap;display:none;}
  #preview.on{display:block;}
</style>
</head>
<body>
<main id="mini">
  <p id="caption">Offline field preview</p>
  <form id="f" novalidate>
    <div id="mount"></div>
    <div id="divider"></div>
    <button id="check" type="button">Check entry</button>
    <p id="status" role="status" aria-live="polite"></p>
    <pre id="preview" aria-label="Form data preview"></pre>
  </form>
</main>
</body>
</html>`;

function buildForm(cfg) {
  const tpl = document.createElement('template');
  tpl.innerHTML = cfg.tag + (cfg.kind === 'textarea' ? '</textarea>' : '');
  if (tpl.content.children.length !== 1) throw new Error('tag-structure');
  const src = tpl.content.firstElementChild;
  const expectedTag = cfg.kind === 'textarea' ? 'TEXTAREA' : 'INPUT';
  if (!src || src.tagName !== expectedTag) throw new Error('kind-mismatch');

  const el = document.createElement(cfg.kind === 'textarea' ? 'textarea' : 'input');
  const attrs = {};
  for (const name of cfg.allowed) {
    if (src.hasAttribute(name)) {
      const v = src.getAttribute(name);
      el.setAttribute(name, v);
      attrs[name] = (name === 'required' && v === '') ? 'required' : v;
    }
  }
  if (el.tagName === 'INPUT') {
    const t = (el.getAttribute('type') || 'text').toLowerCase();
    if (t !== cfg.kind) throw new Error('type-mismatch');
  }
  const hadName = el.hasAttribute('name') && el.getAttribute('name') !== '';
  if (!hadName) el.setAttribute('name', 'preview_value');
  if (!el.id) el.id = 'preview_field';
  const key = el.getAttribute('name');

  const labelEl = document.createElement('label');
  labelEl.setAttribute('for', el.id);
  labelEl.textContent = cfg.label;
  const mount = document.getElementById('mount');
  mount.appendChild(labelEl);
  mount.appendChild(el);

  const form = document.getElementById('f');
  form.addEventListener('submit', (e) => e.preventDefault());
  const status = document.getElementById('status');
  const preview = document.getElementById('preview');
  document.getElementById('check').addEventListener('click', () => {
    const valid = el.checkValidity();
    let issue = '';
    if (!valid) {
      for (const flag of cfg.flags) {
        if (el.validity[flag]) { issue = flag; break; }
      }
    }
    const fd = new FormData(form);
    const submitted = valid ? fd.get(key) : null;
    status.className = valid ? 'ok' : 'bad';
    status.textContent = valid ? 'Entry accepted.' : 'Entry rejected: ' + (issue || 'invalid');
    if (valid) {
      preview.className = 'on';
      preview.textContent = Array.from(fd.entries())
        .map(([k, v]) => k + ' = ' + String(v)).join('\n');
    } else {
      preview.className = '';
      preview.textContent = '';
    }
    window.__result = {
      value: el.value,
      valid: valid,
      submitted: valid ? String(submitted) : null,
      issue: issue,
    };
  });

  return { key: key, attrs: attrs, fallback: !hadName, required: el.required === true };
}

function readStdin() {
  return new Promise((resolve, reject) => {
    let data = '';
    process.stdin.setEncoding('utf8');
    process.stdin.on('data', (c) => { data += c; });
    process.stdin.on('end', () => resolve(data));
    process.stdin.on('error', reject);
  });
}

function validatePayload(p) {
  if (!p || typeof p !== 'object') throw new Error('payload');
  const f = p.field;
  if (!f || typeof f !== 'object') throw new Error('field');
  if (!KINDS.has(f.kind)) throw new Error('kind');
  if (typeof f.tag !== 'string' || f.tag.length === 0) throw new Error('tag');
  if (typeof f.label !== 'string') throw new Error('label');
  if (f.name != null && typeof f.name !== 'string') throw new Error('name');
  if (!Array.isArray(p.cases) || p.cases.length < 1 || p.cases.length > 8) throw new Error('cases');
  for (const c of p.cases) {
    if (!c || typeof c.input !== 'string') throw new Error('case-input');
    if (c.input.length > 54 || !INPUT_RE.test(c.input)) throw new Error('case-input');
    if (!ACTIONS.has(c.action)) throw new Error('case-action');
    if (c.action === 'clear' && c.input !== '') throw new Error('case-clear');
  }
  return p;
}

function seedFor(field) {
  const attrs = (field && typeof field.attrs === 'object' && field.attrs) || {};
  if (field.kind === 'number') {
    const min = Number(attrs.min);
    if (Number.isFinite(min) && min > 1) return String(min);
    return '1';
  }
  const minlength = parseInt(attrs.minlength, 10);
  const n = Number.isFinite(minlength) && minlength > 2 ? Math.min(minlength, 8) : 2;
  return 'a'.repeat(n);
}

async function runCase(browser, field, c) {
  const context = await browser.newContext({
    viewport: { width: 560, height: 640 },
    acceptDownloads: false,
  });
  await context.route('**/*', (route) => route.abort());
  const page = await context.newPage();
  try {
    await page.setContent(PAGE_HTML);
    const built = await page.evaluate(buildForm, {
      tag: field.tag,
      kind: field.kind,
      label: field.label,
      allowed: ALLOWED_ATTRS,
      flags: ISSUE_FLAGS,
    });
    const control = {
      kind: field.kind,
      label: field.label,
      required: built.required,
      key: built.key,
      attrs: built.attrs,
    };
    if (built.fallback) control.keyFallback = true;

    const target = page.locator('#mount input, #mount textarea').first();
    await target.click();
    if (c.action === 'type') {
      if (c.input) await page.keyboard.type(c.input, { delay: 18 });
    } else if (c.action === 'replace') {
      await page.keyboard.type(seedFor(field), { delay: 18 });
      await page.keyboard.press(SELECT_ALL);
      if (c.input) await page.keyboard.type(c.input, { delay: 18 });
      else await page.keyboard.press('Backspace');
    } else if (c.action === 'clear') {
      await page.keyboard.press(SELECT_ALL);
      await page.keyboard.press('Backspace');
    } else if (c.action === 'paste') {
      if (c.input) await page.keyboard.insertText(c.input);
    }
    await page.keyboard.press('Tab');
    await page.click('#check');

    const result = await page.evaluate(() => window.__result || null);
    if (!result) throw new Error('no-result');
    const png = await page.locator('#mini').screenshot({ type: 'png' });
    const row = {
      input: c.input,
      action: c.action,
      value: result.value,
      valid: result.valid,
      submitted: result.submitted,
      issue: result.issue,
      shot: png.toString('base64'),
    };
    return { control: control, row: row };
  } finally {
    await context.close().catch(() => {});
  }
}

async function main() {
  let browser = null;
  try {
    const raw = await readStdin();
    const payload = validatePayload(JSON.parse(raw));
    browser = await chromium.launch({ channel: 'chrome', headless: true });
    const rows = [];
    let control = null;
    for (const c of payload.cases) {
      const r = await runCase(browser, payload.field, c);
      if (!control) control = r.control;
      rows.push(r.row);
    }
    process.stdout.write(JSON.stringify({ control: control, rows: rows }) + '\n');
    await browser.close().catch(() => {});
  } catch (e) {
    if (browser) await browser.close().catch(() => {});
    process.stderr.write('journey-browser: error\n');
    process.exit(1);
  }
}

main();

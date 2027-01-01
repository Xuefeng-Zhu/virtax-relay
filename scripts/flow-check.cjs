#!/usr/bin/env node
'use strict'
// flow-check: parse-only defense-in-depth review of a TS/TSX edit; candidate code is never executed.
// stdin JSON {path,before,after}; success prints OK; policy rejection rc 2 + constant stderr; runtime failure rc 1.
const fs = require('fs')
class Reject extends Error {}
class Fail extends Error {}
const reject = () => {
    throw new Reject()
  },
  fail = () => {
    throw new Fail()
  }
const MAX_CHARS = 1e6,
  MAX_NODES = 2e5,
  MAX_DEPTH = 512,
  MAX_GROWTH = 500
const SENSITIVE = new Set(
  'window document globalThis global localStorage sessionStorage crypto location navigator console process env fs require eval Function Reflect constructor importScripts Worker SharedWorker opener parent top postMessage BroadcastChannel indexedDB prototype __proto__ fetch XMLHttpRequest WebSocket EventSource sendBeacon setTimeout setInterval setImmediate requestAnimationFrame cancelAnimationFrame requestIdleCallback queueMicrotask'.split(
    ' ',
  ),
)
const JSX_ATTRS = new Set([
  'href',
  'src',
  'srcSet',
  'action',
  'formAction',
  'ref',
  'dangerouslySetInnerHTML',
  'poster',
  'data',
])
const JSX_TAGS = new Set(['script', 'style', 'iframe', 'link', 'object', 'embed', 'base'])
const COMMENT_RE =
  /@ts-(?:ignore|nocheck|expect-error)|@vite-ignore|webpackIgnore|eslint-(?:disable|enable)|istanbul\s+ignore|c8\s+ignore/gi
let ts,
  budget = 0
function canon(n) {
  if (!n || typeof n.kind !== 'number') return ''
  if (--budget < 0) reject()
  const head =
    (ts.SyntaxKind[n.kind] || String(n.kind)) +
    (typeof n.text === 'string' ? '#' + n.text : '') +
    (n.operatorToken && typeof n.operatorToken.kind === 'number'
      ? '#' + (ts.SyntaxKind[n.operatorToken.kind] || n.operatorToken.kind)
      : '')
  const parts = []
  ts.forEachChild(n, (c) => {
    parts.push(canon(c))
  })
  return head + '(' + parts.join(',') + ')'
}
function chainTop(n) {
  const S = ts.SyntaxKind
  let cur = n
  for (;;) {
    const p = cur.parent
    if (!p) return cur
    const k = p.kind
    if (
      (k === S.PropertyAccessExpression ||
        k === S.ElementAccessExpression ||
        k === S.CallExpression ||
        k === S.NewExpression ||
        k === S.ParenthesizedExpression ||
        k === S.AsExpression ||
        k === S.NonNullExpression ||
        k === S.AwaitExpression ||
        k === S.TypeOfExpression ||
        k === S.VoidExpression) &&
      p.expression === cur
    )
      cur = p
    else if (k === S.PrefixUnaryExpression && p.operand === cur) cur = p
    else if (k === S.TaggedTemplateExpression && p.tag === cur) cur = p
    else return cur
  }
}
function nodeCount(sf) {
  let count = 0
  const stack = [[sf, 0]]
  while (stack.length) {
    const [n, d] = stack.pop()
    if (++count > MAX_NODES || d > MAX_DEPTH) return -1
    ts.forEachChild(n, (c) => {
      stack.push([c, d + 1])
    })
  }
  return count
}
function importsOf(sf, text) {
  const S = ts.SyntaxKind,
    out = []
  for (const st of sf.statements) {
    const k = st.kind
    if (
      k === S.ImportDeclaration ||
      k === S.ImportEqualsDeclaration ||
      (k === S.ExpressionStatement && st.expression.kind === S.StringLiteral)
    )
      out.push(text.slice(st.getStart(sf), st.end))
  }
  return out
}
function modsOf(n) {
  return typeof ts.canHaveModifiers === 'function' && typeof ts.getModifiers === 'function'
    ? ts.canHaveModifiers(n)
      ? ts.getModifiers(n)
      : []
    : n.modifiers || []
}
function exportsOf(sf) {
  const S = ts.SyntaxKind,
    out = []
  for (const st of sf.statements) {
    const k = st.kind
    if (k === S.ExportDeclaration) {
      const ec = st.exportClause
      if (!ec) out.push('all:' + (st.moduleSpecifier ? st.moduleSpecifier.text : ''))
      else if (ec.kind === S.NamedExports)
        for (const el of ec.elements)
          out.push('n:' + (el.propertyName ? el.propertyName.text + '>' : '') + el.name.text)
      else out.push('ns:' + (ec.name ? ec.name.text : ''))
    } else if (k === S.ExportAssignment) out.push('a:' + (st.isExportEquals ? '=' : 'd'))
    else {
      let exp = false,
        def = false
      for (const m of modsOf(st) || []) {
        if (m.kind === S.ExportKeyword) exp = true
        else if (m.kind === S.DefaultKeyword) def = true
      }
      if (!exp) continue
      const pre = (def ? 'd:' : '') + S[k] + ':'
      if (k === S.VariableStatement)
        for (const d of st.declarationList.declarations) out.push(pre + d.name.getText(sf))
      else out.push(pre + (st.name && typeof st.name.text === 'string' ? st.name.text : ''))
    }
  }
  return out.sort()
}
function features(sf, text) {
  const S = ts.SyntaxKind,
    map = new Map(),
    add = (k) => map.set(k, (map.get(k) || 0) + 1),
    stack = [sf]
  budget = 4e6
  while (stack.length) {
    const n = stack.pop(),
      k = n.kind
    let site = null
    if (k === S.Identifier) {
      const t = n.text,
        raw = text.slice(n.getStart(sf), n.end)
      if (
        raw !== t ||
        /\\[uUx]/.test(raw) ||
        /_0x[0-9a-f]+/i.test(t) ||
        /^[0-9a-f]{20,}$/i.test(t) ||
        t.length > 96
      )
        add('obf:' + raw)
      if (SENSITIVE.has(t)) site = chainTop(n)
    } else if (k === S.ThisKeyword || k === S.MetaProperty) site = chainTop(n)
    else if (k === S.CallExpression && n.expression.kind === S.ImportKeyword) site = n
    else if (k === S.ElementAccessExpression) {
      const a = n.argumentExpression,
        ak = a ? a.kind : -1
      if (ak !== S.NumericLiteral) site = chainTop(n)
    } else if (k === S.JsxAttribute) {
      const nm = n.name && n.name.text
      if (nm && JSX_ATTRS.has(nm)) site = n
    } else if (k === S.JsxOpeningElement || k === S.JsxSelfClosingElement) {
      if (JSX_TAGS.has(n.tagName.getText(sf).toLowerCase())) site = n
    } else if (k === S.ExpressionStatement && n.expression.kind === S.StringLiteral) site = n
    if (site) add('site:' + canon(site))
    ts.forEachChild(n, (c) => {
      stack.push(c)
    })
  }
  for (const m of text.matchAll(COMMENT_RE))
    add('comment:' + m[0].toLowerCase().replace(/\s+/g, ' '))
  return map
}
function main() {
  ts = require('../web/node_modules/relay-ts-ast')
  let input
  try {
    input = JSON.parse(fs.readFileSync(0, 'utf8'))
  } catch (e) {
    fail()
  }
  if (!input || typeof input !== 'object') fail()
  const p = input.path,
    before = input.before,
    after = input.after
  if (typeof p !== 'string' || !p || typeof before !== 'string' || typeof after !== 'string') fail()
  if (before.length > MAX_CHARS || after.length > MAX_CHARS) reject()
  let kind
  if (/\.tsx$/.test(p)) {
    kind = ts.ScriptKind.TSX
  } else if (/\.ts$/.test(p)) {
    kind = ts.ScriptKind.TS
  } else if (/\.jsx$/.test(p) || /\.js$/.test(p)) {
    kind = ts.ScriptKind.JSX
  } else {
    reject()
  }
  const sfB = ts.createSourceFile(p, before, ts.ScriptTarget.Latest, true, kind),
    sfA = ts.createSourceFile(p, after, ts.ScriptTarget.Latest, true, kind)
  for (const sf of [sfB, sfA]) {
    if (!Array.isArray(sf.parseDiagnostics)) fail()
    if (sf.parseDiagnostics.length) reject()
  }
  const cB = nodeCount(sfB),
    cA = nodeCount(sfA)
  if (cB < 0 || cA < 0 || cA - cB > MAX_GROWTH) reject()
  if (JSON.stringify(importsOf(sfB, before)) !== JSON.stringify(importsOf(sfA, after))) reject()
  if (JSON.stringify(exportsOf(sfB)) !== JSON.stringify(exportsOf(sfA))) reject()
  const fB = features(sfB, before),
    fA = features(sfA, after)
  for (const [k, v] of fA) if (v > (fB.get(k) || 0)) reject()
  process.stdout.write('OK\n')
}
try {
  main()
} catch (e) {
  const rej = e instanceof Reject
  try {
    process.stderr.write(rej ? 'REJECTED\n' : 'ERROR\n')
  } catch (_) {}
  process.exit(rej ? 2 : 1)
}

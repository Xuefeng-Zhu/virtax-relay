'use strict';
const ts=require('../web/node_modules/relay-ts-ast')

const PREFIX = 'function feedback(current:number, quantity:number, maximum:number):string {\n';
const SUFFIX = '\n}';
const MAX_BODY = 560;
const MAX_DEPTH = 12;
const MAX_NODES = 120;
const INPUTS = new Set(['current', 'quantity', 'maximum']);
const RESERVED = new Set(['undefined', 'NaN', 'Infinity', 'eval', 'arguments', 'this', 'null', 'true', 'false', 'feedback', 'require', 'process', 'console', 'module', 'exports', 'global', 'globalThis']);
const CMP_OPS = new Set([
  ts.SyntaxKind.GreaterThanToken,
  ts.SyntaxKind.GreaterThanEqualsToken,
  ts.SyntaxKind.LessThanToken,
  ts.SyntaxKind.LessThanEqualsToken,
  ts.SyntaxKind.EqualsEqualsEqualsToken,
]);
const PLAIN_INT = /^(0|[1-9][0-9]*)$/;
const BIND_NAME = /^[A-Za-z_][A-Za-z0-9_]*$/;
const MSG_TEXT = /^[A-Za-z0-9 .,!?:;'\-()]*$/;

let SRC = '';
let SF = null;

function fail(msg) {
  throw new Error('shop-guard: ' + msg);
}

function raw(node) {
  return SRC.slice(node.getStart(SF), node.end);
}

function checkNumericExpr(node, bound) {
  if (ts.isNumericLiteral(node)) {
    const text = raw(node);
    if (!PLAIN_INT.test(text)) fail('literal must be a plain nonnegative integer');
    if (Number(text) > 100) fail('literal out of range 0..100');
    return;
  }
  if (ts.isIdentifier(node)) {
    if (!INPUTS.has(node.text) && !bound.has(node.text)) fail('identifier not allowed: ' + node.text);
    return;
  }
  if (ts.isBinaryExpression(node)) {
    const op = node.operatorToken.kind;
    if (op !== ts.SyntaxKind.PlusToken && op !== ts.SyntaxKind.MinusToken) fail('only + and - are allowed');
    checkNumericExpr(node.left, bound);
    checkNumericExpr(node.right, bound);
    return;
  }
  fail('disallowed expression: ' + ts.SyntaxKind[node.kind]);
}

function checkMessageText(text) {
  if (text === '') return;
  if (!MSG_TEXT.test(text)) fail('message must be plain printable English text');
  const lower = text.toLowerCase();
  if (lower.indexOf('http') !== -1 || lower.indexOf('www') !== -1) fail('urls are not allowed in messages');
}

function checkMessageReturn(ret, bound) {
  const expr = ret.expression;
  if (!expr) fail('if-branch return needs a message');
  const parts = [];
  if (ts.isNoSubstitutionTemplateLiteral(expr)) {
    parts.push(expr.text);
  } else if (ts.isTemplateExpression(expr)) {
    parts.push(expr.head.text);
    for (const span of expr.templateSpans) {
      checkNumericExpr(span.expression, bound);
      parts.push(span.literal.text);
    }
  } else {
    fail('message must be a template literal');
  }
  if (parts.join('').length === 0) fail('message must be nonempty');
  for (const part of parts) checkMessageText(part);
}

function checkConst(stmt, bound) {
  if (stmt.modifiers && stmt.modifiers.length > 0) fail('const modifiers are not allowed');
  const list = stmt.declarationList;
  if ((list.flags & ts.NodeFlags.Const) === 0) fail('bindings must use const');
  if (!/^const\s/.test(raw(list))) fail('bindings must use const');
  if (list.declarations.length !== 1) fail('exactly one binding per const statement');
  const decl = list.declarations[0];
  if (!ts.isIdentifier(decl.name)) fail('destructuring is not allowed');
  const name = decl.name.text;
  if (!BIND_NAME.test(name)) fail('invalid binding name');
  if (INPUTS.has(name) || bound.has(name)) fail('duplicate or shadowed binding: ' + name);
  if (RESERVED.has(name)) fail('reserved binding name: ' + name);
  if (decl.type) fail('type annotations are not allowed');
  if (decl.exclamationToken) fail('definite assignment is not allowed');
  if (!decl.initializer) fail('const binding needs an initializer');
  checkNumericExpr(decl.initializer, bound);
  bound.add(name);
}

function checkIf(stmt, bound) {
  if (!ts.isIfStatement(stmt)) fail('expected exactly one if statement');
  if (stmt.elseStatement) fail('else is not allowed');
  const cond = stmt.expression;
  if (!ts.isBinaryExpression(cond) || !CMP_OPS.has(cond.operatorToken.kind)) {
    fail('condition must be a comparison (>, >=, <=, <, ===) of numeric operands');
  }
  checkNumericExpr(cond.left, bound);
  checkNumericExpr(cond.right, bound);
  const then = stmt.thenStatement;
  let ret;
  if (ts.isReturnStatement(then)) {
    ret = then;
  } else if (ts.isBlock(then) && then.statements.length === 1 && ts.isReturnStatement(then.statements[0])) {
    ret = then.statements[0];
  } else {
    fail('if body must be a single return, optionally wrapped in braces');
  }
  checkMessageReturn(ret, bound);
}

function checkFinalReturn(stmt) {
  if (!ts.isReturnStatement(stmt)) fail('last statement must be return ""');
  const expr = stmt.expression;
  if (!expr || !ts.isStringLiteral(expr) || expr.text !== '') fail('last statement must be return "" or \'\'');
  const text = raw(expr);
  if (text !== '""' && text !== "''") fail('last statement must be return "" or \'\'');
}

function verifyMatrix(stmts) {
  const consts = [];
  let ifStmt;
  for (const s of stmts) {
    if (ts.isVariableStatement(s)) {
      for (const d of s.declarationList.declarations) {
        if (ts.isIdentifier(d.name) && d.initializer) consts.push(d);
      }
    } else if (ts.isIfStatement(s)) {
      ifStmt = s;
    }
  }
  if (!ifStmt) fail('missing if');
  let branch = ifStmt.thenStatement;
  if (ts.isBlock(branch)) branch = branch.statements.find(ts.isReturnStatement);
  if (!branch || !ts.isReturnStatement(branch)) fail('missing if return');
  let expr = branch.expression;
  while (ts.isParenthesizedExpression(expr)) expr = expr.expression;
  if (!ts.isTemplateExpression(expr)) fail('missing template');
  const template = expr;

  function num(n, env) {
    while (ts.isParenthesizedExpression(n)) n = n.expression;
    if (ts.isNumericLiteral(n)) return Number(n.text);
    if (ts.isIdentifier(n)) {
      if (!env.has(n.text)) fail('unknown identifier ' + n.text);
      return env.get(n.text);
    }
    if (ts.isPrefixUnaryExpression(n) && n.operator === ts.SyntaxKind.MinusToken) return -num(n.operand, env);
    if (ts.isBinaryExpression(n)) {
      const a = num(n.left, env);
      const b = num(n.right, env);
      if (n.operatorToken.kind === ts.SyntaxKind.PlusToken) return a + b;
      if (n.operatorToken.kind === ts.SyntaxKind.MinusToken) return a - b;
    }
    return fail('bad numeric term');
  }

  function truth(n, env) {
    while (ts.isParenthesizedExpression(n)) n = n.expression;
    if (!ts.isBinaryExpression(n)) fail('bad condition');
    const a = num(n.left, env);
    const b = num(n.right, env);
    switch (n.operatorToken.kind) {
      case ts.SyntaxKind.GreaterThanToken: return a > b;
      case ts.SyntaxKind.GreaterThanEqualsToken: return a >= b;
      case ts.SyntaxKind.LessThanToken: return a < b;
      case ts.SyntaxKind.LessThanEqualsToken: return a <= b;
      case ts.SyntaxKind.EqualsEqualsEqualsToken: return a === b;
      default: return fail('bad comparison');
    }
  }

  function render(n, env) {
    let out = n.head.text;
    for (const span of n.templateSpans) {
      out += String(num(span.expression, env)) + span.literal.text;
    }
    return out;
  }

  for (let current = 0; current <= 10; current++) {
    for (let quantity = 1; quantity <= 10; quantity++) {
      const maximum = 10;
      const env = new Map([['current', current], ['quantity', quantity], ['maximum', maximum]]);
      for (const d of consts) env.set(d.name.text, num(d.initializer, env));
      const expected = current + quantity > maximum;
      if (truth(ifStmt.expression, env) !== expected) fail('condition mismatch ' + current + ',' + quantity);
      if (expected) {
        const text = render(template, env).toLowerCase();
        if (text.includes('added successfully')) fail('success signal');
        if (!/\bmax 10\b/.test(text)) fail('maximum missing');
        const m=text.match(/\b(\d+) remaining\b/);
        if (!m || Number(m[1]) !== maximum - current) fail('bad message');
      }
    }
  }
}


function validate(body) {
  if (typeof body !== 'string') fail('body must be text');
  if (body.length > MAX_BODY) fail('body exceeds ' + MAX_BODY + ' characters');
  for (let i = 0; i < body.length; i++) {
    const c = body.charCodeAt(i);
    if (!(c === 0x0a || (c >= 0x20 && c <= 0x7e))) fail('control or non-ASCII char at offset ' + i);
    if (c === 0x5c) fail('backslash is not allowed at offset ' + i);
    if (c === 0x2f) fail('slash is not allowed at offset ' + i);
  }

  SRC = PREFIX + body + SUFFIX;
  const bodyStart = PREFIX.length;
  const bodyEnd = PREFIX.length + body.length;

  SF = ts.createSourceFile('feedback.tsx', SRC, ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX);

  const diags = SF.parseDiagnostics;
  if (diags && diags.length > 0) {
    fail('syntax error: ' + ts.flattenDiagnosticMessageText(diags[0].messageText, ' '));
  }

  const scanner = ts.createScanner(ts.ScriptTarget.Latest, false, ts.LanguageVariant.Standard, SRC);
  for (;;) {
    const kind = scanner.scan();
    if (kind === ts.SyntaxKind.EndOfFileToken) break;
    if (kind === ts.SyntaxKind.SingleLineCommentTrivia || kind === ts.SyntaxKind.MultiLineCommentTrivia) {
      fail('comments are not allowed');
    }
  }

  let nodes = 0;
  const walk = (node, depth) => {
    nodes++;
    if (nodes > MAX_NODES) fail('AST node count exceeds ' + MAX_NODES);
    if (depth > MAX_DEPTH) fail('AST depth exceeds ' + MAX_DEPTH);
    ts.forEachChild(node, (child) => walk(child, depth + 1));
  };
  walk(SF, 1);

  if (SF.statements.length !== 1) fail('expected exactly one top-level declaration');
  const fn = SF.statements[0];
  if (!ts.isFunctionDeclaration(fn)) fail('top-level declaration must be the function');
  if (fn.getStart(SF) !== 0) fail('function must start at offset 0');
  if (!fn.name || !ts.isIdentifier(fn.name) || fn.name.text !== 'feedback') fail('unexpected function name');
  if ((fn.modifiers && fn.modifiers.length > 0) || fn.asteriskToken || fn.questionToken || fn.exclamationToken) {
    fail('function modifiers are not allowed');
  }
  if (!fn.type || fn.type.kind !== ts.SyntaxKind.StringKeyword) fail('unexpected return type');

  const params = fn.parameters;
  const names = ['current', 'quantity', 'maximum'];
  if (params.length !== 3) fail('expected exactly three parameters');
  for (let i = 0; i < 3; i++) {
    const p = params[i];
    if (!ts.isIdentifier(p.name) || p.name.text !== names[i]) fail('unexpected parameter name');
    if (!p.type || p.type.kind !== ts.SyntaxKind.NumberKeyword) fail('unexpected parameter type');
    if (p.initializer || p.dotDotDotToken || p.questionToken || (p.modifiers && p.modifiers.length > 0)) {
      fail('unexpected parameter syntax');
    }
  }

  const block = fn.body;
  if (!block || !ts.isBlock(block)) fail('function must have a block body');
  const openBrace = PREFIX.length - 2;
  if (SRC.charCodeAt(openBrace) !== 0x7b || block.getStart(SF) !== openBrace) fail('outer block start token mismatch');
  if (SRC.charCodeAt(SRC.length - 1) !== 0x7d || block.end !== SRC.length) fail('outer block end token mismatch');
  if (SRC.charCodeAt(bodyEnd) !== 0x0a || SRC.charCodeAt(bodyEnd + 1) !== 0x7d) fail('wrapper suffix mismatch');
  for (const st of block.statements) {
    if (st.getStart(SF) < bodyStart || st.end > bodyEnd) fail('statement outside the body region');
  }

  const stmts = block.statements;
  let nConsts = 0;
  while (nConsts < stmts.length && ts.isVariableStatement(stmts[nConsts])) nConsts++;
  if (nConsts > 3) fail('at most three const bindings are allowed');
  if (stmts.length !== nConsts + 2) fail('body must be const bindings, then one if, then a final return');

  const bound = new Set();
  for (let i = 0; i < nConsts; i++) checkConst(stmts[i], bound);
  checkIf(stmts[nConsts], bound);
  checkFinalReturn(stmts[nConsts + 1]);
  verifyMatrix(stmts);
}

let body = '';
process.stdin.setEncoding('utf8');
process.stdin.on('data', (chunk) => { body += chunk; });
process.stdin.on('error', (err) => { throw err; });
process.stdin.on('end', () => {
  validate(body);
  process.stdout.write('OK\n');
});


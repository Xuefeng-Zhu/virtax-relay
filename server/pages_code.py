import json
import re

HOME = 'import TodoApp from "@/components/TodoApp";\n\nexport default function Page() {\n  return <TodoApp />;\n}\n'
TEXT = r"[A-Za-z][A-Za-z .!?,-]{1,44}"
SELECT = re.compile(
    r"todos\s*\.\s*filter\s*\(\s*t\s*=>\s*!?\s*t\s*\.\s*completed\s*\)"
    r"(?:\s*\.\s*sort\s*\(\s*\(\s*a\s*,\s*b\s*\)\s*=>\s*"
    r"(?:b\s*\.\s*createdAt\s*-\s*a\s*\.\s*createdAt|a\s*\.\s*createdAt\s*-\s*b\s*\.\s*createdAt)\s*\))?"
)
REOPEN = re.compile(r"\(\s*\)\s*=>\s*toggle\s*\(\s*todo\s*\.\s*id\s*\)")
LINK = re.compile(r'<a href="/completed/">' + TEXT + r"</a>")
BACK = re.compile(r'<a href="/">' + TEXT + r"</a>")
PLAIN = re.compile(TEXT)
PATTERNS = {
    "select": SELECT,
    "reopen": REOPEN,
    "link": LINK,
    "back": BACK,
    "heading": PLAIN,
    "empty": PLAIN,
    "button": PLAIN,
}
KEYS = set(PATTERNS)


def _validated(proposal):
    if not isinstance(proposal, dict) or set(proposal) != KEYS:
        raise ValueError("proposal must have exactly the seven approved keys")
    if any(not isinstance(proposal[key], str) for key in KEYS):
        raise ValueError("proposal values must be strings")
    for key, pattern in PATTERNS.items():
        if not pattern.fullmatch(proposal[key]):
            raise ValueError(f"invalid {key}")
    return proposal


def _render(p):
    home = f"""import TodoApp from "@/components/TodoApp";

export default function Page() {{
  return <div className="mx-auto min-h-screen max-w-3xl px-4 py-8 sm:px-6"><nav className="mb-6 flex justify-end [&>a]:rounded-lg [&>a]:bg-indigo-600 [&>a]:px-4 [&>a]:py-2 [&>a]:text-sm [&>a]:font-medium [&>a]:text-white hover:[&>a]:bg-indigo-700">{p["link"]}</nav><TodoApp /></div>;
}}
"""
    page = f""""use client";

import {{ useTodos }} from "@/hooks/useTodos";

export default function CompletedPage() {{
  const {{ hydrated, todos, toggle }} = useTodos();
  const results = {p["select"]};
  if (!hydrated) return <p className="p-8 text-center text-indigo-600">Loading tasks...</p>;
  return (
    <main className="mx-auto min-h-screen max-w-3xl px-4 py-10 sm:px-6">
      <div className="mb-6 [&>a]:text-sm [&>a]:font-medium [&>a]:text-indigo-600 hover:[&>a]:text-indigo-800">{p["back"]}</div><h1 className="text-2xl font-bold text-slate-900">{p["heading"]}</h1>
      {{results.length === 0 ? <p className="mt-6 rounded-lg bg-indigo-50 p-6 text-center text-slate-600">{p["empty"]}</p> : (
        <ul className="mt-6 space-y-3">
          {{results.map((todo) => (
            <li key={{todo.id}} className="flex items-center justify-between gap-4 rounded-lg border border-indigo-100 bg-white p-4 shadow-sm">
              <span className="text-slate-800">{{todo.title}}</span>
              <button type="button" onClick={{{p["reopen"]}}} className="rounded-lg bg-indigo-600 px-3 py-2 text-sm font-medium text-white hover:bg-indigo-700">
                {p["button"]}
              </button>
            </li>
          ))}}
        </ul>
      )}}
    </main>
  );
}}
"""
    return {"app/page.tsx": home, "app/completed/page.tsx": page}


def files(v, proposal):
    if proposal is None:
        return {"app/page.tsx": HOME}
    return _render(_validated(proposal))


def code_prompt(v, previous, feedback):
    """Build the English instruction prompt for the independent Coding CLI."""
    brief = v["brief"]
    examples = v["examples"]
    snapshot = v["snapshot"]
    home = (
        'import TodoApp from "@/components/TodoApp";\n\n'
        "export default function Page() {\n"
        "  return <TodoApp />;\n"
        "}\n"
    )
    lines = [
        "You are writing REAL TypeScript/JSX sections for a reviewed public Next.js static todo app.",
        "Return ONE complete JSON object and nothing else, with EXACTLY these keys:",
        '"select", "reopen", "link", "back", "heading", "empty", "button".',
        "",
        "Business requirement (brief): " + brief,
        "Worked examples of expected behavior (input name -> expected int boolean): "
        + json.dumps(examples, sort_keys=True),
        "The reviewed ordering and reopening choices override the brief if in conflict. Infer business logic from these choices and the brief.",
        "QA observation from the previous attempt (feedback only, not a spec): "
        + json.dumps(feedback, sort_keys=True),
        "",
        "Public context you may rely on:",
        "Hook import: import { useTodos } from '@/hooks/useTodos';",
        "useTodos returns { hydrated, todos, toggle } where",
        "todo is { id: string; title: string; createdAt: number; completed: boolean }",
        "and toggle(id: string) persists on the next React effect. No delete exists.",
        "Existing home file app/page.tsx must keep rendering <TodoApp /> and is:",
        home,
        "Target files: app/page.tsx (home, add a styled nav) and app/completed/page.tsx (new).",
        "The renderer supplies the shell: hydration notice until hydrated, then <main> containing",
        "the back link, heading, a <ul> with one <li key={...}> per result holding a span title",
        "and a button whose onClick is your reopen callback, plus a meaningful <p> empty state.",
        "Styling is responsive indigo Tailwind matching the existing app; you supply no shell.",
        "",
        "Grammar rules (validated by FULLMATCH before assembly; unsafe markup is rejected):",
        "- select: a TS expression over todos using ONLY identifiers t, a, b and todos,",
        "  e.g. filtering on t.completed and optionally sorting on a.createdAt / b.createdAt.",
        "  Use t => without wrapping t in parentheses. Sort with (a, b) => and subtract createdAt values. Flexible spaces allowed; reversed sort or !t.completed or no sort are syntactically",
        "  valid but QA catches wrong business logic.",
        "- reopen: a React callback of the form () => toggle(todo.id), spaces flexible,",
        "  using ONLY the identifier todo.",
        '- link: raw JSX exactly <a href="/completed/">TEXT</a> and',
        '  back: raw JSX exactly <a href="/">TEXT</a>; href double quoted, no other attributes.',
        "- heading, empty, button: plain inline ASCII English copy, letters and spaces ONLY,",
        "  beginning and ending with a letter, 2-45 characters, no punctuation or markup.",
        "- link/back visible text: ASCII letters, spaces and punctuation, 2-45 characters.",
        "- No other JSX, no event handlers, no imports, no credentials, no external deps.",
        "",
        "Previous proposal (may be null): " + json.dumps(previous, sort_keys=True),
        "If given an earlier proposal, correct it using QA findings. Return the complete proposed code.",
        "Repository snapshot: " + json.dumps({k: snapshot[k] for k in ("repo", "revision", "adapter")}),
    ]
    return "\n".join(lines)

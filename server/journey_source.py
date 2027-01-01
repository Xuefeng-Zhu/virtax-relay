import hashlib
import re
from html.parser import HTMLParser

from . import catalog_source as cs
from . import github_public as gh

MAX_SIZE, MAX_FIELDS, MAX_PATHS = 49152, 40, 100
PATH_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,179}$")
IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_.-]{0,63}$")
HEX40 = re.compile(r"^[0-9a-f]{40}$")
REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
RULE_ATTRS = ("min", "max", "minlength", "maxlength")
KINDS = {"text", "textarea", "search", "tel", "number"}
INPUT_KINDS = {"text": "text", "search": "search", "tel": "tel", "number": "number"}
OVERRIDES = ("form", "formaction", "formmethod", "formnovalidate", "formtarget", "formenctype")
LICENSES = ("LICENSE", "LICENSE.md", "LICENSE.txt")
FRAMEWORKS = (
    ("next.config.", "next"),
    ("vite.config.", "vite"),
    ("astro.config.", "astro"),
    ("nuxt.config.", "nuxt"),
    ("svelte.config.", "svelte"),
    ("gatsby-config.", "gatsby"),
    ("remix.config.", "remix"),
    ("angular.json", "angular"),
)
LOCKS = {"package.json", "package-lock.json", "yarn.lock", "pnpm-lock.yaml", "bun.lockb"}
SHADOW = set(
    (
        "action method elements submit reset length id name class classname tagname style "
        "title lang dir hidden form input output target charset type value defaultvalue "
        "checked disabled readonly multiple selected options text innerhtml outerhtml "
        "parentnode children attributes"
    ).split()
)
BIDI = frozenset(range(0x202A, 0x202F)) | frozenset(range(0x2066, 0x206A)) | {0x200E, 0x200F, 0x061C}
SKEYS = {
    "schema",
    "repo",
    "branch",
    "revision",
    "path",
    "text",
    "sha256",
    "license",
    "license_path",
    "fields",
}
FKEYS = {"id", "kind", "label", "name", "tag", "start", "required", "attrs"}


def _clean(text):
    """True when text has no control chars (except tab/lf/cr) and no bidi marks."""
    return all((ord(c) >= 32 or c in "\t\n\r") and ord(c) != 0x7F and ord(c) not in BIDI for c in text)


def _ok_path(p):
    if not isinstance(p, str) or not p.isascii() or not PATH_RE.match(p):
        return False
    segs = p.split("/")
    if len(segs) > 8 or any(not s or s.startswith(".") for s in segs):
        return False
    return p.lower().endswith((".htm", ".html"))


def _human(name):
    s = " ".join(w for w in re.split(r"[^A-Za-z0-9]+", name) if w).lower()
    return s[:1].upper() + s[1:] if s else name


def discover(repo, branch):
    """List eligible pages from GitHub tree metadata only; no scripts or npm ever run."""
    if not isinstance(repo, str) or not REPO_RE.match(repo):
        raise ValueError("repo must be 'owner/name'")
    gh._repo_parts(repo)
    if not isinstance(branch, str) or not gh._branch_ok(branch):
        raise ValueError("invalid branch: %r" % (branch,))
    commit, tree = gh.branch_head(repo, branch)
    data = gh._get("/repos/" + repo + "/git/trees/" + tree + "?recursive=1", 16 * 1024 * 1024)
    entries = data.get("tree") if isinstance(data, dict) else None
    if (
        data.get("sha") != tree
        or not isinstance(entries, list)
        or not isinstance(data.get("truncated"), bool)
    ):
        raise ValueError("unexpected tree response for " + repo)
    paths, lics, signals, detected = [], set(), set(), set()
    for e in entries:
        if not isinstance(e, dict) or not isinstance(e.get("path"), str):
            continue
        p, base = e["path"], e["path"].rsplit("/", 1)[-1]
        if base in LOCKS:
            signals.add(base)
            detected.add("node")
        for prefix, name in FRAMEWORKS:
            if base == prefix or base.startswith(prefix):
                signals.add(base)
                detected.add(name)
        if e.get("type") != "blob" or e.get("mode") not in ("100644", "100755"):
            continue
        size = e.get("size")
        if not isinstance(size, int) or isinstance(size, bool) or not 1 <= size <= MAX_SIZE:
            continue
        if "/" not in p and p in LICENSES:
            lics.add(p)
        if _ok_path(p) and not cs._SECRET_RE.search(p):
            paths.append(p)
    paths.sort()
    framework = next(
        (n for _, n in FRAMEWORKS if n in detected), "node" if "node" in detected else "static"
    )
    license_path = next((name for name in LICENSES if name in lics), None)
    reason = ""
    if data.get("truncated"):
        reason, paths = "tree truncated; listing incomplete", []
    elif len(paths) > MAX_PATHS:
        reason, paths = "too many eligible html paths (>%d)" % MAX_PATHS, []
    elif not paths:
        reason = "no eligible html paths"
    elif license_path is None:
        reason = "no root LICENSE/LICENSE.md/LICENSE.txt"
    return {
        "repo": repo,
        "branch": branch,
        "revision": commit,
        "paths": paths,
        "license_path": license_path,
        "framework": framework,
        "reason": reason,
        "signals": sorted(signals),
    }


def fetch(repo, branch, revision, path):
    """Revalidate metadata, then build the snapshot dict for one page."""
    if not isinstance(revision, str) or not HEX40.match(revision):
        raise ValueError("revision must be 40 lowercase hex chars")
    if not isinstance(path, str) or not _ok_path(path):
        raise ValueError("invalid page path: %r" % (path,))
    d = discover(repo, branch)
    if d["revision"] != revision:
        raise ValueError("branch head moved off revision " + revision)
    if path not in d["paths"]:
        raise ValueError("path is not an eligible page: " + path)
    if not d["license_path"]:
        raise ValueError("no root license file for " + repo)
    raw = cs._get(repo, revision, path, MAX_SIZE)
    if not isinstance(raw, bytes) or not 1 <= len(raw) <= MAX_SIZE:
        raise ValueError("unexpected size reading " + path)
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as e:
        raise ValueError("source is not valid UTF-8: " + path) from e
    if not _clean(text):
        raise ValueError("source contains bidi or control characters: " + path)
    if cs._SECRET_RE.search(text):
        raise ValueError("source matches a sensitive-data pattern: " + path)
    try:
        ltext = cs._get(repo, revision, d["license_path"], 4096).decode("utf-8")
    except (UnicodeDecodeError, AttributeError) as e:
        raise ValueError("license file is not valid UTF-8") from e
    cs._check_license(ltext)
    if cs._SECRET_RE.search(ltext) or not _clean(ltext):
        raise ValueError("License text failed validation.")
    if not parse(text):
        raise ValueError(
            "No compatible native controls. Choose a plain HTML form with an editable text, phone, number or textarea field."
        )
    return {
        "schema": "journey/1",
        "repo": repo,
        "branch": branch,
        "revision": revision,
        "path": path,
        "text": text,
        "sha256": hashlib.sha256(raw).hexdigest(),
        "license": ltext,
        "license_path": d["license_path"],
        "fields": parse(text),
    }


def _validate_license(cs, s):
    cs._check_license(s["license"])
    if not _clean(s["license"]):
        raise ValueError("license rejected by _clean")
    if cs._SECRET_RE.search(s["license"]):
        raise ValueError("license contains a secret pattern")


NUMERIC_RULES = frozenset({"min", "max", "step"})


def validate(s):
    """Fully recompute a snapshot locally; no network access."""
    if not isinstance(s, dict) or set(s) != SKEYS:
        raise ValueError("snapshot keys mismatch")
    if s["schema"] != "journey/1":
        raise ValueError("schema must be 'journey/1'")
    for k in ("repo", "branch", "revision", "path", "text", "sha256", "license", "license_path"):
        if not isinstance(s[k], str) or not s[k]:
            raise ValueError(k + " must be a non-empty str")
    if not REPO_RE.match(s["repo"]):
        raise ValueError("bad repo: " + s["repo"])
    if not HEX40.match(s["revision"]):
        raise ValueError("bad revision")
    if not _ok_path(s["path"]):
        raise ValueError("bad path: " + s["path"])
    _validate_license(cs, s)
    if not gh._repo_parts(s["repo"]):
        raise ValueError("Invalid repository.")
    if not gh._branch_ok(s["branch"]):
        raise ValueError("Invalid branch.")
    if not s["fields"]:
        raise ValueError("No fields.")
    if len(s["text"].encode()) > MAX_SIZE:
        raise ValueError("Text too large.")
    if s["license_path"] not in LICENSES:
        raise ValueError("license must be MIT with a root license path")
    if not isinstance(s["fields"], list):
        raise ValueError("fields must be a list")
    text = s["text"]
    if hashlib.sha256(text.encode("utf-8")).hexdigest() != s["sha256"]:
        raise ValueError("sha256 does not match text")
    if not _clean(text):
        raise ValueError("text contains bidi or control characters")
    if cs._SECRET_RE.search(text):
        raise ValueError("text matches a sensitive-data pattern")
    for f in s["fields"]:
        if not isinstance(f, dict) or set(f) != FKEYS:
            raise ValueError("field keys mismatch")
        if not all(isinstance(f[k], str) for k in ("id", "kind", "label", "name", "tag")):
            raise ValueError("field id/kind/label/name/tag must be str")
        if f["kind"] not in KINDS:
            raise ValueError("bad field kind: " + f["kind"])
        if not isinstance(f["start"], int) or isinstance(f["start"], bool) or f["start"] < 0:
            raise ValueError("field start must be a non-negative int")
        if not isinstance(f["required"], bool):
            raise ValueError("field required must be bool")
        if (
            not isinstance(f["attrs"], dict)
            or not set(f["attrs"]) <= set(RULE_ATTRS)
            or not all(isinstance(v, str) for v in f["attrs"].values())
        ):
            raise ValueError("field attrs must map min/max/minlength/maxlength to str")
    if s["fields"] != parse(text):
        raise ValueError("fields do not match a fresh local parse of text")


class _Parser(HTMLParser):
    """Collects native form controls inside valid forms; never executes anything."""

    def __init__(self, text):
        super().__init__(convert_charrefs=True)
        self.line_off = [0] + [m.end() for m in re.finditer("\n", text)]
        self.raw, self.labels_all, self.labels = [], [], []
        self.forms, self.fieldsets, self.seen = [], [], set()
        self.template_depth, self.pending = 0, None

    def _off(self):
        line, col = self.getpos()
        return self.line_off[line - 1] + col

    def handle_starttag(self, tag, attrs):
        if tag == "template":
            self.template_depth += 1
            return
        if self.template_depth:
            return
        if tag == "form":
            self.forms.append("novalidate" not in dict(attrs))
            return
        if tag == "fieldset":
            self.fieldsets.append(any(k == "disabled" for k, _ in attrs))
            return
        if tag == "label":
            d = {}
            for k, v in attrs:
                d.setdefault(k, v)
            lab = {"for": d.get("for"), "text": "", "idx": len(self.labels_all)}
            self.labels_all.append(lab)
            self.labels.append(lab)
            return
        if tag in ("input", "textarea"):
            self._field(tag, attrs)

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag != "input":
            self.handle_endtag(tag)

    def handle_endtag(self, tag):
        if tag == "template":
            if self.template_depth:
                self.template_depth -= 1
            return
        if self.template_depth:
            return
        if tag == "form":
            if self.forms:
                self.forms.pop()
        elif tag == "fieldset":
            if self.fieldsets:
                self.fieldsets.pop()
        elif tag == "label":
            if self.labels:
                self.labels.pop()
        elif tag == "textarea" and self.pending is not None:
            rec, self.pending = self.pending, None
            if not rec["text"].strip():  # prefilled textareas are rejected
                self._emit(rec)

    def handle_data(self, data):
        if self.pending is not None:
            self.pending["text"] += data
        if self.labels:
            self.labels[-1]["text"] += data

    def _field(self, tag, attrs):
        if len(self.raw) >= MAX_FIELDS or self.pending is not None:
            return
        if not self.forms or not self.forms[-1] or any(self.fieldsets):
            return
        names = [k for k, _ in attrs]
        if len(names) != len(set(names)):  # duplicate attributes
            return
        d = dict(attrs)
        if any(k.lower().startswith("on") for k in d):
            return None
        if "pattern" in d or "hidden" in d or "list" in d:
            return None
        if d.get("aria-hidden") == "true":
            return None
        if "step" in d and d["step"] != "1":
            return None
        if len(self.get_starttag_text() or "") > 800:
            return None
        rules = [k for k in d if k in RULE_ATTRS]
        if len(rules) > 1:
            return None
        if rules:
            rule = rules[0]
            if d.get("type") == "number":
                if rule not in NUMERIC_RULES:
                    return None
            elif rule in NUMERIC_RULES:
                return None
            if any(k in RULE_ATTRS and not str(d[k]).isdigit() for k in d):
                return None
        if any(k in d for k in OVERRIDES) or "disabled" in d or "readonly" in d:
            return
        if tag == "input":
            kind = INPUT_KINDS.get((d.get("type") or "text").lower())
            if kind is None or d.get("value"):  # hidden/unsupported types, prefill
                return
        else:
            kind = "textarea"
        name, fid = d.get("name"), d.get("id")
        if not name and not fid:
            return
        name, fid = name or fid, fid or name  # fall back name=id
        if not IDENT_RE.match(name) or not IDENT_RE.match(fid):
            return
        if (
            name.lower() in SHADOW - {"name", "text"}
            or fid.lower() in SHADOW - {"name", "text"}
            or fid in self.seen
            or fid in {"f", "mount", "status", "check", "preview"}
        ):
            return
        wrapped = None
        if self.labels:
            lab = self.labels[-1]
            if lab["for"] is None or lab["for"] == fid:
                wrapped = lab["idx"]
        rec = {
            "kind": kind,
            "name": name,
            "fid": fid,
            "tag": self.get_starttag_text() or "",
            "start": self._off(),
            "required": "required" in d,
            "attrs": {k: d[k] for k in RULE_ATTRS if d.get(k) is not None},
            "placeholder": (d.get("aria-label") or d.get("placeholder") or "").strip(),
            "wrapped": wrapped,
            "text": "",
        }
        if tag == "textarea":
            self.pending = rec
        else:
            self._emit(rec)

    def _emit(self, rec):
        self.seen.add(rec["fid"])
        self.raw.append(rec)


def parse(text):
    """Parse fields from raw HTML text; offsets come from HTMLParser.getpos()."""
    if not isinstance(text, str):
        raise ValueError("text must be str")
    p = _Parser(text)
    p.feed(text)
    p.close()
    for_map = {}
    for lab in p.labels_all:
        t = " ".join(lab["text"].split())
        if lab["for"] and t and lab["for"] not in for_map:
            for_map[lab["for"]] = t
    out = []
    for r in p.raw:
        label = ""
        if r["wrapped"] is not None:
            label = " ".join(p.labels_all[r["wrapped"]]["text"].split())
        label = label or for_map.get(r["fid"], "") or r["placeholder"] or _human(r["name"])
        if len(label) > 100 or cs._SECRET_RE.search(label) or not _clean(label):
            continue
        out.append(
            {
                "id": r["fid"],
                "kind": r["kind"],
                "label": label,
                "name": r["name"],
                "tag": r["tag"],
                "start": r["start"],
                "required": r["required"],
                "attrs": r["attrs"],
            }
        )
    return out

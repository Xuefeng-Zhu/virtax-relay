from . import virtax_target
import copy
import hashlib
import hmac
import sys
import threading
import time
import uuid

from fastapi import HTTPException

from . import compute, flow_launcher, flow_source
from . import github_public as pub
from . import github_routes as gh
from .catalog_source import digest
from .form_broker import FormGate

TTL = 1800
MAX_PENDING = 5
KEY_PREFIX = "relay.ui1:atlas:owner:"


def _sha(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _field(actor, name, default=None):
    if isinstance(actor, dict):
        return actor.get(name, default)
    return getattr(actor, name, default)


class Gate(FormGate):
    def __init__(self, service, pair, permit):
        super().__init__(service)
        self.agents = pair
        self._permit = _sha(permit)
        self._issued = time.monotonic()
        self._lock = threading.RLock()
        self._pending = {}
        self._task = None
        self._spent = False
        self._armed = False

    def _ttl_ok(self):
        return time.monotonic() - self._issued < TTL

    def available(self):
        with self._lock:
            return not self._armed and not self._spent and self._ttl_ok()

    @property
    def started(self):
        with self._lock:
            return self._task is not None or self._spent

    def owner(self, actor):
        return bool(actor) and _field(actor, "tenant") == "atlas" and _field(actor, "role") == "owner"

    def _require_owner(self, actor):
        if not self.owner(actor):
            raise HTTPException(403, "forbidden")

    def _check_permit(self, supplied):
        if not self._ttl_ok():
            raise HTTPException(403, "permit expired")
        if not isinstance(supplied, str) or not hmac.compare_digest(_sha(supplied), self._permit):
            raise HTTPException(403, "invalid permit")

    def inspect(self, actor, repo, branch, revision=None):
        self._require_owner(actor)
        if not self.available():
            raise HTTPException(409, "gate not available")
        if revision is None:
            sha, _tree = pub.branch_head(repo, branch)
        else:
            sha = revision
            if (
                not isinstance(sha, str)
                or not sha
                or not all(c in "0123456789abcdef" for c in sha.lower())
            ):
                raise HTTPException(422, "invalid revision")
        snapshot = None
        tmp = None
        try:
            snapshot, tmp = flow_launcher.load_project(repo + "@" + sha)
            snapshot["branch"] = branch
            flow_source.validate(snapshot)
            files = snapshot.get("files") or {}
            try:
                flow_source.require_layout(snapshot)
            except ValueError as exc:
                raise HTTPException(422, str(exc)) from exc
            from .flow_patch import MAX_TOTAL_SOURCE_CHARS

            if sum(len(files[p]) for p in snapshot["editable"]) > MAX_TOTAL_SOURCE_CHARS:
                raise HTTPException(422, "Editable source exceeds the 38,000 character agent limit.")
            ref = digest(snapshot)
            with self._lock:
                if self.started or not self.available():
                    raise HTTPException(409, "Inspection session expired.")
                while len(self._pending) >= MAX_PENDING:
                    self._pending.pop(next(iter(self._pending)))
                self._pending[ref] = copy.deepcopy(snapshot)
            sys.stderr.write("brief-gate inspected %s %s\n" % (repo, sha))
            return {
                "source_ref": ref,
                "repo": repo,
                "revision": sha,
                "branch": branch,
                "root": snapshot.get("root"),
                "next": snapshot.get("next"),
                "paths": snapshot.get("editable"),
                "files": len(files),
                "license": "MIT",
            }
        finally:
            if tmp is not None:
                tmp.cleanup()

    def resolve(self, actor, source_ref):
        self._require_owner(actor)
        with self._lock:
            snap = self._pending.get(source_ref)
            if snap is None:
                raise HTTPException(404, "unknown source_ref")
            return copy.deepcopy(snap)

    def begin(self, actor, v, stream_id, supplied):
        with self._lock:
            self._require_owner(actor)
            ref = v.get("source_ref")
            if not ref or ref not in self._pending:
                raise HTTPException(409, "source_ref not registered")
            if v.get("agents") != self.agents.public():
                raise HTTPException(403, "agent mismatch")
            if not self.agents.check() or v.get("snapshot") != self._pending[ref]:
                raise HTTPException(409, "The inspected source or approved CLI changed.")
            self._check_permit(supplied)
            if self._task is not None or self._spent:
                raise HTTPException(409, "task already bound")
            self._task = (stream_id, ref)
            return self.agents

    def arm(self, actor, v, stream_id, supplied):
        with self._lock:
            self._require_owner(actor)
            self._check_permit(supplied)
            if self._spent:
                raise HTTPException(409, "permit already spent")
            if self._task is None or self._task != (stream_id, v.get("source_ref")):
                raise HTTPException(409, "task mismatch")
            if (
                v.get("stage") != "approved"
                or not v.get("approved_by")
                or self.resolve(actor, v.get("source_ref")) != v.get("snapshot")
            ):
                raise HTTPException(409, "stage not approved")
            self._spent = True
            self._armed = True
            if super().authorize(stream_id, v["digest"]) is not True:
                raise HTTPException(403, "authorization failed")
            return True

    def authorize(self, *args, **kwargs):
        raise HTTPException(403, "direct authorize is forbidden; use arm")


def offer(service, actor):
    gate = getattr(service, "app_gate", None)
    if not isinstance(gate, Gate) or not gate.owner(actor):
        return {}
    return {"brief_gate": {"available": gate.available(), "started": gate.started, "target": virtax_target.offer(service, actor)}}


def install(app, service, Actor, Key):
    def _guard(actor, key):
        gate = service.app_gate
        if not isinstance(gate, Gate) or not gate.owner(actor):
            raise HTTPException(403, "forbidden")
        if gate.started:
            raise HTTPException(409, "gate already started")
        if not isinstance(key, str) or not key.startswith(KEY_PREFIX):
            raise HTTPException(422, "invalid key")
        try:
            uuid.UUID(key[len(KEY_PREFIX) :])
        except ValueError:
            raise HTTPException(422, "invalid key")
        with service.database.connect() as db, db.transaction():
            compute.validate_actor(db, actor, lock=True)
            compute.bind_request(actor, key)

    def _read(fn, *args):
        try:
            return gh.read(fn, *args)
        except HTTPException:
            raise
        except ValueError as exc:
            raise HTTPException(422, str(exc))
        except Exception:
            raise HTTPException(502, "upstream request failed")

    @app.post("/api/next/repository")
    def repository(body: gh.Repository, actor: Actor, key: Key):
        _guard(actor, key)
        return _read(pub.inspect_repo, body.repo)

    @app.post("/api/next/inspect")
    def inspect(body: gh.Branch, actor: Actor, key: Key):
        _guard(actor, key)
        return _read(service.app_gate.inspect, actor, body.repo, body.branch)

    return None

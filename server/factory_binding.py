from . import virtax_target
from typing import Any, Optional

from fastapi import HTTPException
from pydantic import BaseModel, Field

from . import factory_rules as rules
from . import factory_link as link


class Fields(BaseModel):
    model_config = {"extra": "forbid"}

    target: virtax_target.Choice | None = None
    factory: Optional[rules.Ref] = Field(default=None)
    github: Optional[link.Link] = Field(default=None)
    request: Optional[str] = Field(default=None, max_length=500)


def fields(v: dict) -> dict:
    return {k: v[k] for k in ("factory", "github", "request", "target") if k in v}


def bind(s: Any, db: Any, actor: Any, body: Fields, v: dict, previous: Optional[dict] = None) -> None:
    prev = previous or {}
    old = prev.get("factory")
    if body.factory is not None:
        rules.pin(db, actor.tenant, body.factory, v)
    elif old is not None:
        ref = rules.Ref(**{k: old[k] for k in ("code", "version", "digest")})
        rules.pin(db, actor.tenant, ref, v)
    factory = v.get("factory")
    if factory and factory.get("mode") == "browser":
        if not {"coding", "qa"} <= set(v.get("agents") or ()):
            raise HTTPException(status_code=422, detail="browser mode requires coding and qa agents")
    if body.request is not None and v.get('factory', {}).get('mode') != 'replay':
        raise HTTPException(status_code=422, detail="request binding requires replay mode")
    if body.request is not None:
        v["request"] = body.request.strip() or None
    elif prev.get("request") is not None:
        v["request"] = prev["request"]
    if previous and previous.get('github') is None and body.github is not None:
        raise HTTPException(status_code=422, detail="cannot attach github binding after creation")
    if body.github is not None:
        if actor.role != "owner":
            raise HTTPException(status_code=403, detail="owner role required")
        wire = s.wire_for(actor)
        if wire is None:
            raise HTTPException(status_code=422, detail="no wire available for actor")
        if prev.get("github") is not None:
            gh = prev["github"]
            issue = gh.get("issue")
            stored = {k: gh.get(k) for k in ("repo_id", "installation", "revision", "base", "epoch")}
            stored["issue_number"] = issue.get("number") if isinstance(issue, dict) else None
            supplied = body.github.model_dump(exclude_none=True)
            if not set(supplied) <= {"repo_id", "installation", "revision", "base", "epoch", "issue_number"}:
                raise HTTPException(status_code=422, detail="invalid github binding fields")
            if supplied.get('issue_number') != stored.get('issue_number'):
                raise HTTPException(status_code=422, detail="cannot attach new binding on revision")
            if any(supplied[k] != stored.get(k) for k in supplied):
                raise HTTPException(status_code=422, detail="github binding mismatch")
            v["github"] = gh
        else:
            v["github"] = link.pin(db, wire, body.github, v)
    elif prev.get("github") is not None:
        v["github"] = prev["github"]
    virtax_target.bind(s, actor, v, body, previous)
    guard(s, db, actor, v)


def guard(s: Any, db: Any, actor: Any, v: dict) -> None:
    rules.enforce(v)
    virtax_target.guard(s, actor, v)
    if v.get("github") is not None:
        if actor.role != "owner":
            raise HTTPException(status_code=403, detail="owner role required")
        wire = s.wire_for(actor)
        if wire is None:
            raise HTTPException(status_code=422, detail="no wire available for actor")
        link.verify(db, wire, v)


def claim(db: Any, actor: Any, sid: str, v: dict) -> None:
    gh = v.get("github")
    if gh is not None and isinstance(gh.get("issue"), dict):
        link.claim(db, actor.tenant, sid, v)


def label(v: dict) -> Optional[str]:
    if v.get("request"):
        return v["request"]
    issue = (v.get("github") or {}).get("issue")
    if isinstance(issue, dict) and issue.get("title"):
        return f"{issue['title']} #{issue.get('number')}"[:100]
    return None


def describe(v: dict) -> dict:
    factory = v.get("factory")
    if not factory:
        return {}
    out = {
        "blueprint": factory["name"],
        "blueprint_version": factory["version"],
        "factory_digest": factory["digest"],
    }
    gh = v.get("github")
    if gh is not None:
        out["project"] = gh.get("repo")
    return out

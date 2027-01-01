import hashlib
import json
from typing import Literal

from fastapi import HTTPException
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, field_validator
from typing import Any
from pydantic import model_validator

SCHEMA = """
CREATE TABLE IF NOT EXISTS factory_versions (
    tenant  text    NOT NULL,
    code    text    NOT NULL,
    version integer NOT NULL,
    spec    jsonb   NOT NULL,
    PRIMARY KEY (tenant, code, version)
)
"""

CODES = ("feature", "bug", "ui", "maintenance")
NAMES = {
    "feature": "Feature Development",
    "bug": "Bug Fix",
    "ui": "UI Improvement",
    "maintenance": "Code Maintenance",
}
MODES = ("replay", "browser")
POOLS = ("linux", "cluster")
MINUTES = (5, 10, 15)
REPAIRS = (0, 1)
SPEC_KEYS = frozenset(
    ["code", "name", "version", "digest", "mode", "pool",
     "repairs", "minutes", "budget", "stages", "failure"]
)

STAGES = [
    {"name": "plan", "gate": "approved_plan_before_explicit_start"},
    {"name": "implement", "gate": "implementation"},
    {"name": "validate", "gate": "required_independent_validation"},
    {"name": "repair", "gate": "bounded_repair_or_stop_on_uncertain"},
    {"name": "select", "gate": "human_selection"},
    {"name": "publish", "gate": "separate_explicit_publication_decision"},
]


def _conflict(detail: str) -> HTTPException:
    return HTTPException(status_code=409, detail=detail)


def _digest(spec: dict) -> str:
    body = {k: v for k, v in spec.items() if k != "digest"}
    canonical = json.dumps(body, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _spec(code: str, version: int, mode: str, pool: str, repairs: int, minutes: int) -> dict:
    spec = {
        "code": code,
        "name": NAMES[code],
        "version": version,
        "mode": mode,
        "pool": pool,
        "repairs": repairs,
        "minutes": minutes,
        "budget": 2 + repairs,
        "stages": [dict(stage) for stage in STAGES],
        "failure": "stop" if repairs == 0 else "repair_once",
    }
    spec["digest"] = _digest(spec)
    return spec


def _default(code: str) -> dict:
    return _spec(code, 1, "replay", "linux", 1, 15)


def _row_spec(row) -> dict:
    return row["spec"] if isinstance(row, dict) else row[0]


class Ref(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    code: str
    version: int
    digest: str

    @field_validator("code")
    @classmethod
    def _known_code(cls, value: str) -> str:
        if value not in CODES:
            raise ValueError("unknown code")
        return value

    @field_validator("digest")
    @classmethod
    def _hex_digest(cls, value: str) -> str:
        if len(value) != 64 or any(c not in "0123456789abcdef" for c in value):
            raise ValueError("bad digest")
        return value


class Change(BaseModel):
    @field_validator("repairs", mode="before")
    @classmethod
    def _repairs_reject_bool(cls, v: Any) -> Any:
        if isinstance(v, bool):
            raise ValueError("repairs must be an int, not bool")
        return v

    @model_validator(mode="after")
    def _browser_runtime(self) -> "Change":
        if self.mode == "browser" and not (self.pool == "linux" and self.repairs == 1):
            raise ValueError("browser mode requires pool=linux and repairs=1")
        return self
    model_config = ConfigDict(extra="forbid", strict=True)

    base: Ref
    mode: Literal["replay", "browser"]
    pool: Literal["linux", "cluster"]
    repairs: Literal[0, 1]
    minutes: Literal[5, 10, 15]


def history(db, tenant: str) -> list[dict]:
    rows = db.execute(
        "SELECT spec FROM factory_versions WHERE tenant = %s ORDER BY code, version",
        (tenant,),
    ).fetchall()
    stored: dict[str, dict[int, dict]] = {code: {} for code in CODES}
    for row in rows:
        spec = _row_spec(row)
        if spec.get("code") in stored:
            stored[spec["code"]][spec["version"]] = spec
    result = []
    for code in CODES:
        versions = stored[code]
        if 1 not in versions:
            versions[1] = _default(code)
        result.extend(versions[v] for v in sorted(versions))
    return result


def append(db, tenant: str, change: Change) -> dict:
    code = change.base.code
    with db.transaction():
        db.execute(
            "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
            (f"{tenant}:{code}",),
        )
        row = db.execute(
            "SELECT spec FROM factory_versions WHERE tenant = %s AND code = %s "
            "ORDER BY version DESC LIMIT 1",
            (tenant, code),
        ).fetchone()
        latest = _row_spec(row) if row else _default(code)
        if change.base.version != latest["version"] or change.base.digest != latest["digest"]:
            raise _conflict("stale base")
        if (change.mode, change.pool, change.repairs, change.minutes) == (
            latest["mode"], latest["pool"], latest["repairs"], latest["minutes"]
        ):
            raise HTTPException(status_code=400, detail="no-op change")
        spec = _spec(
            code, latest["version"] + 1,
            change.mode, change.pool, change.repairs, change.minutes,
        )
        db.execute(
            "INSERT INTO factory_versions (tenant, code, version, spec) "
            "VALUES (%s, %s, %s, %s)",
            (tenant, code, spec["version"], Jsonb(spec)),
        )
    return spec


def _check_task(spec: dict, v: dict) -> None:
    browser = spec["mode"] == "browser"
    if browser != (v.get("field_id") == "nextTask"):
        raise _conflict("mode/field_id mismatch")
    if not browser and v.get("blueprint"):
        raise _conflict("replay excludes blueprint tasks")
    if v.get("pool_id") != spec["pool"]:
        raise _conflict("pool mismatch")
    if v.get("repair") is not (spec["repairs"] == 1):
        raise _conflict("repair mismatch")


def pin(db, tenant: str, ref: Ref, v: dict) -> dict:
    spec = next(
        (
            s for s in history(db, tenant)
            if s["code"] == ref.code
            and s["version"] == ref.version
            and s["digest"] == ref.digest
        ),
        None,
    )
    if spec is None:
        raise HTTPException(status_code=404, detail="spec not found")
    _check_task(spec, v)
    v["factory"] = spec
    return v


def enforce(v: dict) -> None:
    spec = v.get("factory")
    if spec is None:
        return
    if not isinstance(spec, dict) or set(spec) != SPEC_KEYS:
        raise _conflict("invalid factory spec")
    if spec["digest"] != _digest(spec):
        raise _conflict("digest mismatch")
    code = spec["code"]
    if code not in NAMES or spec["name"] != NAMES[code]:
        raise _conflict("name mismatch")
    if type(spec["version"]) is not int or spec["version"] < 1:
        raise _conflict("bad version")
    if spec["mode"] not in MODES or spec["pool"] not in POOLS:
        raise _conflict("unapproved profile")
    if type(spec["repairs"]) is not int or spec["repairs"] not in REPAIRS:
        raise _conflict("bad repairs")
    if type(spec["minutes"]) is not int or spec["minutes"] not in MINUTES:
        raise _conflict("bad minutes")
    if spec["budget"] != 2 + spec["repairs"]:
        raise _conflict("bad budget")
    if spec["failure"] != ("stop" if spec["repairs"] == 0 else "repair_once"):
        raise _conflict("bad failure")
    if spec["stages"] != STAGES:
        raise _conflict("bad stages")
    _check_task(spec, v)
    if "budget" in v and v["budget"] != spec["budget"]:
        raise _conflict("budget mismatch")
    spent = v.get("spent", 0)
    if isinstance(spent, bool) or not isinstance(spent, (int, float)) or spent > spec["budget"]:
        raise _conflict("spent exceeds budget")

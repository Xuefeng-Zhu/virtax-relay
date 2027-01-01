"""Local project briefs and acceptance checks on Fleet's existing coding jobs.

Only the fixed controller implementations ever receive example inputs. The
goal is descriptive text and never enters the guest, model or CI request.
All submitted and observed fixture data is validated fail-closed: missing or
malformed fields raise Conflict, and only the closed catalog of built-in
fixture strategies is ever executed.
"""

import re
from collections.abc import Callable
from functools import cache
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from . import workload
from .compute import CloudManifest
from .controller import Conflict
from .jobs import CANDIDATES, Action, proposals
from .template_rules import digest

PROJECTS = {"synthetic/timers": "duration", "synthetic/parking": "fee"}
BASE = {"duration": "baseline", "fee": workload.INITIAL_FEE}
BRANCH_NAMES = frozenset({"main", *CANDIDATES})
REVIEW_ACTIONS = ("select", "approve", "publish")
STATE_KEYS = ("source", "sha256", "tests", "total", "passed")


class Example(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")

    input: str = Field(pattern=r"^[A-Za-z0-9]{1,32}$")
    expected: str = Field(pattern=r"^(0|[1-9][0-9]{0,39}|ValueError)$")


class Brief(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")

    project: Literal["synthetic/timers", "synthetic/parking"]
    goal: str = Field(min_length=1, max_length=240, pattern=r"^[^\p{C}\p{Zl}\p{Zp}]+$")
    examples: list[Example] = Field(min_length=1, max_length=5)

    @field_validator("goal")
    @classmethod
    def single_line(cls, text: str) -> str:
        if not text.strip():
            raise ValueError("Describe the requested change")
        return text.strip()

    @model_validator(mode="after")
    def validate_examples(self) -> "Brief":
        if len({e.input for e in self.examples}) != len(self.examples):
            raise ValueError("Each acceptance input must be unique")
        if self.project == "synthetic/parking":
            for e in self.examples:
                if not re.fullmatch(r"0|[1-9][0-9]{0,3}", e.input) or int(e.input) > 1440:
                    raise ValueError("Parking minutes must be an integer from 0 to 1440")
                if e.expected == "ValueError":
                    raise ValueError("Enter a parking fee in cents")
        return self


def _is_int(value: Any) -> bool:
    # JSON booleans must not pass as counts (True == 1 in Python).
    return isinstance(value, int) and not isinstance(value, bool)


def _fixture_catalog() -> frozenset[str]:
    # The closed set of built-in fixture strategies: the project baselines
    # plus what the controller itself proposes for the fixture model.
    # Nothing submitted by a guest or read from a branch can extend it.
    strategies = {BASE["duration"], BASE["fee"]}
    strategies.update(item["strategy"] for item in proposals({"task": "duration"}))
    strategies.update(
        "fee:" + item["expression"] for item in proposals({"task": "fee", "model": "fixture"})
    )
    return frozenset(strategies)


TRUSTED_STRATEGIES = _fixture_catalog()


class FactoryManifest(CloudManifest):
    brief: Brief | None = None

    @model_validator(mode="before")
    @classmethod
    def project_defaults(cls, data: Any) -> Any:
        # Project briefs always run as one standard-budget job.
        if isinstance(data, dict) and data.get("brief") is not None:
            data = dict(data)
            data.setdefault("budget", 1)
            data.setdefault("deadline_seconds", 600)
        return data

    @model_validator(mode="after")
    def supported_project(self) -> "FactoryManifest":
        if self.brief and (
            self.task != PROJECTS[self.brief.project]
            or self.model != "fixture"
            or self.priority is not None
            or not _is_int(self.pool_generation)
            or self.budget != 1
            or self.deadline_seconds != 600
        ):
            raise ValueError("Choose the matching fixture, current pool grant and standard dispatch")
        return self

    def resolve(self) -> dict[str, Any]:
        manifest = super().resolve()
        if self.brief:
            brief = manifest.get("brief")
            base = BASE.get(self.task)
            if not isinstance(brief, dict) or base is None:
                raise Conflict("Project brief is missing from the resolved manifest")
            manifest.update(
                spec_sha256=digest(brief),
                base_sha256=trusted(base)[0]["sha256"],
            )
        return manifest


@cache
def trusted(strategy: str) -> tuple[dict[str, Any], Callable[[Any], Any]]:
    # Only strategies from the closed built-in catalog are ever executed.
    # Never parse a branch's source as Python or evaluate a fee expression
    # taken from submitted data.
    if strategy not in TRUSTED_STRATEGIES:
        raise Conflict("Unknown fixture strategy")
    try:
        implementation = (
            workload._fee_function(strategy[4:])
            if strategy.startswith("fee:")
            else workload._CANDIDATES[strategy]
        )
        reference = workload.execute(strategy)
    except (KeyError, ValueError):
        raise Conflict("Unknown fixture strategy") from None
    return reference, implementation


def check_branch(
    branch: dict[str, Any], spec: Brief, task: str, variants: dict[str, str]
) -> dict[str, Any]:
    if not isinstance(branch, dict):
        raise Conflict("Malformed branch record")
    name = branch.get("name")
    if not isinstance(name, str) or name not in BRANCH_NAMES:
        raise Conflict("Branch is outside the project fixture")
    state = branch.get("state")
    if not isinstance(state, dict):
        raise Conflict("Branch state is missing or malformed")
    strategy = state.get("strategy")
    if not isinstance(strategy, str) or strategy not in TRUSTED_STRATEGIES:
        raise Conflict("Branch is outside the project fixture")
    # At fork or after rewind a candidate can still contain the unmodified
    # base; only the base or this branch's own proposed strategy is valid.
    if strategy != BASE[task] and strategy != variants.get(name):
        raise Conflict("Branch is outside the project fixture")
    reference, implementation = trusted(strategy)
    for key in STATE_KEYS:
        if key not in state or not workload.same_state(state[key], reference[key]):
            raise Conflict("Branch no longer matches its tested implementation")
    branch_id = branch.get("id")
    if not isinstance(branch_id, str) or not branch_id:
        raise Conflict("Branch record is missing its id")
    checks = []
    for example in spec.examples:
        try:
            actual = str(implementation(int(example.input) if task == "fee" else example.input))
        except ValueError:
            actual = "ValueError"
        checks.append(dict(**example.model_dump(), actual=actual, ok=actual == example.expected))
    return dict(
        branch_id=branch_id,
        passed=sum(c["ok"] for c in checks),
        total=len(checks),
        checks=checks,
    )


def _proposed_variants(manifest: dict[str, Any], task: str) -> dict[str, str]:
    # Proposals come from the controller's own catalog, never from branch
    # data, so the resulting strategies are trusted built-ins.
    try:
        items = proposals(manifest)
        variants = {}
        for name, item in zip(CANDIDATES, items, strict=True):
            if not isinstance(item, dict):
                raise ValueError("malformed proposal")
            raw = item.get("strategy") if task == "duration" else item.get("expression")
            if not isinstance(raw, str):
                raise ValueError("malformed proposal")
            strategy = raw if task == "duration" else "fee:" + raw
            if strategy not in TRUSTED_STRATEGIES:
                raise ValueError("untrusted proposal")
            variants[name] = strategy
    except ValueError:
        raise Conflict("Project proposals are malformed") from None
    return variants


def acceptance(manifest: dict[str, Any], branches: list[dict[str, Any]]) -> dict[str, Any]:
    if not isinstance(manifest, dict) or not isinstance(branches, list):
        raise Conflict("Malformed project state")
    try:
        spec = Brief.model_validate(manifest.get("brief"))
    except ValueError:
        raise Conflict("Invalid project brief") from None
    task = PROJECTS[spec.project]
    spec_sha256 = digest(spec.model_dump())
    base_sha256 = trusted(BASE[task])[0]["sha256"]
    if (
        manifest.get("task") != task
        or manifest.get("workspace") != spec.project
        or manifest.get("model") != "fixture"
        or manifest.get("budget") != 1
        or manifest.get("deadline_seconds") != 600
        or manifest.get("spec_sha256") != spec_sha256
        or manifest.get("base_sha256") != base_sha256
    ):
        raise Conflict("Project brief or starting revision changed")
    variants = _proposed_variants(manifest, task)
    return dict(
        spec_sha256=spec_sha256,
        base_sha256=base_sha256,
        branches=[check_branch(b, spec, task, variants) for b in branches],
    )


class FactoryAction(Action):
    def command(self, db, job):
        # Fleet.post has already revalidated the actor, locked this job and
        # checked available actions. Keep the original binding checks too.
        try:
            manifest = job["manifest"]
        except (KeyError, TypeError):
            raise Conflict("Malformed job record") from None
        if not isinstance(manifest, dict):
            raise Conflict("Malformed job record") from None
        if "brief" not in manifest or self.action not in REVIEW_ACTIONS:
            return super().command(db, job)
        if manifest["brief"] is None:
            raise Conflict("Invalid project brief") from None
        try:
            allowed = job["allowed"]
        except (KeyError, TypeError):
            raise Conflict("Malformed job record") from None
        if not allowed:
            raise Conflict("Review the current policy and tested branch before continuing")
        # Validate all observed fixture data before the inherited select
        # command consumes the candidate state, so missing or malformed
        # fields fail closed with Conflict instead of server errors.
        candidate = self._candidate(db, job)
        result = acceptance(manifest, [candidate])["branches"][0]
        if result["passed"] != result["total"]:
            raise Conflict("Every project acceptance example must pass before delivery")
        return super().command(db, job)

    def _candidate(self, db, job) -> dict[str, Any]:
        try:
            run_id = job["run_id"]
        except (KeyError, TypeError):
            raise Conflict("Malformed job record") from None
        row = db.execute(
            """SELECT id,name,state FROM branches
               WHERE run_id=%s AND id=%s AND generation=%s AND phase='running'""",
            (run_id, self.branch_id, self.generation),
        ).fetchone()
        if row is None:
            raise Conflict("Review the current policy and tested branch before continuing")
        try:
            candidate = dict(row)
        except (TypeError, ValueError):
            raise Conflict("Malformed candidate record") from None
        state = candidate.get("state")
        if candidate.get("name") not in CANDIDATES or not isinstance(state, dict):
            raise Conflict("Review the current policy and tested branch before continuing")
        if (
            not isinstance(state.get("strategy"), str)
            or not isinstance(state.get("sha256"), str)
            or not _is_int(state.get("passed"))
            or not _is_int(state.get("total"))
            or state["passed"] != state["total"]
            or state["sha256"] != self.artifact_sha256
        ):
            raise Conflict("Review the current policy and tested branch before continuing")
        return candidate

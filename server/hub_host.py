"""Generation-fenced nonproduction hosting for a single environment per manager."""

import copy
from dataclasses import dataclass, field

from .hub_build import digest, revision


class HostingError(RuntimeError):
    pass


class Unhealthy(HostingError):
    """Failed readiness is a definitive rejection before an API route change."""


def require(ok, reason):
    if not ok:
        raise HostingError(reason)


@dataclass(frozen=True)
class HostIntent:
    operation_id: str
    project_id: str
    environment_id: str
    generation: int
    actor_id: str
    lease: str = field(repr=False)


class HostManager:
    """Caller serializes a durable state per environment. Guard must recheck the operation lease."""

    def __init__(self, runtime, *, state, journal, guard, verify=None):
        self.runtime, self.state = runtime, state
        self.journal, self.guard = journal, guard
        self.verify = verify
        state.setdefault("operations", {})
        state.setdefault("bases", {})

    def _check(self, op, action):
        scope = (op.project_id, op.environment_id, op.generation)
        require(
            all(scope)
            and type(op.generation) is int
            and op.generation > 0
            and op.actor_id
            and op.operation_id
            and op.lease
            and scope == self.runtime.scope
            and tuple(self.state.get("scope", scope)) == scope,
            "Environment scope or generation changed",
        )
        require(self.guard(op, action) is True, "Authorization or lease expired")
        self.state["scope"] = list(scope)

    def _begin(self, op, action, spec):
        self._check(op, action)
        key = digest([action, spec, op.actor_id])
        operations = self.state["operations"]
        row = operations.get(op.operation_id)
        if row is not None:
            require(row["key"] == key, "Operation reused with changed inputs")
            return row
        require(all("result" in r for r in operations.values()), "Reconcile pending operation first")
        row = {"key": key, "action": action}
        operations[op.operation_id] = row
        self.journal(op, "before:" + action, self.state)
        return row

    def _finish(self, op, row, result):
        row["result"] = copy.deepcopy(result)
        self.journal(op, "after:" + row["action"], self.state)
        return copy.deepcopy(result)

    def _live(self, op, rev):
        self._check(op, "inspect")
        actual = self.runtime.inspect(rev)
        require(
            actual["target"] == self.runtime.target(rev) == self.runtime.read_route(),
            "Route changed during inspection",
        )
        if self.verify is not None and not self.verify(actual, rev):
            raise Unhealthy("Running services do not match the approved release")
        require(
            actual["ready"] is True
            and set(actual["services"]) == set(rev["services"])
            and all(item["ready"] is True for item in actual["services"].values()),
            "Incomplete readiness",
        )
        return {
            **actual,
            "revision_id": rev["id"],
            "generation": op.generation,
            "environment_id": op.environment_id,
            "project_id": op.project_id,
        }

    def ensure(self, op, rev):
        require(revision(rev["services"]) == rev, "Invalid revision digest")
        self._check(op, "ensure")
        require(self.state.get("revision", rev) == rev, "Use deploy for a live change")
        row = self._begin(op, "ensure", rev["digest"])
        if "result" in row:
            return self._live(op, rev)
        self._check(op, "start")
        self.runtime.ensure(rev)
        result = self._live(op, rev)
        self.state["revision"] = copy.deepcopy(rev)
        return self._finish(op, row, result)

    def inspect(self, op):
        self._check(op, "inspect")
        return self._live(op, self.state["revision"])

    def _switch(self, op, source, target):
        try:
            self.runtime.switch(source, target)
        except (TimeoutError, ConnectionError):
            # The write may have committed. Continue only on this lease and an
            # exact route read-back, without issuing another route write.
            self._check(op, "inspect")
            if self.runtime.read_route() != target:
                raise
        require(self.runtime.read_route() == target, "Route not confirmed")

    def _discard(self, op, action, active, inactive):
        self._check(op, action)
        require(self.runtime.read_route() == active, "Route changed before drain")
        self.runtime.discard(inactive)

    def deploy(self, op, rev):
        require(revision(rev["services"]) == rev, "Invalid revision digest")
        self._check(op, "deploy")
        old = self.state["revision"]
        require(
            set(rev["services"]) == set(old["services"])
            and sum(spec != old["services"][name] for name, spec in rev["services"].items()) <= 1,
            "Roll out one existing service at a time",
        )
        row = self._begin(op, "deploy", rev["digest"])
        if "result" in row:
            return copy.deepcopy(row["result"])
        source, target = self.runtime.target(old), self.runtime.target(rev)
        current = self.runtime.read_route()
        require(current in (source, target), "Unexpected live route")
        if source == target:
            return self._finish(op, row, self._live(op, rev))
        if current == source:
            try:
                self._check(op, "prepare")
                self.runtime.prepare(rev)
            except Unhealthy:
                result = self._live(op, old)
                self._discard(op, "discard", source, target)
                return self._finish(op, row, {**result, "rejected": rev["id"]})
            self.journal(op, "before:switch", self.state)
            self._check(op, "switch")
            self._switch(op, source, target)
        # A lost reply after the switch reaches this same path without switching twice.
        require(self.runtime.read_route() == target, "Route not confirmed")
        self.journal(op, "after:switch", self.state)
        try:
            result = self._live(op, rev)
        except Unhealthy:
            self._check(op, "rollback")
            self._switch(op, target, source)
            result = {**self._live(op, old), "rejected": rev["id"]}
            self._discard(op, "discard", source, target)
            return self._finish(op, row, result)
        self._discard(op, "drain", target, source)
        self.state["revision"] = copy.deepcopy(rev)
        return self._finish(op, row, result)

    def restart(self, op, service):
        require(service in self.state["revision"]["services"], "Unknown service")
        row = self._begin(op, "restart", service)
        if "result" in row:
            return copy.deepcopy(row["result"])
        if "started" not in row:
            row["started"] = self.runtime.started(service)
            self.journal(op, "before:restart-service", self.state)
        self._check(op, "restart-service")
        if self.runtime.started(service) == row["started"]:
            self.runtime.restart(service)
        require(self.runtime.started(service) != row["started"], "Restart not observed")
        return self._finish(op, row, self.inspect(op))

    def logs(self, op, service):
        if (op.project_id, op.environment_id, op.generation) != self.runtime.scope:
            return []
        self._check(op, "logs")
        require(service in self.state["revision"]["services"], "Unknown service")
        return [
            {
                **record,
                "project_id": op.project_id,
                "environment_id": op.environment_id,
                "generation": op.generation,
                "service": service,
            }
            for record in self.runtime.logs(service)
        ]

    def publish_base(self, op, version, point):
        """The runtime verifies provenance and returns only safe, reproducible seed references."""
        self._check(op, "publish-base")
        rev = self.state["revision"]
        self._live(op, rev)
        require(
            type(version) is int and version > 0 and point["revision_id"] == rev["id"],
            "Invalid base version or revision",
        )
        require(self.runtime.verify_point(point, rev) is True, "Untrusted or nondevelopment Point")
        body = {
            "project_id": op.project_id,
            "version": version,
            "revision": copy.deepcopy(rev),
            "point_id": point["point_id"],
            "kind": point["kind"],
            "seed": point["seed"],
        }
        base = {**body, "digest": digest(body)}
        key = str(version)
        require(self.state["bases"].get(key, base) == base, "Immutable base already exists")
        row = self._begin(op, "publish-base", base["digest"])
        if "result" in row:
            return copy.deepcopy(row["result"])
        self._check(op, "recommend")
        self.state["bases"][key] = base
        self.state["recommended"] = key
        return self._finish(op, row, base)

    def recommended(self, project_id):
        if self.runtime.scope[0] != project_id:
            return None
        return copy.deepcopy(self.state["bases"].get(self.state.get("recommended")))

"""Build an approved project outside its VM, then start a synthetic Development Base.

The source reader uses repository-relative paths. The isolated compiler consumes only
the selected directory. The runtime resolves immutable images and reports the versions
it actually observed. Only the platform in base.Publisher may create the checkpoint.
"""

import subprocess
from copy import deepcopy
from types import SimpleNamespace

from ..hub_build import BuildError, authorize_source, build_key, check, revision, tree_digest
from ..hub_delivery import DeliveryError
from . import sources
from .identity import Problem, require
from .jobs import Unbuilt
from .runtime import Journal, _deployed
from .workspace import WorkspaceError


def _directory(paths, directory):
    prefix = "" if directory == "." else directory + "/"
    check(paths and all(path.startswith(prefix) for path in paths), "Source outside service directory")
    return {path.removeprefix(prefix): data for path, data in paths.items()}


def _proof(record, source, sha):
    inputs = record["inputs"]
    check(
        record["exit_code"] == 0
        and inputs["source"] == source
        and inputs["commit"] == sha
        and record["key"] == build_key(**inputs),
        "Wrong build inputs",
    )
    return dict(key=record["key"], tree=inputs["tree_sha256"], image=record["image"]["digest"])


class ProjectBuilder:
    """One trusted service profile, compiler and isolated runtime per worker.

    The profile maps (catalog by name, immutable images by name) to a complete
    service specification. Share a build only via explicit service -> producer
    mappings, e.g. a cron job running another command in the API image.
    """

    def __init__(self, database, read_base, compiler, profile, runtime, *, reuse=None):
        self.database = database
        self.registry = sources.Registry(database)
        self.read_base = read_base
        self.compiler = compiler
        self.profile = profile
        self.runtime = runtime
        self.reuse = dict(reuse or {})

    def _catalog(self, op):
        require(
            op["kind"] in ("base_init", "base") and op["intent"].get("base_inputs"),
            409,
            "source",
            "A bound Base operation is required",
        )
        self.registry(op)
        with self.database.connect() as db, db.transaction():
            services = sources.check_base_catalog(db, op)
        return {svc["name"]: svc for svc in services.values()}

    def _plan(self, op, *, saved=None, guard=None):
        catalog = self._catalog(op)
        commits, builds, images = {}, {}, {}
        inputs = op["intent"]["base_inputs"]
        for name, svc in catalog.items():
            sid = svc["id"]
            config = svc["source"]
            if config["type"] == "image":
                images[name] = config["image"]
            elif config["type"] == "github":
                commits[sid] = inputs[sid]["sha"]
                if name in self.reuse:
                    continue

                def scope(service_id=sid):
                    if guard is not None:
                        guard()
                    return self.registry(op, service_id=service_id)

                access = scope()
                source = authorize_source(access["source"], access)
                if saved is None:
                    sha, paths = self.read_base(op, sid)
                    check(sha == commits[sid], "Wrong service revision")
                    files = _directory(paths, source["directory"])
                    tree = tree_digest(files)
                    authorize_source(source, scope())
                    record = self.compiler.build(dict(source), sha, files, scope)
                    check(record["inputs"]["tree_sha256"] == tree, "Wrong service tree")
                else:
                    record = self.compiler.inspect(saved["builds"][name]["key"])
                builds[name] = _proof(record, source, commits[sid])
                images[name] = builds[name]["image"]
        for name, producer in self.reuse.items():
            check(name in catalog and producer in builds, "Unknown image producer")
            child, parent = catalog[name], catalog[producer]
            check(
                child["source"] == parent["source"]
                and child["config"].get("build") == parent["config"].get("build")
                and commits[child["id"]] == commits[parent["id"]],
                "Different service inputs",
            )
            images[name] = images[producer]
        release = revision(self.profile(deepcopy(catalog), dict(images)))
        expected = release["services"]
        check(
            expected.keys() == catalog.keys()
            and all(expected[k]["image"] == image for k, image in images.items()),
            "Service profile changed",
        )
        return dict(
            operation_id=op["id"],
            digest=op["digest"],
            generation=op["generation"],
            source_commits=commits,
            builds=builds,
            release=release,
        )

    @staticmethod
    def _observed(op, plan, actual):
        check(
            isinstance(actual, dict)
            and actual.get("operation_id") == op["id"]
            and actual.get("environment_id") == op["environment_id"]
            and actual.get("generation") == op["generation"]
            and _deployed(actual, plan["release"]),
            "Unverified Base runtime",
        )
        return dict(
            operation_id=op["id"],
            machine_id=actual["machine_id"],
            commit_sha=op["intent"]["commit_sha"],
            source_commits=plan["source_commits"],
            services=plan["release"]["services"],
            ready=actual["ready"],
            isolated=actual["isolated"],
            synthetic_only=actual["synthetic_only"],
            production_access=actual["production_access"],
        )

    def _journal(self, op, guard):
        return Journal(self.database, op, "base-build/" + op["id"], guard)

    def build(self, op, guard):
        guard()
        journal = self._journal(op, guard)
        check(journal.version is None, "Base already dispatched")
        try:
            plan = self._plan(op, guard=guard)
        except (BuildError, Problem, DeliveryError, WorkspaceError, OSError, subprocess.SubprocessError):
            # Source and isolated compiler failures precede runtime dispatch.
            raise Unbuilt("Base compilation failed") from None
        journal(SimpleNamespace(operation_id=op["id"]), "base.images.verified", plan)
        guard()
        actual = self.runtime.start(op, deepcopy(plan["release"]), guard)
        guard()
        return self._observed(op, plan, actual)

    def lookup(self, op):
        saved = self._journal(op, None).state
        if not saved:
            return None
        plan = self._plan(op, saved=saved)
        check(plan == saved, "Base images or profile changed")
        actual = self.runtime.lookup(op, deepcopy(plan["release"]))
        return None if actual is None else self._observed(op, plan, actual)

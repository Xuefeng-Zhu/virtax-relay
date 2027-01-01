"""Northwind source, build and release contracts. These functions perform no I/O."""

import hashlib
import json
import re

PG = "postgres@sha256:84962f84a57fd2e6333de040999ad81cb6497e10bbf428579955fec06c5db325"
REDIS = "redis@sha256:7f7d30b7fdd09467bac58198a1f166dd69789d348d4fe859cccb20e0cf287fbe"
REDIS_COMMAND = ["sh", "-c", 'exec redis-server --requirepass "$REDISCLI_AUTH"']
IMAGE = re.compile(r"(?:[a-z0-9][a-z0-9./_:-]*@)?sha256:[0-9a-f]{64}")
SERVICE_NAME = re.compile(r"[A-Za-z][A-Za-z0-9-]{0,62}")
SERVICES = {"web", "api", "worker", "cron", "pg", "redis"}
REPOSITORIES = {
    "api": (1520348513, "Xuefeng-Zhu/relay-lab-northwind-api"),
    "web": (1520348440, "Xuefeng-Zhu/relay-lab-northwind-web"),
}
BASE = "python:3.12-slim@sha256:d348349087e79cfc52b4a3eda389c62ff9cee8f71f01cafb9e0f4e3e7eb70c14"


class BuildError(ValueError):
    pass


def check(ok, message):
    if not ok:
        raise BuildError(message)


def digest(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def source_for(service, project_id, installation_id, generation, *, branch="main", directory="."):
    repo_id, repo = REPOSITORIES[service]
    return dict(
        service=service,
        project_id=project_id,
        installation_id=installation_id,
        kind="github",
        repo=repo,
        repo_id=repo_id,
        generation=generation,
        branch=branch,
        directory=directory,
    )


def valid_branch(branch):
    return (
        isinstance(branch, str)
        and re.fullmatch("[A-Za-z0-9][A-Za-z0-9_./-]{0,127}", branch) is not None
        and ".." not in branch
        and not branch.endswith(("/", "."))
        and "//" not in branch
        and all(not part.startswith(".") and not part.endswith(".lock") for part in branch.split("/"))
    )


def valid_directory(directory):
    return isinstance(directory, str) and (
        directory == "." or re.fullmatch("[a-zA-Z0-9_-]+(/[a-zA-Z0-9_-]+)*", directory) is not None
    )


def authorize_source(source, grant, *, repair=False):
    """Call with a fresh trusted installation scope, never with a client-supplied grant."""
    check(isinstance(source, dict) and isinstance(grant, dict), "Source binding required")
    project = source.get("project_id")
    service = source.get("service")
    check(isinstance(project, str) and project and project == grant.get("project_id"), "Wrong project")
    check(grant.get("active") is True, "Revoked grant")
    if source.get("kind") == "image":
        check(not repair, "Image-only services cannot open repair PRs")
        check(
            isinstance(service, str)
            and SERVICE_NAME.fullmatch(service)
            and set(source) == {"kind", "project_id", "service", "image"}
            and IMAGE.fullmatch(source.get("image", "")),
            "Invalid image source",
        )
        return dict(source)
    check(
        source.get("kind") == "github"
        and isinstance(service, str)
        and re.fullmatch("[a-zA-Z0-9_-]+", service),
        "Unsupported repository source",
    )
    installation = grant.get("installation_id")
    sequence = grant.get("generation")
    check(
        type(installation) is int and installation > 0 and type(sequence) is int and sequence > 0,
        "Invalid installation",
    )
    branch, directory = source.get("branch"), source.get("directory")
    check(valid_branch(branch), "Invalid branch")
    check(valid_directory(directory), "Invalid source directory")
    repo, repo_id = source.get("repo"), source.get("repo_id")
    check(
        isinstance(repo, str)
        and re.fullmatch(r"[\w.-]+/[\w.-]+", repo, re.ASCII)
        and all(part not in (".", "..") for part in repo.split("/"))
        and type(repo_id) is int
        and repo_id > 0,
        "Invalid repository identity",
    )
    expected = dict(
        service=service,
        project_id=project,
        installation_id=installation,
        kind="github",
        repo=repo,
        repo_id=repo_id,
        generation=sequence,
        branch=branch,
        directory=directory,
    )
    check(source == expected, "Unexpected source mapping or grant generation")
    scoped = grant.get("repositories")
    check(
        isinstance(scoped, list)
        and scoped.count(
            {
                "repo": source["repo"],
                "repo_id": source["repo_id"],
                "branch": branch,
                "directory": directory,
            }
        )
        == 1,
        "Outside installation scope",
    )
    if repair:
        check(
            grant.get("write_repo_id") == source["repo_id"], "Task is not authorized for this repository"
        )
    return expected


def checkout(source, grant_reader, fetch):
    """The adapter must read the pinned commit and return a canonical file map for the bound directory."""
    bound = authorize_source(source, grant_reader())
    check(bound["kind"] == "github", "Source mapping required")
    commit, files = fetch(dict(bound))
    authorize_source(bound, grant_reader())
    check(isinstance(commit, str) and re.fullmatch("[a-f0-9]{40}", commit), "Missing commit SHA")
    tree_digest(files)
    return commit, dict(files)


def tree_digest(files):
    check(isinstance(files, dict) and files, "Empty source tree")
    for path, content in files.items():
        check(
            isinstance(content, bytes)
            and isinstance(path, str)
            and re.fullmatch(r"[a-zA-Z0-9_.-]+", path)
            and path not in (".", ".."),
            "Unsafe source file",
        )
    return digest({path: hashlib.sha256(data).hexdigest() for path, data in files.items()})


def build_key(source, commit, tree_sha256, *, platform, recipe_sha256, dependencies):
    check(isinstance(commit, str) and re.fullmatch("[a-f0-9]{40}", commit), "Missing commit SHA")
    check(platform in ("linux/arm64", "linux/amd64"), "Unsupported build target")
    check(
        all(
            re.fullmatch("[a-f0-9]{64}", x) for x in (tree_sha256, recipe_sha256, *dependencies.values())
        ),
        "Missing input digest",
    )
    return digest(
        dict(
            source=source,
            commit=commit,
            tree_sha256=tree_sha256,
            platform=platform,
            base=BASE,
            recipe_sha256=recipe_sha256,
            dependencies=dependencies,
        )
    )


def northwind_services(images, api_version=41):
    check(type(api_version) is int and api_version in (41, 42, 43), "Unknown API version")
    creds = {"PGPASSWORD": "secret://orders-pg/1", "QUEUE_PASSWORD": "secret://orders-redis/1"}

    def service(image, *, deps=(), command=(), refs=None, migrations=()):
        return dict(
            image=image,
            depends_on=list(deps),
            command=list(command),
            config_refs=refs or {},
            migrations=list(migrations),
        )

    return {
        "pg": service(
            PG,
            refs={
                "POSTGRES_USER": "config://pg-user/orders",
                "POSTGRES_PASSWORD": creds["PGPASSWORD"],
            },
        ),
        "redis": service(REDIS, command=REDIS_COMMAND, refs={"REDISCLI_AUTH": creds["QUEUE_PASSWORD"]}),
        "api": service(
            images["api"],
            deps=("pg", "redis"),
            migrations=("orders-v1",),
            refs=creds | {"API_VERSION": f"config://api-version/{api_version}"},
        ),
        "cron": service(
            images["api"],
            deps=("api", "pg", "redis"),
            command=("python", "-B", "-u", "cron.py"),
            refs=creds | {"API_VERSION": "config://api-version/41"},
        ),
        "worker": service(images["worker"], deps=("api",)),
        "web": service(images["web"], deps=("api",)),
    }


def revision(services):
    """Hash a detached snapshot. Launch and migration order matter. Dependency set order does not."""
    check(
        isinstance(services, dict)
        and services
        and all(isinstance(name, str) and SERVICE_NAME.fullmatch(name) for name in services),
        "Invalid service inventory",
    )
    normalized = {}
    for name, item in sorted(services.items()):
        check(
            isinstance(item, dict)
            and item.keys()
            == {
                "image",
                "command",
                "depends_on",
                "migrations",
                "config_refs",
            },
            f"Invalid fields for {name}",
        )
        check(isinstance(item["image"], str) and IMAGE.fullmatch(item["image"]), "Unpinned image")
        refs = item["config_refs"]
        check(
            isinstance(refs, dict)
            and all(
                isinstance(k, str)
                and re.fullmatch("[A-Z][A-Z0-9_]*", k)
                and isinstance(v, str)
                and re.fullmatch("(config|secret)://[a-z0-9-]+/[A-Za-z0-9._-]+", v)
                for k, v in refs.items()
            ),
            "Expected versioned configuration references",
        )
        for field in ("command", "migrations", "depends_on"):
            check(
                isinstance(item[field], list)
                and all(isinstance(v, str) and v and "\x00" not in v for v in item[field]),
                f"Invalid {field}",
            )
        deps = item["depends_on"]
        check(
            len(set(deps)) == len(deps) and set(deps) <= services.keys() - {name}, "Invalid dependency"
        )
        normalized[name] = dict(
            image=item["image"],
            config_refs=dict(sorted(refs.items())),
            depends_on=sorted(deps),
            command=list(item["command"]),
            migrations=list(item["migrations"]),
        )
    remaining = set(normalized)
    while remaining:
        ready = {name for name in remaining if remaining.isdisjoint(normalized[name]["depends_on"])}
        check(ready, "Dependency cycle")
        remaining -= ready
    checksum = digest(normalized)
    return {"id": "rev_" + checksum, "digest": checksum, "services": normalized}


def observed_revision(active):
    """Pin each running service to the manifest it came from during an interrupted rollout."""
    check(isinstance(active, dict) and active, "Missing live service")
    for item in active.values():
        check(
            set(item["services"]) == set(active) and revision(item["services"]) == item,
            "Modified revision",
        )
    observed = revision({name: active[name]["services"][name] for name in active})
    origins = {name: active[name]["id"] for name in sorted(active)}
    return {"actual": observed, "origins": origins, "mixed": len(set(origins.values())) > 1}

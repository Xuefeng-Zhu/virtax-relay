"""Isolated, source-only Northwind build. No user Dockerfiles, arbitrary CLI flags, pushes or ports."""

import base64
import gzip
import hashlib
import io
import json
import os
import re
import secrets
import subprocess
import tarfile
import tempfile
from pathlib import Path
from urllib.parse import quote
from urllib.request import urlopen

from .hub_build import (
    BASE,
    REPOSITORIES,
    BuildError,
    authorize_source,
    build_key,
    check,
    checkout,
    tree_digest,
)

FILES = {
    "api": {".dockerignore", "Dockerfile", "api.py", "cron.py"},
    "web": {".dockerignore", "Dockerfile", "web.py"},
}
WHEELS = {
    "psycopg/3.3.3": "f96525a72bcfade6584ab17e89de415ff360748c766f0106959144dcbb38c698",
    "redis/5.2.1": "ee7e1056b9aea0f04c6c2ed59452947f34c4940ee025f5dd83e6a6418b6989e4",
    "typing-extensions/4.15.0": "f0fa19c6845758ab08074a0cfa8b7aecb71c999ca73d62883bc25cc018c4e548",
}
BINARY = {
    "linux/arm64": "5152d50798c2fa5bd9b68ec68eb68a1b71b95126c1d70adaa1a08cd5eefdc23d",
    "linux/amd64": "263a24f39f26e19ed7fc982d7859a36f17841b05bebad3eb47bb9cd2dd785351",
}


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def fetch_github(source, grant_reader):
    """Check the current binding before every read. The CLI credential remains in the broker."""
    check(
        REPOSITORIES.get(source.get("service")) == (source.get("repo_id"), source.get("repo")),
        "CLI is restricted to the two authorized labs",
    )

    def read(suffix):
        authorize_source(source, grant_reader())
        route = "repos/" + source["repo"] + suffix
        reply = subprocess.run(
            ["gh", "api", "--hostname", "github.com", "--method", "GET", route],
            capture_output=True,
            timeout=30,
        )
        check(reply.returncode == 0, "GitHub read unavailable")
        return json.loads(reply.stdout)

    def fetch(bound):
        repo = read("")
        check(
            repo["id"] == bound["repo_id"]
            and repo["full_name"] == bound["repo"]
            and repo["private"] is True
            and repo["permissions"]["pull"] is True,
            "Repository changed",
        )
        commit = read("/branches/" + quote(bound["branch"], safe=""))["commit"]["sha"]
        check(re.fullmatch("[0-9a-f]{40}", commit), "Invalid commit")
        directory = "" if bound["directory"] == "." else "/" + bound["directory"]
        route = "/contents" + directory
        entries = read(route + "?ref=" + commit)
        check({e["name"] for e in entries} == FILES[bound["service"]], "Unexpected source paths")
        files = {}
        for item in entries:
            name = item["name"]
            check(item["type"] == "file" and item["size"] <= 131072, "Unexpected file")
            data = read(route + "/" + name + "?ref=" + commit)
            check(
                data["type"] == "file"
                and data.get("encoding") == "base64"
                and data["sha"] == item["sha"],
                "Unpinned source file",
            )
            raw = base64.b64decode(data["content"])
            check(len(raw) == item["size"], "Incomplete source file")
            files[name] = raw
        return commit, files

    return checkout(source, grant_reader, fetch)


def wheels(locks):
    """Public packages only, resolved outside the application build, pinned by wheel content."""
    result = {}
    for package, expected in locks.items():
        with urlopen(f"https://pypi.org/pypi/{package}/json", timeout=20) as response:
            files = json.load(response)["urls"]
        choice = next((f for f in files if f["digests"]["sha256"] == expected), None)
        check(
            choice
            and choice["url"].startswith("https://files.pythonhosted.org/packages/")
            and re.fullmatch(r"[A-Za-z0-9_.-]+\.whl", choice["filename"]),
            "Missing pinned wheel",
        )
        with urlopen(choice["url"], timeout=45) as response:
            raw = response.read(32 * 1024 * 1024)
        check(sha(raw) == expected, "Wheel digest mismatch")
        result["wheels/" + choice["filename"]] = raw
    return result


def recipe(name):
    check(name in FILES, "Unexpected build service")
    lines = [f"FROM {BASE}", "WORKDIR /app"]
    if name == "api":
        lines.append(
            "RUN --network=none --mount=type=bind,source=wheels,target=/wheels,ro "
            "python -m pip install --no-compile --no-cache-dir --no-index --no-deps "
            "--disable-pip-version-check /wheels/*.whl && python -m pip check"
        )
    lines += [
        "COPY *.py ./",
        "USER 65534",
        """RUN --network=none python -I -B -c "import ast,glob; [ast.parse(open(p).read()) for p in glob.glob('*.py')]" """.strip(),
        f'CMD ["python", "-B", "-u", "{name}.py"]',
    ]
    return ("\n".join(lines) + "\n").encode()


def context(name, files, packages):
    check(set(files) == FILES[name], "Unknown file in build context")
    included = {path: data for path, data in files.items() if path.endswith(".py")}
    included.update(packages)
    included["Dockerfile"] = recipe(name)
    buff = io.BytesIO()
    with tarfile.open(fileobj=buff, mode="w") as archive:
        for filename, data in sorted(included.items()):
            header = tarfile.TarInfo(filename)
            header.size = len(data)
            archive.addfile(header, io.BytesIO(data))
    return buff.getvalue()


def atomic(path, value):
    tmp = path.with_name("." + secrets.token_hex(12))
    tmp.write_text(json.dumps(value, sort_keys=True, indent=2) + "\n")
    tmp.replace(path)


def blob(layout, descriptor):
    value = descriptor["digest"]
    check(re.fullmatch("sha256:[0-9a-f]{64}", value), "Malformed image digest")
    data = (layout / "blobs" / "sha256" / value[7:]).read_bytes()
    check(len(data) == descriptor["size"] and sha(data) == value[7:], "OCI blob changed")
    return data


def verify_image(layout, descriptor, canary=None, *, platform=None):
    image = json.loads(blob(layout, descriptor))
    check(image["schemaVersion"] == 2 and image["layers"], "Invalid OCI manifest")
    config = blob(layout, image["config"])
    metadata = json.loads(config)
    check(isinstance(metadata, dict), "Invalid OCI config")
    actual = metadata.get("os"), metadata.get("architecture")
    check(
        actual in (("linux", "amd64"), ("linux", "arm64"))
        and (platform is None or "/".join(actual) == platform),
        "OCI platform mismatch",
    )
    check(metadata["config"]["User"] == "65534", "Expected unprivileged user")
    if canary:
        check(canary not in config, "Credential marker in OCI configuration")
    for part in image["layers"]:
        data = blob(layout, part)
        if canary:
            if data.startswith(b"\x1f\x8b"):
                data = gzip.decompress(data)
            check(canary not in data, "Credential marker in OCI layer")


def import_oci(layout, stream, *, allow_attestations=False):
    """Copy only content-addressed blobs into a private layout. Caller validates the image."""
    folder = layout / "blobs" / "sha256"
    folder.mkdir(parents=True, exist_ok=True)
    with tarfile.open(fileobj=stream) as archive:
        member = archive.getmember("index.json")
        check(member.isfile() and member.size <= (1 << 20), "Invalid OCI index")
        index = json.load(archive.extractfile(member))
        for item in archive:
            if not item.isfile() or not re.fullmatch("blobs/sha256/[0-9a-f]{64}", item.name):
                continue
            check(item.size <= (512 << 20), "OCI blob too large")
            data = archive.extractfile(item).read()
            check(sha(data) == item.name.split("/")[-1], "Invalid OCI content")
            target = folder / sha(data)
            if not target.exists():
                target.write_bytes(data)
    rows = index["manifests"]
    if allow_attestations and len(rows) > 1:
        key = "io.containerd.manifest.subject"
        images = [item for item in rows if key not in item.get("annotations", {})]
        check(
            len(images) == 1
            and all(
                item is images[0] or item["annotations"][key] == images[0]["digest"] for item in rows
            ),
            "Unexpected companion manifest",
        )
        rows = images
    check(len(rows) == 1, "Expected one target platform")
    return {k: rows[0][k] for k in ("digest", "size", "mediaType")}


def store_oci(layout, stream, canary, *, platform):
    descriptor = import_oci(layout, stream)
    verify_image(layout, descriptor, canary, platform=platform)
    return descriptor


def _dependencies(name, platform):
    return WHEELS | {"psycopg-binary/3.3.3": BINARY[platform]} if name == "api" else {}


class OfflineCompiler:
    """Admit an existing trusted Builder cache without Docker, network access or writes.

    inspect() verifies a cache entry. Only build() binds it to a currently
    authorized source tree. A miss requires a separate build on the compiler host.
    """

    def __init__(self, root, *, platform):
        check(isinstance(platform, str) and platform in BINARY, "Platform not pinned")
        self.platform = platform
        self.root = Path(root)
        self.layout = self.root / "oci"

    def inspect(self, key):
        """Verify a published result without starting Docker, downloading inputs or rebuilding."""
        check(isinstance(key, str) and re.fullmatch("[a-f0-9]{64}", key), "Invalid build key")
        try:
            return self._read(key)
        except BuildError:
            raise
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            raise BuildError("Missing or malformed build cache entry") from None

    def _read(self, key):
        record = json.loads((self.root / f"{key}.json").read_text())
        inputs = record["inputs"]
        name = inputs["source"]["service"]
        check(
            type(record["exit_code"]) is int
            and record["exit_code"] == 0
            and record["base"] == BASE
            and inputs["platform"] == self.platform
            and inputs["source"]["kind"] == "github"
            and inputs["recipe_sha256"] == sha(recipe(name))
            and inputs["dependencies"] == _dependencies(name, self.platform)
            and record["key"] == key == build_key(**inputs),
            "Cache input mismatch",
        )
        index = json.loads((self.layout / "index.json").read_text())
        annotation = {"org.opencontainers.image.ref.name": name + "-" + key}
        refs = [entry for entry in index["manifests"] if entry.get("annotations") == annotation]
        check(
            refs == [record["image"] | {"annotations": annotation}], "Missing or ambiguous cached image"
        )
        verify_image(self.layout, record["image"], platform=self.platform)
        return record

    def build(self, source, commit, files, grant_reader):
        bound = authorize_source(source, grant_reader())
        name = bound["service"]
        files = dict(files)
        check(bound["kind"] == "github" and set(files) == FILES.get(name), "Unsupported build")
        inputs = dict(
            source=bound,
            commit=commit,
            tree_sha256=tree_digest(files),
            dependencies=_dependencies(name, self.platform),
            platform=self.platform,
            recipe_sha256=sha(recipe(name)),
        )
        key = build_key(**inputs)
        if not (self.root / f"{key}.json").exists():
            return self._build_missing(key, inputs, files, grant_reader)
        record = self.inspect(key)
        check(record["inputs"] == inputs, "Cache input mismatch")
        authorize_source(bound, grant_reader())
        return record

    def _build_missing(self, key, inputs, files, grant_reader):
        raise BuildError("No matching offline build")


class Builder(OfflineCompiler):
    """Own a single-writer OCI layout. The pinned base may be fetched, outputs are never pushed."""

    def __init__(self, root, *, platform=None):
        check(
            platform is None or (isinstance(platform, str) and platform in BINARY), "Platform not pinned"
        )
        self.env = {k: os.environ[k] for k in ("PATH", "HOME", "DOCKER_CONTEXT") if k in os.environ}
        check(not os.environ.get("DOCKER_HOST"), "Local Docker only")
        endpoint = self.docker("context", "inspect", "-f", "{{.Endpoints.docker.Host}}")
        check(endpoint.startswith("unix:///"), "Local Docker socket required")
        target = platform or "linux/" + self.docker("version", "-f", "{{.Server.Arch}}")
        super().__init__(root, platform=target)
        check(
            re.search(r"^Driver:\s+docker$", self.docker("buildx", "inspect"), re.M),
            "Use a local builder",
        )
        self.packages = None
        self.layout.mkdir(parents=True, exist_ok=True)
        atomic(self.layout / "oci-layout", {"imageLayoutVersion": "1.0.0"})

    def docker(self, *args):
        return subprocess.check_output(["docker", *args], env=self.env, text=True, timeout=60).strip()

    def _build_missing(self, key, inputs, files, grant_reader):
        bound, deps = inputs["source"], inputs["dependencies"]
        name = bound["service"]
        if deps and self.packages is None:
            self.packages = wheels(deps)
        packages = self.packages if deps else {}
        check(
            sorted(sha(data) for data in packages.values()) == sorted(deps.values()), "Package mismatch"
        )
        authorize_source(bound, grant_reader())
        canary = os.environ.get("RELAY_BUILD_BROKER_CANARY", "").encode()
        tag = "relay-build-" + secrets.token_hex(8) + ":" + name
        # Never forward broker credentials, host files, repo recipes, build arguments or secrets.
        ctx = context(name, files, packages)
        reply = subprocess.run(
            [
                "docker",
                "buildx",
                "build",
                "--load",
                "--network=none",
                "--progress=plain",
                "--provenance=false",
                "--platform",
                self.platform,
                "--build-arg",
                "SOURCE_DATE_EPOCH=1704067200",
                "-t",
                tag,
                "-",
            ],
            input=ctx,
            env=self.env,
            capture_output=True,
            timeout=300,
        )
        log = reply.stdout + reply.stderr
        # Store only operation numbers and outcomes. Never persist source text from a failed parser.
        trace = [m.decode() for m in re.findall(rb"^#\d+ (?:DONE|CACHED|ERROR)\b", log, re.M)]
        record = {
            "key": key,
            "inputs": inputs,
            "base": BASE,
            "context_sha256": sha(ctx),
            "log_sha256": sha(log),
            "trace": trace,
            "exit_code": reply.returncode,
        }
        if reply.returncode:
            check(not canary or canary not in log, "Credential marker in failed build output")
            atomic(self.root / f"{key}.failed.json", record)
            raise BuildError("Isolated build failed")
        try:
            check(not canary or canary not in log, "Credential marker in build output")
            with tempfile.TemporaryFile() as saved:
                subprocess.run(
                    ["docker", "image", "save", tag], stdout=saved, env=self.env, check=True, timeout=120
                )
                saved.seek(0)
                record["image"] = store_oci(self.layout, saved, canary, platform=self.platform)
        finally:
            self.docker("image", "rm", tag)
        authorize_source(bound, grant_reader())
        file = self.layout / "index.json"
        index = json.loads(file.read_text()) if file.exists() else {"schemaVersion": 2, "manifests": []}
        ref = record["image"] | {"annotations": {"org.opencontainers.image.ref.name": name + "-" + key}}
        # A worker may have stopped after indexing but before writing its final receipt.
        existing = [
            entry for entry in index["manifests"] if entry.get("annotations") == ref["annotations"]
        ]
        check(not existing or existing == [ref], "Conflicting cached image")
        if not existing:
            index["manifests"].append(ref)
        atomic(file, index)
        atomic(self.root / f"{key}.json", record)
        return record

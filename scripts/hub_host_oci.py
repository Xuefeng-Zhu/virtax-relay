"""Load a verified local compiler artifact for an isolated Northwind runtime."""

import io
import json
import re
import secrets
import subprocess
import tarfile
import tempfile
from types import MappingProxyType

from scripts.hub_host_docker import DockerHost, command, local_endpoint
from server.hub_build import revision
from server.hub_build_local import blob, verify_image
from server.hub_host import require

MANIFESTS = {
    "application/vnd.docker.distribution.manifest.v2+json",
    "application/vnd.oci.image.manifest.v1+json",
}


def _archive(stream, layout, descriptor, tag):
    """Construct a single-image archive. Only the importer supplies names and tags."""
    require(
        set(descriptor) == {"mediaType", "digest", "size"}
        and descriptor["mediaType"] in MANIFESTS
        and type(descriptor["size"]) is int,
        "Unexpected image descriptor",
    )
    metadata = {"imageLayoutVersion": "1.0.0"}
    require(json.loads((layout / "oci-layout").read_bytes()) == metadata, "Invalid OCI layout")
    verify_image(layout, descriptor)
    manifest = json.loads(blob(layout, descriptor))
    require(
        manifest.get("mediaType") == descriptor["mediaType"] and isinstance(manifest["layers"], list),
        "Invalid image manifest",
    )
    annotations = {
        "io.containerd.image.name": "docker.io/library/" + tag,
        "org.opencontainers.image.ref.name": tag,
    }
    index = {"schemaVersion": 2, "manifests": [descriptor | {"annotations": annotations}]}
    with tarfile.open(mode="w", fileobj=stream) as archive:

        def append(path, raw):
            header = tarfile.TarInfo(path)
            header.size = len(raw)
            archive.addfile(header, io.BytesIO(raw))

        append("oci-layout", json.dumps(metadata).encode())
        append("index.json", json.dumps(index).encode())
        seen = set()
        for part in [descriptor, manifest["config"], *manifest["layers"]]:
            if part["digest"] not in seen:
                append("blobs/sha256/" + part["digest"][7:], blob(layout, part))
                seen.add(part["digest"])
    stream.seek(0)
    return manifest["config"]["digest"]


def load(layout, descriptor, cleanup, *, endpoint=None):
    """Use one local socket for import, identity lookup and tag removal."""
    socket = local_endpoint()
    require(endpoint is None or endpoint == socket, "Docker endpoint changed")
    docker = ("docker", "--host", socket, "image")
    tag = "relay-base-" + secrets.token_hex(10) + ":fixture"
    with tempfile.TemporaryFile() as temp:
        config = _archive(temp, layout, descriptor, tag)
        subprocess.run([*docker, "load", "--quiet"], stdin=temp, check=True, timeout=90)
    cleanup.callback(command, *docker, "rm", tag)
    identity = command(*docker, "inspect", "-f", "{{.Id}}", tag)
    require(identity in (descriptor["digest"], config), "Imported Docker image changed")
    return identity


class BuiltHost(DockerHost):
    """Admit one verified API replacement while keeping Cron on the original image."""

    def __init__(self, scope, directory, images, *, ids):
        super().__init__(scope, directory, images)
        self._ids = {}
        for name in ("api", "web", "worker"):
            ref = self.images[name]
            if ref in ids:
                require(re.fullmatch(r"sha256:[0-9a-f]{64}", ids[ref]), "Invalid Docker image ID")
                self._ids[ref] = ids[ref]
        self.ids = MappingProxyType(self._ids)
        self._baseline = None
        self._upgrade = None

    def _image_ref(self, image):
        return self.ids.get(image, image)

    def allow_api(self, compiler, proof, commit, cleanup):
        record = compiler.inspect(proof["key"])
        inputs = record["inputs"]
        image = record["image"]["digest"]
        require(
            record["exit_code"] == 0
            and inputs["source"]["service"] == "api"
            and inputs["commit"] == commit
            and proof == {"key": record["key"], "tree": inputs["tree_sha256"], "image": image}
            and image != self.images["api"],
            "API build does not match the release",
        )
        if self._upgrade:
            require(self._upgrade == proof, "Another API image was already admitted")
            return self.ids[image]
        identity = load(compiler.layout, record["image"], cleanup, endpoint=self.endpoint)
        self._ids[image] = identity
        self._upgrade = dict(proof)
        return identity

    def validate(self, rev):
        if self._upgrade and rev["services"]["api"]["image"] == self._upgrade["image"]:
            specs = dict(rev["services"])
            require(revision(specs) == rev, "Invalid upgraded revision")
            specs["api"] = specs["api"] | {"image": self.images["api"]}
            rev = revision(specs)
        super().validate(rev)
        require(self._baseline in (None, rev["digest"]), "Northwind baseline changed")
        self._baseline = rev["digest"]

"""Project-bound Distribution v2 transport for the isolated Hub builder.

Only a trusted worker configures the endpoint and authentication callback. The
registry sees image bytes, never the Git grant, build log or operator ledger.
"""

import json
import re
import ssl
from http.client import HTTPException, HTTPSConnection
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import parse_qsl, urlsplit

from .hub_build import BuildError, authorize_source, build_key, check, tree_digest
from .hub_build_local import atomic, blob, sha, verify_image

MANIFESTS = {
    "application/vnd.docker.distribution.manifest.v2+json",
    "application/vnd.oci.image.manifest.v1+json",
}


def _descriptor(part, limit):
    check(
        isinstance(part, dict)
        and re.fullmatch(r"sha256:[a-f0-9]{64}", part.get("digest", ""))
        and type(part.get("size")) is int
        and 0 < part["size"] <= limit,
        "Invalid registry descriptor",
    )
    return part["digest"]


def _parts(image, raw):
    manifest = json.loads(raw)
    check(
        image["mediaType"] in MANIFESTS
        and manifest["mediaType"] == image["mediaType"]
        and manifest["schemaVersion"] == 2
        and isinstance(manifest["layers"], list)
        and 0 < len(manifest["layers"]) <= 128,
        "Invalid registry manifest",
    )
    parts = [manifest["config"], *manifest["layers"]]
    for part in parts:
        _descriptor(part, 256 << 20)
        check("urls" not in part and "data" not in part, "Expected registry-backed blobs")
    check(sum(part["size"] for part in parts) <= 1 << 30, "Image exceeds worker limit")
    return parts


def _upload_path(location, origin, prefix, digest):
    # Preserve the registry's opaque upload state. Never forward the credential
    # to another origin, repository, protocol or operation.
    check(
        isinstance(location, str)
        and re.fullmatch(r"[!-~]{1,8192}", location)
        and not location.startswith("//")
        and "#" not in location,
        "Invalid upload location",
    )
    try:
        url = urlsplit(location)
        check(
            (not url.scheme and not url.netloc or f"{url.scheme}://{url.netloc}" == origin)
            and url.path.startswith(prefix)
            and re.fullmatch(r"[a-zA-Z0-9_-]+", url.path[len(prefix) :])
            and all(k.lower() != "digest" for k, _ in parse_qsl(url.query, keep_blank_values=True)),
            "Invalid upload location",
        )
    except ValueError:
        raise BuildError("Invalid upload location") from None
    return url.path + "?" + (url.query + "&" if url.query else "") + "digest=" + digest


class Registry:
    """One trusted endpoint and repository namespace per project. No redirects."""

    def __init__(self, origin, project_id, authorization, *, ca_file=None):
        check(
            re.fullmatch(r"https://[a-zA-Z0-9.-]+(?::[0-9]{1,5})?", origin)
            and re.fullmatch(r"[a-z0-9]+(?:[_-][a-z0-9]+)*", project_id)
            and len(project_id) <= 96
            and callable(authorization),
            "Invalid registry configuration",
        )
        url = urlsplit(origin)
        check(url.port != 0, "Invalid registry port")
        self.origin, self.project_id = origin, project_id
        self._authorization = authorization
        self._context = ssl.create_default_context(cafile=ca_file)

    def repository(self, source):
        name = source.get("service")
        check(
            source.get("project_id") == self.project_id
            and source.get("kind") == "github"
            and re.fullmatch(r"[a-z0-9]+(?:[_-][a-z0-9]+)*", name)
            and len(name) <= 63,
            "Image outside configured project",
        )
        return f"/v2/relay/{self.project_id}/{name}/"

    def _request(self, method, path, *, data=None, media=None, limit=0):
        try:
            auth = self._authorization()
        except Exception:
            raise BuildError("Registry authentication unavailable") from None
        check(
            isinstance(auth, str)
            and re.fullmatch(r"(Basic|Bearer) [a-zA-Z0-9._~+/-]{1,4096}={0,2}", auth),
            "Invalid registry authentication",
        )
        headers = {"Authorization": auth}
        if media:
            headers["Content-Type" if method == "PUT" else "Accept"] = media
        conn = HTTPSConnection(urlsplit(self.origin).netloc, context=self._context, timeout=20)
        try:
            conn.request(method, path, data, headers)
            with conn.getresponse() as reply:
                # Never include opaque server responses or upload URLs in errors.
                body = reply.read(limit + 1) if method == "GET" and reply.status == 200 else b""
                return reply.status, reply.headers, body
        except (OSError, HTTPException):
            raise BuildError("Registry connection failed") from None
        finally:
            conn.close()

    def _exists(self, path, part, media=None):
        status, headers, _ = self._request("HEAD", path, media=media)
        if status == 404:
            return False
        check(
            status == 200
            and headers.get("Docker-Content-Digest") == part["digest"]
            and headers.get("Content-Length") == str(part["size"]),
            "Registry content unconfirmed",
        )
        return True

    def _put(self, path, part, raw, media, guard, *, upload=None):
        guard()
        try:
            status, headers, _ = self._request("PUT", upload or path, data=raw, media=media)
        except BuildError:
            # Only reconcile by immutable digest. Never repeat an uncertain PUT.
            if self._exists(path, part, None if upload else media):
                return
            raise
        check(
            status == 201 and headers.get("Docker-Content-Digest") == part["digest"],
            "Registry write unconfirmed",
        )

    def publish(self, source, layout, image, guard, *, platform=None):
        repo = self.repository(source)
        manifest = repo + "manifests/" + _descriptor(image, 4 << 20)
        raw = blob(layout, image)
        parts = _parts(image, raw)
        verify_image(layout, image, platform=platform)
        guard()
        if self._exists(manifest, image, image["mediaType"]):
            return
        for part in parts:
            target = repo + "blobs/" + part["digest"]
            if self._exists(target, part):
                continue
            prefix = repo + "blobs/uploads/"
            guard()
            status, headers, _ = self._request("POST", prefix, data=b"")
            check(status == 202, "Registry upload refused")
            upload = _upload_path(headers.get("Location"), self.origin, prefix, part["digest"])
            self._put(target, part, blob(layout, part), "application/octet-stream", guard, upload=upload)
        self._put(manifest, image, raw, image["mediaType"], guard)

    def _read(self, path, part, media=None):
        status, headers, raw = self._request("GET", path, media=media, limit=part["size"])
        check(
            status == 200
            and len(raw) == part["size"]
            and "sha256:" + sha(raw) == part["digest"]
            and headers.get("Docker-Content-Digest", part["digest"]) == part["digest"]
            and (not media or headers.get_content_type() == media),
            "Registry content mismatch",
        )
        return raw

    def pull(self, source, image, layout, *, platform=None):
        """Independently read every byte. Make the manifest visible last."""
        repo = self.repository(source)
        digest = _descriptor(image, 4 << 20)
        check(image["mediaType"] in MANIFESTS, "Unsupported image media type")
        raw = self._read(repo + "manifests/" + digest, image, image["mediaType"])
        parts = _parts(image, raw)
        folder = layout / "blobs" / "sha256"
        folder.mkdir(parents=True, exist_ok=True)

        def store(part, data):
            with TemporaryDirectory(dir=folder) as scratch:
                tmp = Path(scratch) / "content"
                tmp.write_bytes(data)
                tmp.replace(folder / part["digest"][7:])

        for part in parts:
            store(part, self._read(repo + "blobs/" + part["digest"], part))
        store(image, raw)
        verify_image(layout, image, platform=platform)


class RegistryBuilder:
    """Compiler adapter for ProjectBuilder and MergeBuild. Use a private single-writer cache."""

    def __init__(self, builder, registry, destination):
        self.builder, self.registry = builder, registry
        self.root, self.platform = builder.root, builder.platform
        self.layout = Path(destination)
        check(self.layout.resolve() != builder.layout.resolve(), "Separate runtime cache required")
        self.layout.mkdir(parents=True, exist_ok=True)
        atomic(self.layout / "oci-layout", {"imageLayoutVersion": "1.0.0"})

    def build(self, source, commit, files, grant_reader):
        self.registry.repository(source)

        def guard():
            authorize_source(source, grant_reader())

        guard()
        record = self.builder.build(source, commit, files, grant_reader)
        inputs = record["inputs"]
        check(
            record["exit_code"] == 0
            and record["key"] == build_key(**inputs)
            and inputs["platform"] == self.platform
            and inputs["source"] == source
            and inputs["commit"] == commit
            and inputs["tree_sha256"] == tree_digest(files),
            "Wrong registry build inputs",
        )
        self.registry.publish(
            source, self.builder.layout, record["image"], guard, platform=self.platform
        )
        guard()
        restored = self.inspect(record["key"])
        check(restored == record, "Build changed during publication")
        guard()
        return restored

    def inspect(self, key):
        record = self.builder.inspect(key)
        source, image = record["inputs"]["source"], record["image"]
        check(record["inputs"]["platform"] == self.platform, "Wrong registry build platform")
        self.registry.pull(source, image, self.layout, platform=self.platform)
        index = self.layout / "index.json"
        data = (
            json.loads(index.read_bytes()) if index.exists() else {"schemaVersion": 2, "manifests": []}
        )
        annotation = {"org.opencontainers.image.ref.name": source["service"] + "-" + key}
        refs = [r for r in data["manifests"] if r.get("annotations") == annotation]
        entry = image | {"annotations": annotation}
        check(not refs or refs == [entry], "Registry cache conflict")
        if not refs:
            data["manifests"].append(entry)
            atomic(index, data)
        return record

"""Resolve a journaled Northwind Base to the Docker config IDs required by the EFI guest.

The trusted reader supplies static[release_ref] = (original_bytes, selected_bytes)
for Postgres and Redis. Preserve registry response bytes exactly. For an index,
read its linux/amd64 image manifest by digest. For a single image, supply the
same manifest twice. A single manifest carries no platform guarantee by itself.
Check the loaded config's architecture and the running container against these
IDs inside the guest before accepting the Base.

Pass the verified ProjectBuilder plan after checking operation and catalog
ownership. Use the local Builder's inspect method for an offline cache read.
"""

import json
import re

from scripts.hub_orders import PROJECT
from server import hub_build as build
from server.hub_build import BuildError, check
from server.hub_build_local import BINARY, WHEELS, blob, recipe, sha, verify_image
from server.hub_registry import MANIFESTS

PLATFORM = "linux/amd64"
INDEXES = {
    "application/vnd.oci.image.index.v1+json",
    "application/vnd.docker.distribution.manifest.list.v2+json",
}
CONFIGS = {
    "application/vnd.oci.image.config.v1+json",
    "application/vnd.docker.container.image.v1+json",
}


def _unique(pairs):
    doc = dict(pairs)
    check(len(doc) == len(pairs), "Ambiguous manifest")
    return doc


def _document(raw):
    check(isinstance(raw, bytes) and 0 < len(raw) <= 4 << 20, "Expected raw manifest bytes")
    try:
        doc = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
    except (UnicodeError, json.JSONDecodeError):
        raise BuildError("Invalid manifest JSON") from None
    check(
        isinstance(doc, dict)
        and doc.get("schemaVersion") == 2
        and isinstance(doc.get("mediaType"), str),
        "Invalid image schema",
    )
    return doc


def _config(manifest):
    config = manifest.get("config")
    check(
        manifest.get("mediaType") in MANIFESTS
        and isinstance(manifest.get("layers"), list)
        and manifest["layers"]
        and isinstance(config, dict)
        and isinstance(config.get("mediaType"), str)
        and config.get("mediaType") in CONFIGS
        and type(config.get("size")) is int
        and config["size"] > 0
        and isinstance(config.get("digest"), str)
        and re.fullmatch(r"sha256:[a-f0-9]{64}", config["digest"]),
        "Invalid image config descriptor",
    )
    return config["digest"]


def data_config(ref, original, selected):
    """Bind one release digest to its exact manifest and platform config."""
    root = _document(original)
    check(
        ref in ("postgres@sha256:" + sha(original), "redis@sha256:" + sha(original)),
        "Data image digest changed",
    )
    if root.get("mediaType") in MANIFESTS:
        check(selected == original and isinstance(selected, bytes), "Single image changed")
        return _config(root)

    check(
        root.get("mediaType") in INDEXES and isinstance(root.get("manifests"), list),
        "Unsupported image index",
    )
    candidates = [
        item
        for item in root["manifests"]
        if isinstance(item, dict)
        and isinstance(item.get("platform"), dict)
        and item["platform"].get("os") == "linux"
        and item["platform"].get("architecture") == "amd64"
    ]
    check(len(candidates) == 1, "Expected one linux/amd64 image")
    child = candidates[0]
    manifest = _document(selected)
    check(
        child["platform"].get("variant") in (None, "", "v1")
        and type(child.get("size")) is int
        and child["size"] == len(selected)
        and child.get("digest") == "sha256:" + sha(selected)
        and child.get("mediaType") == manifest.get("mediaType"),
        "Selected manifest changed",
    )
    return _config(manifest)


def _compiled(compiler, name, proof):
    key = proof["key"]
    check(isinstance(key, str) and re.fullmatch("[0-9a-f]{64}", key), "Invalid Base build key")
    record = compiler.inspect(key)
    inputs = record["inputs"]
    source, image = inputs["source"], record["image"]
    project = source["project_id"]
    check(
        type(record["exit_code"]) is int
        and record["exit_code"] == 0
        and record["base"] == build.BASE
        and record["key"] == key == build.build_key(**inputs)
        and inputs["platform"] == PLATFORM
        and inputs["recipe_sha256"] == sha(recipe(name))
        and inputs["dependencies"]
        == (WHEELS | {"psycopg-binary/3.3.3": BINARY[PLATFORM]} if name == "api" else {})
        and proof == dict(key=key, tree=inputs["tree_sha256"], image=image["digest"]),
        "Unverified Base build",
    )
    check(
        isinstance(project, str)
        and project
        and all(type(source[k]) is int and source[k] > 0 for k in ("generation", "installation_id"))
        and source == build.source_for(name, project, source["installation_id"], source["generation"]),
        "Unexpected Northwind source",
    )
    verify_image(compiler.layout, image, platform=PLATFORM)
    manifest = _document(blob(compiler.layout, image))
    check(image["mediaType"] == manifest["mediaType"], "Build manifest type changed")
    return project, inputs["commit"], _config(manifest)


def resolve_images(compiler, plan, static):
    """Return service -> immutable image config ID, never a tag or release label."""
    try:
        check(
            compiler.platform == PLATFORM
            and set(plan)
            == {"operation_id", "generation", "digest", "source_commits", "builds", "release"}
            and isinstance(plan["operation_id"], str)
            and plan["operation_id"]
            and type(plan["generation"]) is int
            and plan["generation"] > 0
            and re.fullmatch("[a-f0-9]{64}", plan["digest"])
            and plan["builds"].keys() == {"web", "api"}
            and static.keys() == {build.PG, build.REDIS},
            "Invalid Base plan",
        )
        lock = json.loads((PROJECT / "worker/v17.json").read_bytes())["amd64"]
        check(re.fullmatch(r"sha256:[a-f0-9]{64}", lock["config"]), "Invalid worker config")
        images = {name: proof["image"] for name, proof in plan["builds"].items()}
        images["worker"] = "northwind/worker@" + lock["manifest"]
        release = plan["release"]
        version = release["services"]["api"]["config_refs"]["API_VERSION"]
        profile = build.northwind_services(images, int(version.split("/")[-1]))
        check(release == build.revision(profile), "Unexpected Northwind release")

        api_project, api_commit, api = _compiled(compiler, "api", plan["builds"]["api"])
        web_project, web_commit, web = _compiled(compiler, "web", plan["builds"]["web"])
        # Service IDs are opaque here. ProjectBuilder checks the ID-to-role map.
        commits = plan["source_commits"]
        check(
            api_project == web_project
            and all(isinstance(k, str) and k for k in commits)
            and sorted(commits.values()) == sorted([api_commit, api_commit, web_commit]),
            "Base sources changed",
        )
        ids = dict(web=web, api=api, cron=api, worker=lock["config"])
        for name in ("pg", "redis"):
            ref = profile[name]["image"]
            pair = static[ref]
            check(isinstance(pair, tuple) and len(pair) == 2, "Missing data image records")
            ids[name] = data_config(ref, *pair)
        check(len(set(ids.values())) == len(ids) - 1, "Only API and Cron may share an image")
        return ids
    except BuildError:
        raise
    except (KeyError, TypeError, ValueError, AttributeError, OSError):
        raise BuildError("Incomplete Base image evidence") from None

"""B01–B03. Read exactly the two Northwind sources, produce and verify a local OCI layout."""

import argparse
import json
import os
import secrets
import tempfile
from pathlib import Path

from scripts.hub_orders import PROJECT, ROOT, run, source_repo
from server.hub_build import (
    BuildError,
    authorize_source,
    check,
    checkout,
    northwind_services,
    observed_revision,
    revision,
    source_for,
)
from server.hub_build_local import BINARY, Builder, atomic, fetch_github, verify_image

PINS = {
    "api": "a1150f310c640956a6189bb86a686d41d36118c6",
    "web": "20c663465e8a77855313610c4a34864cb7a025e8",
}


def lab_sources():
    mapping = {name: source_for(name, "northwind", 1, 1) for name in PINS}
    allowed = [
        {k: src[k] for k in ("repo", "repo_id", "branch", "directory")} for src in mapping.values()
    ]
    grant = dict(
        project_id="northwind",
        installation_id=1,
        generation=1,
        active=True,
        repositories=allowed,
        write_repo_id=mapping["api"]["repo_id"],
    )
    return mapping, grant


def exercise(root, github, *, platform=None):
    os.environ["RELAY_BUILD_BROKER_CANARY"] = "credential-probe-" + secrets.token_hex(20)
    sources, grant = lab_sources()

    def scope():
        return dict(grant)

    builder = Builder(root, platform=platform)
    worker = json.loads((PROJECT / "worker/v17.json").read_text())[builder.platform.split("/")[1]][
        "manifest"
    ]
    fixed = {"kind": "image", "service": "worker", "project_id": "northwind", "image": worker}
    authorize_source(fixed, scope())
    authorize_source(sources["api"], scope(), repair=True)
    rejected = []
    for source in (sources["web"], fixed):
        try:
            authorize_source(source, scope(), repair=True)
        except BuildError:
            rejected.append(source["service"])
    check(rejected == ["web", "worker"], "Task scope escaped")
    jobs, files = {}, {}
    with tempfile.TemporaryDirectory() as temp:
        for name, source in sources.items():
            local_sha = source_repo(name, Path(temp))
            local = {f.name: f.read_bytes() for f in (Path(temp) / name).iterdir() if f.is_file()}
            check(local_sha == PINS[name], "C02 fixture changed")
            commit, data = (
                fetch_github(source, scope)
                if github
                else checkout(source, scope, lambda _: (local_sha, local))
            )
            check(commit == local_sha and data == local, "The private branch no longer matches C02")
            files[name] = data
            jobs[name] = builder.build(source, commit, data, scope)
    release = {name: job["image"]["digest"] for name, job in jobs.items()} | {"worker": worker}
    initial = revision(northwind_services(release))
    atomic(root / "active.json", initial)
    check(initial == revision(initial["services"]), "Revision is not reproducible")
    web = builder.build(sources["web"], PINS["web"], files["web"], scope)
    check(web == jobs["web"], "Unchanged Web was rebuilt")
    new_api = files["api"]["api.py"].replace(
        b"self.send_response(code)",
        b'self.send_response(code)\n        self.send_header("X-Lab", "b02")',
        1,
    )
    check(new_api != files["api"]["api.py"], "Missing patch target")
    update = builder.build(sources["api"], PINS["api"], files["api"] | {"api.py": new_api}, scope)
    next_services = northwind_services(release, api_version=42)
    next_services["api"]["image"] = update["image"]["digest"]
    check(next_services["api"]["image"] != release["api"], "Image did not change")
    desired = revision(next_services)
    atomic(root / "desired.json", desired)
    mixed = observed_revision({k: desired if k == "api" else initial for k in next_services})
    atomic(root / "mixed.json", mixed)
    try:
        builder.build(sources["api"], PINS["api"], files["api"] | {"api.py": b"def incomplete("}, scope)
    except BuildError as exc:
        check(str(exc) == "Isolated build failed", "Wrong failure")
    else:
        raise BuildError("Broken API was accepted")
    check(json.loads((root / "active.json").read_text()) == initial, "Previous revision lost")
    grant["active"] = False
    try:
        checkout(sources["api"], scope, lambda _: check(False, "Revoked request dispatched"))
    except BuildError as exc:
        check(str(exc) == "Revoked grant", "Revoked source fetch was attempted")
    else:
        raise BuildError("Revocation ignored")
    index = json.loads((builder.layout / "index.json").read_text())
    check(len(index["manifests"]) == 3, "Unexpected image count")
    for job in [*jobs.values(), update]:
        verify_image(builder.layout, job["image"], platform=builder.platform)
    return {
        "head": run("git", "rev-parse", "HEAD"),
        "changes": run("git", "status", "--short", "--untracked-files=all").splitlines(),
        "source": "private GitHub read" if github else "local fixture",
        "platform": builder.platform,
        "installation": "simulated scope",
        "commits": PINS,
        "external_registry": "unverified",
        "live_rollout": "unverified",
        "denied_repairs": rejected,
        "revoked_fetch": "blocked",
        "old": initial["id"],
        "next": desired["id"],
        "mixed_origins": mixed["origins"],
        "builds": {k: v["key"] for k, v in jobs.items()} | {"api_patch": update["key"]},
        "oci_images": len(index["manifests"]),
        "failed_build_kept_active": True,
        "credential_canary": "absent from image, configuration and logs",
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--github", action="store_true", help="Read the private C02 repos via gh")
    parser.add_argument(
        "--platform", choices=sorted(BINARY), help="Guest platform (default: Docker host)"
    )
    args = parser.parse_args()
    (ROOT / "output").mkdir(exist_ok=True)
    root = Path(tempfile.mkdtemp(prefix="hub-build-", dir=ROOT / "output"))
    print(root, flush=True)
    atomic(root / "summary.json", exercise(root, args.github, platform=args.platform))
    print("PASS B01–B03 local OCI")


if __name__ == "__main__":
    main()

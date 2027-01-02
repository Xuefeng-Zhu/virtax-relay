"""Build a private, offline, AMD64 payload from one journaled Development Base."""

import argparse
import hashlib
import secrets
import subprocess
import tempfile
from pathlib import Path

from scripts.hub_host_docker import command, local_endpoint
from scripts.hub_orders import PROJECT, build
from scripts.hub_virtax_archive_image import export_image
from scripts.hub_virtax_images import resolve_images
from server.hub_build import PG, REDIS, check, digest
from server.hub_build_local import atomic, blob, import_oci

# Built from the reviewed observer fixture using the same pinned base and epoch as v17.
OBSERVER = "sha256:693cfe167785f48fc4318f89be78d7c97d63220d7ca33f4056061e7ebe371a6f"


def collect(directory):
    """Prepare the static inputs separately from deployment. Never push any image."""
    directory = Path(directory).resolve()
    endpoint = local_endpoint()
    docker = ["docker", "--host", endpoint]
    directory.mkdir(mode=0o700)

    def save(name, ref):
        with (directory / (name + ".tar")).open("xb") as stream:
            subprocess.run(
                [*docker, "image", "save", "--platform", "linux/amd64", ref],
                stdout=stream,
                check=True,
                timeout=240,
            )

    for ref in (PG, REDIS):
        name, expected = ref.split("@")
        data = subprocess.check_output(
            [*docker, "buildx", "imagetools", "inspect", "--raw", ref], timeout=90
        )
        check("sha256:" + hashlib.sha256(data).hexdigest() == expected, "Unverified data index")
        (directory / (name + ".json")).write_bytes(data)
        command(*docker, "pull", "--platform", "linux/amd64", ref, timeout=300)
        save(name, ref)
    for name in ("worker", "observer"):
        tag = "relay-assets-" + secrets.token_hex(12) + ":" + name
        check(local_endpoint() == endpoint, "Docker endpoint changed")
        build(tag, name, PROJECT / name if name == "observer" else None, platform="linux/amd64")
        try:
            save(name, tag)
        finally:
            command(*docker, "image", "rm", "--no-prune", tag)


def prepare(directory, compiler, plan, scope, assets, guard):
    """Stage verified archives. A payload is usable only once its final receipt exists."""
    directory, assets = Path(directory), Path(assets)
    check(
        isinstance(scope, (tuple, list))
        and len(scope) == 3
        and all(isinstance(value, str) and value.strip() for value in scope[:2])
        and type(scope[2]) is int
        and scope[2] == plan["generation"]
        and scope[2] > 0,
        "Wrong Base generation",
    )

    def authorize():
        check(guard() is not False, "Base preparation lease refused")

    authorize()
    directory.mkdir(mode=0o700)
    with tempfile.TemporaryDirectory(dir=directory) as work:
        workspace = Path(work)
        atomic(workspace / "oci-layout", {"imageLayoutVersion": "1.0.0"})
        sources, static = {}, {}
        for name, file in (
            ("worker", "worker"),
            ("observer", "observer"),
            ("pg", "postgres"),
            ("redis", "redis"),
        ):
            authorize()
            with (assets / (file + ".tar")).open("rb") as stream:
                descriptor = import_oci(workspace, stream, allow_attestations=name in ("pg", "redis"))
            sources[name] = workspace, descriptor
            if name in ("pg", "redis"):
                ref = PG if name == "pg" else REDIS
                static[ref] = (assets / (file + ".json")).read_bytes(), blob(workspace, descriptor)
        authorize()
        configs = resolve_images(compiler, plan, static)
        for name in ("api", "web"):
            authorize()
            proof = plan["builds"][name]
            record = compiler.inspect(proof["key"])
            check(
                record["inputs"]["source"]["project_id"] == scope[0]
                and record["image"]["digest"] == proof["image"],
                "Wrong Base source",
            )
            sources[name] = compiler.layout, record["image"]
        check(
            plan["release"]["services"]["worker"]["image"]
            == "northwind/worker@" + sources["worker"][1]["digest"],
            "Wrong Base worker",
        )
        configs["observer"] = OBSERVER
        archives = {}
        for name, (layout, descriptor) in sources.items():
            authorize()
            with (directory / (name + ".tar")).open("x+b") as stream:
                export_image(
                    stream, layout, descriptor, tag=f"relay-efi-{name}:fixture", config_id=configs[name]
                )
                stream.seek(0)
                archives[name] = hashlib.file_digest(stream, "sha256").hexdigest()
    authorize()
    receipt = dict(
        scope=list(scope),
        operation=plan["operation_id"],
        plan=digest(plan),
        release=plan["release"],
        configs=configs,
        archives=archives,
    )
    atomic(directory / "base.json", receipt)
    return receipt


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=collect.__doc__)
    parser.add_argument("--collect", required=True, type=Path, help="New private cache directory")
    collect(parser.parse_args().collect)

"""Operator-side storage setup and audit for a dedicated three-host installation."""

import argparse
import hashlib
import json
import re
import shlex
import subprocess
from pathlib import Path

from scripts.ha.storage import cluster
from scripts.ha.topology import cluster as topology


def transport(public):
    def run(index, command, *, data=None, limit=60):
        try:
            result = subprocess.run(
                [
                    "ssh",
                    "-T",
                    "-o",
                    "BatchMode=yes",
                    "-o",
                    "StrictHostKeyChecking=yes",
                    "-o",
                    "ForwardAgent=no",
                    "-o",
                    "ConnectTimeout=8",
                    "ubuntu@" + public[index],
                    command,
                ],
                input=data or b"",
                capture_output=True,
                timeout=limit,
                check=True,
            )
        except (subprocess.SubprocessError, OSError):
            # The remote input/output may contain CephX keys.
            raise RuntimeError(f"Storage command failed on node {index}") from None
        return result.stdout

    return run


def configure(layout, action, index=None):
    config = dict(layout)
    installation = config.pop("installation")
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{7,127}", installation):
        raise ValueError("Invalid installation ID")
    manifest = topology(**config)
    if action == "topology":
        return manifest
    nodes, ids = config["controls"], config["ids"]
    run = transport(config["public"])
    if action == "check":
        return cluster.check(run, nodes, expected_down=index)
    if action == "enable-rejoin" and index is None:
        result = cluster.check(run, nodes)
        # Install from the same two files already staged on the dedicated hosts.
        hashes = "".join(
            f"{hashlib.sha256(Path(__file__).with_name(name).read_bytes()).hexdigest()}  {name}\n"
            for name in ("rejoin.py", "target.sh")
        ).encode()
        folder = "cd /home/ubuntu/relay/scripts/ha/storage && "
        for i in cluster.NODES:
            run(i, folder + "sha256sum --check --status -", data=hashes)
        for i in cluster.NODES:
            args = shlex.join([nodes[i], ids[0], ids[i + 1], result["image_id"]])
            run(i, folder + "sudo -n python3 -I -S -B rejoin.py install " + args, limit=90)
        return result
    if action == "bootstrap" and index is None:
        result = cluster.bootstrap(run, nodes)
        expose = cluster.NODES
    elif action == "rejoin" and type(index) is int and index in cluster.NODES:
        result = cluster.rejoin(run, nodes, index)
        expose = (index,)
    else:
        raise ValueError("Invalid storage operation or host index")
    target = Path(__file__).with_name("target.sh").read_bytes()
    for i in expose:
        command = shlex.join(["sudo", "-n", "bash", "-s", "--", nodes[i], ids[0], ids[i + 1]])
        if b"restricted to one initiator" not in run(i, command, data=target):
            raise RuntimeError(f"Local namespace unconfirmed on host {i}")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("layout", type=Path)
    parser.add_argument("--confirm-installation", required=True)
    sub = parser.add_subparsers(dest="action", required=True)
    sub.add_parser("topology")
    sub.add_parser("bootstrap")
    sub.add_parser("enable-rejoin", help="Pin the running targets for automatic reattachment at boot")
    sub.add_parser("check").add_argument("--down", dest="index", type=int, choices=cluster.NODES)
    sub.add_parser("rejoin").add_argument("index", type=int, choices=cluster.NODES)
    args = parser.parse_args()
    layout = json.loads(args.layout.read_text())
    if args.confirm_installation != layout["installation"]:
        parser.error("Installation mismatch")
    result = configure(layout, args.action, getattr(args, "index", None))
    print(result if isinstance(result, str) else json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()

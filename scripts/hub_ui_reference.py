"""Rebuild the pre-Hub UI for U00 in scratch space. Never changes the working tree."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from scripts.hub_ui_baseline import ROOT

REFERENCE = "38bd93e5e093e8f52340e64aabb2e54b004593c8"


def checkout_sources(target: Path):
    inventory = subprocess.check_output(
        [
            "git",
            "ls-tree",
            "-rz",
            REFERENCE,
            "--",
            "durable",
            "scripts",
            "server",
            "fixtures",
            "results",
            "web/src",
            "web/index.html",
            "web/package.json",
            "web/public",
            "web/tsconfig.json",
            "web/vite.config.ts",
        ],
        cwd=ROOT,
    )
    with subprocess.Popen(
        ["git", "cat-file", "--batch"], cwd=ROOT, stdin=subprocess.PIPE, stdout=subprocess.PIPE
    ) as proc:
        for entry in inventory.rstrip(b"\0").split(b"\0"):
            descriptor, path = entry.split(b"\t", 1)
            mode, kind, blob = descriptor.split()
            if kind != b"blob" or mode not in (b"100644", b"100755"):
                raise RuntimeError("Only regular source files can be copied")
            proc.stdin.write(blob + b"\n")
            proc.stdin.flush()
            sha, got, size = proc.stdout.readline().split()
            if sha != blob or got != kind:
                raise RuntimeError("Reference source mismatch")
            file = target / path.decode()
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_bytes(proc.stdout.read(int(size)))
            if proc.stdout.read(1) != b"\n":
                raise RuntimeError("Incomplete source data")
        proc.stdin.close()
        if proc.wait() != 0:
            raise RuntimeError("Reference extraction failed")


def main():
    output = ROOT / "output"
    output.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="hub-ui-reference-", dir=output) as folder:
        tmp = Path(folder)
        checkout_sources(tmp)
        (tmp / "web/node_modules").symlink_to(ROOT / "web/node_modules", target_is_directory=True)
        for name in ("hub_ui_baseline.py", "browser-hub-baseline.cjs"):
            shutil.copyfile(ROOT / "scripts" / name, tmp / "scripts" / name)
        env = {k: os.environ[k] for k in ("PATH", "HOME", "TMPDIR", "USER", "LANG") if k in os.environ}
        build = subprocess.run(
            ["npm", "--prefix", "web", "run", "build"],
            cwd=tmp,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
        if build.returncode:
            raise RuntimeError(build.stdout[-1500:])
        run = subprocess.run([sys.executable, "-m", "scripts.hub_ui_baseline"], cwd=tmp, env=env)
        for directory in (tmp / "output").glob("hub-w1-u00-*"):
            meta = directory / "run.json"
            data = json.loads(meta.read_text())
            data["reference"] = REFERENCE
            data["source"] = "Fresh extraction of tracked inputs at reference, plus current U00 driver."
            meta.write_text(json.dumps(data, indent=2) + "\n")
            dest = output / directory.name
            directory.rename(dest)
            print("Reference evidence:", dest)
        return run.returncode


if __name__ == "__main__":
    raise SystemExit(main())

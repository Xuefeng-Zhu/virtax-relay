"""Reconstruct both AWS trials from the current sources in disposable copies."""

import hashlib
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("trial,manifest,count", [("pair", "sources.txt", 16), ("aws", "host.txt", 13)])
def test_historical_sources(tmp_path, trial, manifest, count):
    results = ROOT / "results" / trial
    records = re.findall(
        r"^([a-f0-9]{64})  ((?:server|scripts)/\w+\.(?:py|sql))$",
        (results / manifest).read_text(),
        re.MULTILINE,
    )
    assert len(records) == len({name for _, name in records}) == count
    for _, name in records:
        (tmp_path / name).parent.mkdir(exist_ok=True)
        shutil.copyfile(ROOT / name, tmp_path / name)

    for patch in [ROOT / "docs/before-cloud.patch", results / "tested-sources.patch"]:
        subprocess.run(["patch", "-s", "-f", "-p0", "-i", str(patch)], cwd=tmp_path, check=True)

    for digest, name in records:
        assert hashlib.sha256((tmp_path / name).read_bytes()).hexdigest() == digest, name

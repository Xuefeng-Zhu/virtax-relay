"""Check the public walkthrough's startup errors without Docker or a display."""

import shutil
import subprocess
from pathlib import Path

import pytest


@pytest.mark.parametrize(
    "args, settings, message",
    [
        (["--invalid"], {}, "Usage:"),
        ([], {"DOCKER_HOST": "tcp://example.invalid"}, "unset DOCKER_HOST"),
        ([], {"OFFLINE": "1"}, "Start the local Docker engine"),
        ([], {"DRIVER": "docker-container"}, "docker driver"),
        (["--watch"], {}, "headless Chrome"),
    ],
)
def test_preflight_before_install(tmp_path, args, settings, message):
    demo = tmp_path / "demo"
    shutil.copy2(Path(__file__).resolve().parents[1] / "demo", demo)
    commands = {
        "uname": "echo Linux",
        "docker": """case "$1" in
            context) echo unix:///tmp/test.sock ;;
            version) test -z "${OFFLINE:-}" ;;
            buildx) echo "Driver:  ${DRIVER:-docker}" ;;
            *) exit 91 ;;
        esac""",
        "uv": "touch install-attempted; exit 92",
    }
    for name, body in commands.items():
        tool = tmp_path / name
        tool.write_text("#!/bin/sh\n" + body + "\n")
        tool.chmod(0o700)
    run = subprocess.run(
        [demo, "--hub-journey", *args],
        cwd=tmp_path,
        env={"PATH": f"{tmp_path}:/usr/bin:/bin", **settings},
        capture_output=True,
        text=True,
        timeout=5,
    )
    assert run.returncode in (1, 2) and message in run.stderr
    assert not (tmp_path / "install-attempted").exists()

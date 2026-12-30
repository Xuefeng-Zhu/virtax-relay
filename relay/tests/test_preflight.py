"""Run the embedded host checks with synthetic Linux facts and no KVM device."""

import fcntl
import os
import platform
import shutil
from pathlib import Path
from unittest.mock import Mock, mock_open

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "preflight.sh"
CHECKS = compile(SCRIPT.read_text().split("<<'PY'\n", 1)[1].rsplit("\nPY", 1)[0], str(SCRIPT), "exec")
KERNEL = "6.17.0-20-generic"


@pytest.fixture
def probe(monkeypatch, capsys):
    files = {
        "/etc/os-release": "ID=debian\nVERSION_ID=13",
        "/proc/1/comm": "systemd",
        "/proc/net/route": "Iface Destination\neth0 00000000",
        "/sys/class/net/eth0/type": "1",
        f"/lib/modules/{KERNEL}/build/include/config/kernel.release": KERNEL,
        "/proc/version": "gcc",
        "/proc/self/status": "CapBnd: 10000",
        "/proc/sys/kernel/modules_disabled": "0",
    }

    def run(gib=6, kernel=KERNEL, api=12):
        device = mock_open()
        if api is None:
            device.side_effect = PermissionError(13, "permission denied")
        ioctl = Mock(return_value=api)
        memory = {"SC_PHYS_PAGES": gib * 2**18, "SC_PAGE_SIZE": 4096}
        with monkeypatch.context() as host:
            host.setattr(platform, "machine", lambda: "x86_64")
            host.setattr(platform, "release", lambda: kernel)
            host.setattr(platform, "libc_ver", lambda: ("glibc", "2.40"))
            host.setattr(os, "sysconf", memory.__getitem__)
            host.setattr(shutil, "which", lambda name: f"/bin/{name}")
            host.setattr(Path, "read_text", lambda path: files.get(str(path), ""))
            host.setattr(Path, "is_file", lambda path: path.name == "Makefile")
            host.setattr(Path, "exists", lambda path: False)
            host.setattr(fcntl, "ioctl", ioctl)
            with pytest.raises(SystemExit) as result:
                exec(CHECKS, {"open": device})
        return result.value.code, capsys.readouterr().out, device, ioctl

    return run


@pytest.mark.parametrize(("gib", "expected"), [(2, 2), (5, 2), (6, 0)])
def test_trial_minimum_and_read_only_probe(probe, gib, expected):
    code, output, device, ioctl = probe(gib=gib)
    assert code == expected
    assert "trial minimum 6 GiB" in output and "actual memory headroom" in output
    device.assert_called_once_with("/dev/kvm", "r+b", buffering=0)
    device.return_value.write.assert_not_called()
    ioctl.assert_called_once_with(device.return_value, 0xAE00)


@pytest.mark.parametrize("api", [None, 11])
def test_inaccessible_or_unsupported_kvm_blocks_trial(probe, api):
    code, output, _, ioctl = probe(api=api)
    assert code == 2 and "BLOCK" in output
    if api is None:
        ioctl.assert_not_called()


@pytest.mark.parametrize("kernel", ["", "unknown", "garbage-6.20", "6.20/invalid"])
def test_unparseable_kernel_stops_before_device_access(probe, kernel):
    code, output, device, ioctl = probe(kernel=kernel)
    assert code == 2 and "Cannot parse Linux kernel" in output
    device.assert_not_called()
    ioctl.assert_not_called()

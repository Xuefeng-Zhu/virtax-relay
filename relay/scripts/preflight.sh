#!/bin/sh
# Read local facts only. Never SSH, sudo, install, load modules or create a VM.
set -eu
if [ "$(uname -s)" != Linux ]; then
    printf 'BLOCK  %s %s is controller-only. A worker needs Linux 6.17+, /dev/kvm and virtax_host.ko.\n' "$(uname -s)" "$(uname -m)"
    exit 2
fi
exec python3 -I -B - <<'PY'
import fcntl
import os
from pathlib import Path
import platform
import re
import shutil
import sys


def read(path):
    try:
        return Path(path).read_text().strip()
    except OSError:
        return ""


def version(text):
    match = re.fullmatch(r"([0-9]+)\.([0-9]+)(?:\.[0-9]+)*(?:[-+_][a-zA-Z0-9_.+-]*)?", text)
    return tuple(map(int, match.groups())) if match else None


def check(condition, message):
    print("OK    " if condition else "BLOCK ", message)
    if not condition:
        blocked.append(message)


blocked = []
arch = platform.machine()
kernel = platform.release()
kernel_version = version(kernel)
if kernel_version is None:
    check(False, f"Cannot parse Linux kernel release {kernel!r}")
    sys.exit(2)
check(arch in ("x86_64", "aarch64"), f"Architecture {arch}")
if arch == "aarch64":
    check(os.sysconf("SC_PAGE_SIZE") == 4096, "arm64 requires 4 KiB pages")
    print("CHECK  Confirm GICv3 with ITS or GICv2 and support in the exact worker release")
check(kernel_version >= (6, 17), f"Linux {kernel} (minimum 6.17)")
os_data = dict(line.split("=", 1) for line in read("/etc/os-release").splitlines() if "=" in line)
distro = os_data.get("ID", "").strip('"')
families = os_data.get("ID_LIKE", "").strip('"').split() + [distro]
major = os_data.get("VERSION_ID", "").strip('"').split(".")[0]
major = int(major) if major.isdigit() else 0
check("debian" in families or ("rhel" in families and major >= 10)
      or (distro == "fedora" and major >= 43), f"Distribution {distro} {major}")
check("debian" not in families or "-cloud-" not in kernel, "Exclude unsupported Debian cloud kernel")
libc, release = platform.libc_ver()
check(libc == "glibc" and (version(release) or (0, 0)) >= (2, 34), f"libc {libc} {release}")
check(read("/proc/1/comm") == "systemd", "systemd as PID 1")
memory = os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE") / 2**30
check(memory >= 6, f"{memory:.2f} GiB visible RAM (Relay trial minimum 6 GiB)")
print("CHECK  Verify actual memory headroom for five 1 GiB VMs, host processes, Points and pool overhead.")
routes = [line.split() for line in read("/proc/net/route").splitlines()[1:]]
check(any(len(r) > 1 and r[1] == "00000000" and read(f"/sys/class/net/{r[0]}/type") == "1" for r in routes),
      "Default IPv4 route via Ethernet")

try:
    with open("/dev/kvm", "r+b", buffering=0) as device:
        api = fcntl.ioctl(device, 0xAE00)  # KVM_GET_API_VERSION
    check(api == 12, f"KVM read/write access and API {api}")
except OSError as error:
    check(False, f"/dev/kvm query failed for this user ({error.strerror})")

build = Path("/lib/modules") / kernel / "build"
matching = (read(build / "include/config/kernel.release") == kernel or
            f'"{kernel}"' in read(build / "include/generated/utsrelease.h"))
check((build / "Makefile").is_file() and matching, f"Matching build tree at {build}")
check("clang" not in read("/proc/version").lower(), "Exclude Clang-built kernel")
for tool in ("make", "gcc", "dkms"):
    check(shutil.which(tool), f"{tool} available in PATH")
bounding = re.search(r"^CapBnd:\s*([0-9a-fA-F]+)", read("/proc/self/status"), re.M)
check(bounding and int(bounding.group(1), 16) & (1 << 16), "CAP_SYS_MODULE in capability bounding set")
check(read("/proc/sys/kernel/modules_disabled") == "0", "Module loading enabled")
print("INFO   virtax_host currently loaded =", Path("/sys/module/virtax_host").exists())
print("INFO   Kernel lockdown =", read("/sys/kernel/security/lockdown") or "unknown")
print("CHECK  Confirm passwordless sudo, compiler match, module signing, storage and installer dry run separately.")
print("CHECK  Only an authorized build and load establishes worker support.")
sys.exit(2 if blocked else 0)
PY

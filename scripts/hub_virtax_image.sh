#!/usr/bin/env bash
# Run inside an isolated mount namespace on the dedicated EFI image builder only.
set -euo pipefail
umask 077
[[ $EUID == 0 && ( $PWD == /home/relaylab/relay-lab || $PWD == /home/relaylab/relay-lab/docker ) ]]
[[ $(readlink /proc/self/ns/mnt) != "$(readlink /proc/1/ns/mnt)" ]]
[[ $# == 1 && $1 =~ ^(prepare|install|finalize)$ ]]
root=$PWD/guest-root
file=$PWD/ubuntu.raw
[[ -f $file && ! -L $file && $(stat -c %h "$file") == 1 ]]
[[ -z "$(losetup -j "$file")" ]]
if [[ $1 == prepare ]]; then
    [[ $(stat -c %s "$file") == 3758096384 ]]
    echo '3deac6366b7ab3a2f0c60e96292362ec707ea245c8a5d3cbdff02f5afaa6f1c0  ubuntu.img' | sha256sum --check -
    qemu-img compare -f qcow2 -F raw ubuntu.img ubuntu.raw
    truncate -s 8G "$file"
fi
[[ $(stat -c %s "$file") == 8589934592 ]]
mkdir -p "$root"
[[ -z $(ls -A "$root") ]]
device=$(losetup -P --find --show "$file")
[[ $device =~ ^/dev/loop[0-9]+$ ]]
[[ $(cat "/sys/block/${device##*/}/loop/backing_file") == "$file" ]]
release() {
    set +e
    if mountpoint -q "$root"; then umount -R "$root"; fi
    losetup -d "$device"
}
trap release EXIT
udevadm settle
[[ -b ${device}p1 && -b ${device}p13 && -b ${device}p15 ]]
if [[ $1 == prepare ]]; then
    growpart "$device" 1
    udevadm settle
    e2fsck -f -p "${device}p1" || [[ $? == 1 ]]
    resize2fs "${device}p1"
fi
mount -o nosuid,nodev "${device}p1" "$root"
mount -o nosuid,nodev "${device}p13" "$root/boot"
mount -o nosuid,nodev "${device}p15" "$root/boot/efi"
[[ -e "$root/boot/efi/EFI/BOOT/BOOTX64.EFI" ]]
if [[ $1 == prepare || $1 == install ]]; then
    umask 022
    mount -t tmpfs -o mode=0755 tmpfs "$root/run"
    mount -t proc -o nosuid,nodev,noexec proc "$root/proc"
    mount --bind /dev "$root/dev"
    mount --bind /sys "$root/sys"
    # Never run service units on the builder. Keep package manager runtime files private.
    mkdir -p "$root/run/systemd/resolve"
    if [[ -L "$root/etc/resolv.conf" ]]; then
        mv "$root/etc/resolv.conf" "$root/etc/resolv.conf.cloud"
    fi
    install -m 644 /etc/resolv.conf "$root/etc/resolv.conf"
    printf '#!/bin/sh\nexit 101\n' >"$root/usr/sbin/policy-rc.d"
    chmod 755 "$root/usr/sbin/policy-rc.d"
    profile=${PWD##*/}
    chroot "$root" /usr/bin/env -i PATH=/usr/sbin:/usr/bin:/sbin:/bin LANG=C.UTF-8 DEBIAN_FRONTEND=noninteractive PROFILE="$profile" bash -ec '
        umask 022
        getent hosts archive.ubuntu.com >/dev/null
        apt-get -o Acquire::Retries=2 update --error-on=any
        if test "$PROFILE" = docker; then
            apt-get install --no-install-recommends -y docker.io
            test -x /usr/bin/docker
        else
            mkdir -p /etc/postgresql-common
            echo "create_main_cluster = false" >/etc/postgresql-common/createcluster.conf
            apt-get install --no-install-recommends -y postgresql-18 redis-server python3-redis python3-psycopg
            python3 -c "import redis,psycopg;print(redis.__version__, psycopg.__version__)"
        fi
        apt-get clean
    '
    if [[ -L "$root/etc/resolv.conf.cloud" ]]; then
        mv -f "$root/etc/resolv.conf.cloud" "$root/etc/resolv.conf"
    fi
    echo "Package install complete"
else
    installer=scripts/hub_virtax_install.py
    # Older lab staging layouts placed the same installer in fixture/.
    if [[ ! -f $installer ]]; then installer=fixture/install.py; fi
    [[ -f $installer && -f scripts/hub_virtax_guest.py ]]
    python3 -I "$installer" "$root"
    if [[ ${PWD##*/} == docker ]]; then
        (cd "$root/opt/northwind"; sha256sum --strict --check producer.sha256)
        cmp scripts/hub_virtax_containers.sh "$root/opt/northwind/containers"
    fi
fi
sync -f "$root"
echo "$1 finished"

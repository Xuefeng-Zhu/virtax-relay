#!/bin/bash
# Entrypoint on a dedicated, offline copy of the Northwind Docker EFI template.
set -euo pipefail
umask 077
cd /opt/northwind/base
[[ $(hostname) == northwind-efi && $EUID == 0 && -f /etc/cloud/cloud-init.disabled ]]
[[ $(cat /sys/class/block/vda/serial) == boot ]]
trap 'touch /run/northwind-base-failed' EXIT
printf '%s\n' boot-guard > /run/northwind-base-stage
[[ ! -e /var/lib/relay-lab/base && ! -e /run/northwind-base-ready ]]
printf '%s\n' disk-mount > /run/northwind-base-stage
install -d -m 700 /var/lib/relay-lab/base
udevadm settle
for name in postgres redis; do
    dev=
    for disk in vdb vdc; do
        if [[ $(cat "/sys/class/block/$disk/serial") == "$name" ]]; then
            [[ -z $dev ]]
            dev=/dev/$disk
        fi
    done
    [[ -b $dev && $(blkid -s TYPE -o value "$dev") == ext4 ]]
    dest=/srv/northwind/$name
    mkdir -p "$dest"
    ! mountpoint -q "$dest" || exit 1
    mount -t ext4 -o nodev,nosuid,noexec "$dev" "$dest"
    [[ $(findmnt -n -o SOURCE "$dest") == "$dev" ]]
    [[ -z "$(find "$dest" -mindepth 1 -maxdepth 1 ! -name lost+found -print -quit)" ]]
    mkdir -m 700 "$dest/data"
done
# The guest never configures the external NIC. The Docker bridge is internal.
/usr/bin/python3 -B -m scripts.hub_virtax_base_guest start
touch /run/northwind-base-ready
trap - EXIT

#!/usr/bin/env bash
# Local NVMe/TCP path for this host only. All three map the same Ceph image.
# Run on a dedicated HA lab host after RBD map. --verify never changes configfs.
set -euo pipefail
umask 077
verify=0
if [[ ${1:-} == --verify ]]; then verify=1; shift; fi
[[ $# == 3 && $EUID == 0 ]]
addr=$1; nguid=$2; identity=$3
python3 -I -S - "$@" <<'PY'
import ipaddress,json,subprocess,sys,uuid
addr,nguid,host=sys.argv[1:]
if not ipaddress.IPv4Address(addr).is_private or nguid==host or any(str(uuid.UUID(s))!=s or not uuid.UUID(s).int for s in (nguid,host)):
    raise ValueError("Invalid local storage identities")
records=json.loads(subprocess.check_output(["ip","-j","-4","addr","show","scope","global"]))
if not any(addr==a["local"] for r in records for a in r["addr_info"]):
    raise ValueError("Bind only to the local private address")
PY
[[ -d /var/lib/ceph && -b /dev/rbd/relay/pool ]]
rbd=$(readlink -e /dev/rbd/relay/pool)
[[ $rbd =~ ^/dev/rbd[0-9]+$ ]]
[[ $(blockdev --getsize64 "$rbd") == 42949672960 && $(blockdev --getro "$rbd") == 0 ]]
[[ -z $(lsblk -no MOUNTPOINTS "$rbd" | tr -d '[:space:]') ]]
cfg=/sys/kernel/config/nvmet
subsystem=nqn.2026-12.dev.virtax:relay-ha-$nguid
host=nqn.2026-12.dev.virtax:relay-worker-$identity
sub=$cfg/subsystems/$subsystem
port=$cfg/ports/1
ns=$sub/namespaces/1
check_target() {
    [[ $(ls -A "$cfg/hosts") == "$host" && $(ls -A "$cfg/subsystems") == "$subsystem" ]]
    [[ $(ls -A "$cfg/ports") == 1 && $(ls -A "$sub/namespaces") == 1 ]]
    [[ $(ls -A "$sub/allowed_hosts") == "$host" && "$sub/allowed_hosts/$host" -ef "$cfg/hosts/$host" ]]
    [[ $(ls -A "$port/subsystems") == "$subsystem" && "$port/subsystems/$subsystem" -ef "$sub" ]]
    [[ $(cat "$ns/enable") == 1 && $(cat "$sub/attr_allow_any_host") == 0 ]]
    [[ $(cat "$ns/device_nguid") == "$nguid" ]]
    [[ $(cat "$port/addr_traddr") == "$addr" && $(cat "$port/addr_trtype") == tcp ]]
    device=$(cat "$ns/device_path")
    if [[ "$device" != "$rbd" ]]; then
        [[ $device =~ ^/dev/loop[0-9]+$ ]]
        [[ $(cat "/sys/block/${device##*/}/loop/dio") == 1 ]]
        [[ $(cat "/sys/block/${device##*/}/loop/backing_file") == "$rbd" ]]
    fi
    [[ $(blockdev --getss "$device") == 4096 && $(blockdev --getsize64 "$device") == 42949672960 ]]
    ss -H -ltn 'sport = :4420' | awk -v want="$addr:4420" '$4 == want { ok++ } END { exit !(NR==1 && ok==1) }'
    echo "RBD namespace active, 4096-byte sectors, restricted to one initiator"
}
if [[ $verify == 1 || -L "$port/subsystems/$subsystem" ]]; then
    check_target
    exit 0
fi
exec 9>/run/relay-nvmet.lock
flock -x 9
modprobe nvmet-tcp
modprobe loop
if ! findmnt -rn -t configfs -M /sys/kernel/config >/dev/null; then
    mount -t configfs none /sys/kernel/config
fi
for base in hosts ports subsystems; do
    [[ -d $cfg/$base && -z "$(ls -A "$cfg/$base")" ]]
done
[[ -z "$(ss -H -ltn 'sport = :4420')" ]]
device=$rbd
created=()
create_dir() {
    mkdir "$1"
    created=("$1" "${created[@]}")
}
# On an incomplete first attempt release only our unpublished, newly created
# resources. Once linked, subsequent attempts only verify the live namespace.
rollback() {
    [[ ! -L "$port/subsystems/$subsystem" ]] || return 0
    set +e
    for path in "${created[@]}"; do
        if [[ $path == "$ns" ]]; then printf '0\n' >"$ns/enable"; fi
        if [[ $path == "$sub" && -L "$sub/allowed_hosts/$host" ]]; then
            unlink "$sub/allowed_hosts/$host"
        fi
        rmdir "$path"
    done
    if [[ $device =~ ^/dev/loop[0-9]+$ ]]; then losetup -d "$device"; fi
}
trap rollback EXIT
if [[ $(blockdev --getss "$device") != 4096 ]]; then
    device=$(losetup --find --show --direct-io=on --sector-size 4096 "$rbd")
    [[ $device =~ ^/dev/loop[0-9]+$ ]]
    [[ $(cat "/sys/block/${device##*/}/loop/dio") == 1 ]]
    [[ $(cat "/sys/block/${device##*/}/loop/backing_file") == "$rbd" ]]
fi
[[ $(blockdev --getss "$device") == 4096 && $(blockdev --getsize64 "$device") == 42949672960 ]]
create_dir "$cfg/hosts/$host"
create_dir "$sub"
printf '0\n' >"$sub/attr_allow_any_host"
ln -s "$cfg/hosts/$host" "$sub/allowed_hosts/$host"
create_dir "$ns"
printf '%s\n' "$device" >"$ns/device_path"
printf '%s\n' "$nguid" >"$ns/device_nguid"
[[ $(cat "$ns/device_nguid") == "$nguid" ]]
printf '1\n' >"$ns/enable"
create_dir "$port"
printf 'ipv4\n' >"$port/addr_adrfam"
printf 'tcp\n' >"$port/addr_trtype"
printf '%s\n' "$addr" >"$port/addr_traddr"
printf '4420\n' >"$port/addr_trsvcid"
ln -s "$sub" "$port/subsystems/$subsystem"
trap - EXIT
check_target

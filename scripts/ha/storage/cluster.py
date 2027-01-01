"""Three-node Ceph backing store for a disposable Virtax HA drill.

The caller owns a pinned SSH connection to each fresh Linux guest. Its
run(i, script, data=None, limit=seconds) returns stdout as bytes, with
stderr separate. Never log the channel data. The monitor bootstrap keys
cross it once and are never put in shell arguments or saved locally.

Each host has a monitor, manager and one 48 GiB sparse-file BlueStore OSD.
Only Virtax can use the shared block image. Never mount a filesystem on it.
Kernel RBD and OSD colocation limits this setup to the disposable drill.
"""

import ipaddress
import json
import shlex
import time
from concurrent.futures import ThreadPoolExecutor
from uuid import UUID

NODES = (0, 1, 2)
DEVICE = "/dev/rbd/relay/pool"


def _addresses(hosts):
    addresses = [ipaddress.IPv4Address(host) for host in hosts]
    if (
        len(addresses) != 3
        or len(set(addresses)) != 3
        or not all(
            any(
                ip in ipaddress.ip_network(net)
                for net in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")
            )
            for ip in addresses
        )
    ):
        raise ValueError("Need three distinct private IPv4 hosts")
    return list(map(str, addresses))


def _parallel(indices, fn):
    with ThreadPoolExecutor(max_workers=3) as pool:
        return list(pool.map(fn, indices))


def _execute(run, hosts, index, script, *, data=None, limit=60):
    args = shlex.join(
        ["sudo", "-n", "bash", "-euo", "pipefail", "-c", _HEADER + script, "ceph", str(index), *hosts]
    )
    return run(index, args, data=data, limit=limit)


_HEADER = r"""
umask 077
i=$1
shift
ips=("$@")
name=relay$i
dir=/var/lib/relay-ha-ceph
own=${ips[$i]}
ip -j -4 address show | python3 -c 'import json,sys
assert any(a["local"] == sys.argv[1] for link in json.load(sys.stdin) for a in link["addr_info"])' "$own"
guard() {
    test -d "$dir"
    test ! -L "$dir"
    test "$(stat -c '%u:%a' "$dir")" = 0:700
    test "$(cat "$dir/hosts")" = "$i ${ips[*]}"
}
"""

_PREFLIGHT = r"""
for tool in ceph ceph-authtool monmaptool ceph-mon ceph-mgr ceph-osd rados rbd; do
    command -v "$tool" >/dev/null
done
modprobe rbd
if test -e "$dir"; then
    guard
else
    for file in /etc/ceph/ceph.conf /etc/ceph/ceph.client.admin.keyring /var/lib/ceph/{mon,mgr,osd}/ceph-*; do
        test ! -e "$file" && test ! -L "$file" || exit 31
    done
    test "$(df -B1 --output=avail /var/lib/ceph | tail -1)" -gt 51539607552
    mkdir -m700 "$dir"
    echo "$i ${ips[*]}" > "$dir/hosts"
fi
"""

# The same binary monmap and CephX keys must reach all three MONs before election.
_SEED = r"""
guard
cd "$dir"
if ! test -f seed/fsid; then
    seed=$(mktemp -d ./seed.XXXXXXXX)
    (
        cd "$seed"
        cat /proc/sys/kernel/random/uuid > fsid
        ceph-authtool --create-keyring mon --gen-key -n mon. --cap mon 'allow *'
        ceph-authtool --create-keyring admin --gen-key -n client.admin \
            --cap mon 'allow *' --cap osd 'allow *' --cap mds 'allow *' --cap mgr 'allow *'
        ceph-authtool mon --import-keyring admin
        monmaptool --create --enable-all-features --fsid "$(cat fsid)" \
            --add relay0 "$1" --add relay1 "$2" --add relay2 "$3" map
    ) >/dev/null
    mv "$seed" seed
fi
cd seed
cat fsid
for file in mon admin map; do base64 -w0 "$file"; echo; done
"""

_MON = r"""
guard
cd "$dir"
IFS= read -r fsid
if test -e fsid; then
    test "$(cat fsid)" = "$fsid"
else
    echo "$fsid" > fsid
fi
for file in mon admin map; do
    IFS= read -r value
    printf '%s' "$value" | base64 -d > "$file.new"
    test -s "$file.new"
    if test -e "$file"; then cmp "$file" "$file.new"; fi
    mv "$file.new" "$file"
done
install -m600 admin /etc/ceph/ceph.client.admin.keyring
cat > ceph.conf <<EOF
[global]
fsid = $fsid
mon_initial_members = relay0,relay1,relay2
mon_host = $1,$2,$3
auth_cluster_required = cephx
auth_service_required = cephx
auth_client_required = cephx
osd_pool_default_size = 3
osd_pool_default_min_size = 2
osd_crush_chooseleaf_type = 1
osd_heartbeat_interval = 2
osd_heartbeat_grace = 10
[mon]
mon_osd_min_down_reporters = 2
[mgr]
public_addr = $own
[osd]
public_addr = $own
cluster_addr = $own
osd_memory_target = 1288490188
osd_objectstore = bluestore
bluestore_block_size = 51539607552
bluestore_block_preallocate_file = false
[client]
rbd_cache = false
EOF
install -m644 ceph.conf /etc/ceph/ceph.conf
mon=/var/lib/ceph/mon/ceph-$name
if ! test -f mon.ready; then
    mkdir "$mon"
    ceph-mon --mkfs -i "$name" --monmap "$dir/map" --keyring "$dir/mon"
    chown -R ceph:ceph "$mon"
    touch mon.ready
fi
systemctl enable --now "ceph-mon@$name"
"""

_DAEMONS = r"""
guard
cd "$dir"
timeout 45 ceph -s >/dev/null
mgr=/var/lib/ceph/mgr/ceph-$name
install -d -m750 -o ceph -g ceph "$mgr"
if ! test -s "$mgr/keyring"; then
    ceph auth get-or-create "mgr.$name" mon 'allow profile mgr' osd 'allow *' mds 'allow *' -o "$mgr/keyring"
    chown ceph:ceph "$mgr/keyring"
fi
systemctl enable --now "ceph-mgr@$name"
if ! test -s osd.uuid; then
    cat /proc/sys/kernel/random/uuid > osd.uuid
    ceph-authtool --gen-print-key > osd.secret
fi
if ! test -s osd.id; then
    printf '{"cephx_secret":"%s"}\n' "$(cat osd.secret)" | ceph osd new "$(cat osd.uuid)" -i - > osd.id
fi
id=$(cat osd.id)
[[ $id =~ ^[012]$ ]]
osd=/var/lib/ceph/osd/ceph-$id
if ! test -f osd.ready; then
    mkdir "$osd"
    ceph auth get "osd.$id" -o "$osd/keyring"
    # No symlink or host disk. BlueStore creates its own sparse block file.
    ceph-osd -i "$id" --mkfs --osd-uuid "$(cat osd.uuid)"
    test -f "$osd/block"
    test ! -L "$osd/block"
    test "$(stat -c %s "$osd/block")" = 51539607552
    chown -R ceph:ceph "$osd"
    touch osd.ready
fi
systemctl enable --now "ceph-osd@$id"
"""

_POOL = r"""
guard
cd "$dir"
for n in {1..40}; do
    if ceph -s -f json | python3 -c 'import json,sys
s=json.load(sys.stdin)
sys.exit(0 if s["mgrmap"].get("available") and s["osdmap"].get("num_up_osds") == 3 else 1)'; then break; fi
    if test "$n" = 40; then echo "Ceph daemons not ready" >&2; exit 42; fi
    sleep 1
done
ceph osd pool create relay 32 32 replicated
ceph osd pool set relay size 3
ceph osd pool set relay min_size 2
ceph osd pool set relay pg_autoscale_mode off
rbd pool init relay
if ! rbd ls relay | grep -Fxq pool; then
    rbd create --size 40960 --image-feature layering relay/pool
fi
rbd info --format json relay/pool | python3 -c 'import sys,json
image=json.load(sys.stdin)
assert image["size"] == 40 << 30 and image["features"] == ["layering"]'
ceph auth get-or-create client.relay mon 'profile rbd' osd 'profile rbd pool=relay' \
    mgr 'profile rbd pool=relay' >/dev/null
"""

_MAP = r"""
guard
cd "$dir"
ceph auth get client.relay -o /etc/ceph/ceph.client.relay.keyring
if ! test -b /dev/rbd/relay/pool; then
    rbd device map --id relay -o ms_mode=secure relay/pool >/dev/null
    udevadm settle --timeout=15
fi
test -b /dev/rbd/relay/pool
test "$(blockdev --getsize64 /dev/rbd/relay/pool)" = 42949672960
test "$(blockdev --getro /dev/rbd/relay/pool)" = 0
cat osd.id
"""

_REJOIN = r"""
guard
cd "$dir"
test -f mon.ready
test -f osd.ready
id=$(cat osd.id)
[[ $id =~ ^[012]$ ]]
systemctl start "ceph-mon@$name" "ceph-mgr@$name" "ceph-osd@$id"
"""

_STATUS = r"""
guard
cd "$dir"
test "$(ceph fsid)" = "$(cat fsid)"
ceph -s -f json
printf '\036'
ceph osd pool ls detail -f json
printf '\036'
ceph osd tree -f json
printf '\036'
rbd info relay/pool --format json
printf '\036'
ceph mgr dump -f json
"""

_PROBE = r"""
guard
cd "$dir"
test -b /dev/rbd/relay/pool
test "$(blockdev --getsize64 /dev/rbd/relay/pool)" = 42949672960
device=$(readlink -e /dev/rbd/relay/pool)
[[ $device =~ ^/dev/rbd([0-9]+)$ ]]
sys=/sys/bus/rbd/devices/${BASH_REMATCH[1]}
test "$(cat "$sys/pool")" = relay
test "$(cat "$sys/name")" = pool
test "$(cat "$sys/cluster_fsid")" = "$(cat fsid)"
cat osd.id
cat fsid
cat "$sys/image_id"
"""

_WRITE = r"""
guard
cd "$dir"
cat /proc/sys/kernel/random/uuid > payload
rados -p relay -N relay-verification put probe payload
sha256sum payload | cut -d' ' -f1
"""

_READ = r"""
guard
rados -p relay -N relay-verification get probe - | sha256sum | cut -d' ' -f1
"""


def bootstrap(run, hosts):
    """Start the three replicas, initialize one shared image and return its attestation."""
    hosts = _addresses(hosts)

    def stage(script, **kw):
        return _parallel(NODES, lambda i: _execute(run, hosts, i, script, **kw))

    stage(_PREFLIGHT)
    seed = _execute(run, hosts, 0, _SEED)
    if len(seed.splitlines()) != 4 or not seed.endswith(b"\n"):
        raise RuntimeError("Invalid Ceph bootstrap channel")
    UUID(seed.splitlines()[0].decode())
    stage(_MON, data=seed)
    stage(_DAEMONS, limit=110)
    _execute(run, hosts, 0, _POOL, limit=130)
    stage(_MAP)
    return check(run, hosts)


def _topology(status, pool_list, tree, image, manager, indices, osds):
    quorum = sorted(status["quorum_names"])
    if quorum != [f"relay{i}" for i in indices]:
        return None
    live_hosts = [node for node in tree["nodes"] if node["type"] == "host"]
    live_osds = sorted(
        node["id"] for node in tree["nodes"] if node["type"] == "osd" and node["status"] == "up"
    )
    if len(live_hosts) != 3 or live_osds != sorted(osds):
        return None
    if any(len(host["children"]) != 1 for host in live_hosts):
        raise RuntimeError("Unexpected OSD placement")
    # Recent Ceph versions only report manager availability in the status summary.
    active = manager.get("active_name")
    if not status["mgrmap"].get("available") or not manager.get("available") or active not in quorum:
        return None
    (pool,) = [p for p in pool_list if p["pool_name"] == "relay"]
    if (pool["size"], pool["min_size"]) != (3, 2):
        raise RuntimeError("Unexpected replication policy")
    states = {row["state_name"]: row["count"] for row in status["pgmap"]["pgs_by_state"]}
    if not states or any("active" not in name.split("+") for name in states):
        return None
    if len(indices) == 3 and any("clean" not in name.split("+") for name in states):
        return None
    if image["features"] != ["layering"] or image["size"] != (40 << 30):
        raise RuntimeError("Unexpected shared image")
    return dict(
        monitors=quorum,
        manager=active,
        up_osds=live_osds,
        host_domains=len(live_hosts),
        replicas=pool["size"],
        min_size=pool["min_size"],
        pg_states=states,
        image_id=image["id"],
        image_bytes=image["size"],
        image_features=image["features"],
    )


def check(run, hosts, expected_down=None):
    """Check quorum, replica placement and an independent cross-host write/read."""
    hosts = _addresses(hosts)
    if expected_down is not None and expected_down not in NODES:
        raise ValueError("Unknown failure index")
    live = [i for i in NODES if i != expected_down]
    rows = _parallel(live, lambda i: _execute(run, hosts, i, _PROBE).decode().splitlines())
    osds = [int(row[0]) for row in rows]
    if len(set(osds)) != len(live) or len({row[1] for row in rows}) != 1:
        raise RuntimeError("Inconsistent Ceph members")
    deadline = time.monotonic() + 80
    while True:
        raw = _execute(run, hosts, live[0], _STATUS, limit=45)
        records = [json.loads(record) for record in raw.split(b"\x1e")]
        result = _topology(*records, live, osds)
        if result:
            break
        if time.monotonic() >= deadline:
            raise TimeoutError("Ceph quorum or placement groups did not converge")
        time.sleep(1)
    if any(len(row) != 3 or row[2] != result["image_id"] for row in rows):
        raise RuntimeError("Mapped device does not match the shared Ceph image")
    digest = _execute(run, hosts, live[0], _WRITE).strip()
    copies = _parallel(live[1:], lambda i: _execute(run, hosts, i, _READ).strip())
    if len(digest) != 64 or any(other != digest for other in copies):
        raise RuntimeError("Failed cross-host Ceph write/read")
    return dict(result, fsid=rows[0][1], expected_down=expected_down, probe_sha256=digest.decode())


def rejoin(run, hosts, index):
    """Reattach the original host after recovery, then check three clean replicas."""
    hosts = _addresses(hosts)
    if index not in NODES:
        raise ValueError("Unknown rejoin index")
    _execute(run, hosts, index, _REJOIN)
    _execute(run, hosts, index, _MAP)
    return check(run, hosts)

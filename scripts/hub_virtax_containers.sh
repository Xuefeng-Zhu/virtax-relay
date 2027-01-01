#!/bin/bash
# Disposable EFI guest only. No credentials, host mounts, ingress or external registry.
set -euo pipefail
umask 077
cd /opt/northwind
[[ $(hostname) == northwind-efi && $EUID == 0 && -e /etc/cloud/cloud-init.disabled ]]
test "$(cat /sys/class/block/vda/serial)" = boot
sha256sum --strict --check producer.sha256
read -r producer path < producer.sha256
[[ $path == app/cron.py && $producer =~ ^[0-9a-f]{64}$ ]]
install -d -m 700 /var/lib/relay-lab
stage() { echo "$1" > /run/northwind-stage; }
stage disks
udevadm settle
for name in postgres redis; do
    disk=
    for dev in vdb vdc; do
        if [[ $(cat "/sys/class/block/$dev/serial") == "$name" ]]; then
            [[ -z $disk ]]
            disk=/dev/$dev
        fi
    done
    [[ -b $disk && $(blkid -s TYPE -o value "$disk") == ext4 ]]
    dest=/srv/northwind/$name
    mkdir -p "$dest"
    if ! mountpoint -q "$dest"; then mount -t ext4 -o nodev,nosuid,noexec "$disk" "$dest"; fi
    [[ $(findmnt -n -o SOURCE "$dest") == "$disk" ]]
    mkdir -p "$dest/data"
done
stage network
source_ip=$(python3 -c 'import json;print(json.load(open("lan.json"))["source"])')
peer_ip=$(python3 -c 'import json;print(json.load(open("lan.json"))["peer"])')
for link in /sys/class/net/*; do
    if [[ $(basename "$(readlink -f "$link/device/driver")") == virtio_net ]]; then
        iface=${link##*/}
        ip link set "$iface" up
        ip addr replace "$source_ip/24" dev "$iface"
    fi
done
[[ -n ${iface:-} ]]
if ! docker network inspect northwind >/dev/null 2>&1; then docker network create northwind; fi
stage images
if [[ ! -f initialized ]]; then
    (cd cache; sha256sum -c images.sha256; sha256sum -c wheels.sha256)
    for image in python postgres redis; do
        docker image load --input "cache/$image.tar"
    done
    stage dependencies
    mkdir -m 755 -p lib
    docker run --rm --network none --pull=never -v "$PWD/cache/wheels:/packages:ro" -v "$PWD/lib:/lib-app" northwind-python:lab \
      python -m pip install --disable-pip-version-check --no-compile --no-index --no-cache-dir --find-links=/packages \
      --target=/lib-app 'psycopg[binary]==3.3.3' redis==5.2.1
    chmod -R a+rX lib
    if [[ ! -s /var/lib/relay-lab/db ]]; then
        python3 -c 'import secrets;print(secrets.token_hex(24))' > /var/lib/relay-lab/db
        python3 -c 'import secrets;print(secrets.token_hex(24))' > /var/lib/relay-lab/cache
    fi
    touch initialized
fi
export POSTGRES_PASSWORD="$(cat /var/lib/relay-lab/db)" REDISCLI_AUTH="$(cat /var/lib/relay-lab/cache)"
export PGPASSWORD="$POSTGRES_PASSWORD" QUEUE_PASSWORD="$REDISCLI_AUTH" API_VERSION=42
launch(){
    local name=$1
    shift
    stage "$name"
    if docker inspect "northwind-$name" >/dev/null 2>&1; then
        if [[ $name == cron ]]; then
            # The running process may predate a refreshed read-only bind mount.
            [[ $(docker inspect -f '{{index .Config.Labels "relay.producer"}}' northwind-cron) == "$producer" ]]
        fi
        if [[ $(docker inspect -f '{{.State.Running}}' "northwind-$name") != true ]]; then
            docker start "northwind-$name"
        fi
    else
        docker run -d --pull=never --network northwind --name "northwind-$name" --network-alias "$name" "$@"
    fi
}
wait_ready(){
    for i in {1..90}; do
        if "$@" >/dev/null 2>&1; then return 0; fi
        sleep .3
    done
    return 1
}
launch pg -e POSTGRES_USER=orders -e POSTGRES_PASSWORD -p "$source_ip:5432:5432" \
    -v /srv/northwind/postgres/data:/var/lib/postgresql/data northwind-postgres:lab
launch redis -e REDISCLI_AUTH -v /srv/northwind/redis/data:/data northwind-redis:lab \
    sh -c 'exec redis-server --requirepass "$REDISCLI_AUTH" --appendonly yes --appendfsync always'
stage database
wait_ready docker exec northwind-pg pg_isready -h 127.0.0.1 -U orders -d orders
wait_ready docker exec northwind-redis redis-cli ping
if [[ ! -f /var/lib/relay-lab/wal-configured ]]; then
    # This isolated peer alone can receive the synthetic WAL. Guest login/replication
    # accounts never carry a password for another environment.
    docker exec northwind-pg psql -XAtq -U orders -d orders -v ON_ERROR_STOP=1 \
      -c "DO \$\$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='relaywal') THEN CREATE ROLE relaywal LOGIN REPLICATION; END IF; END \$\$;"
    docker exec northwind-pg sh -c 'echo "host replication relaywal $1/32 trust" >> "$PGDATA/pg_hba.conf"' -- "$peer_ip"
    docker exec northwind-pg psql -XAtq -U orders -d orders -c 'SELECT pg_reload_conf()'
    touch /var/lib/relay-lab/wal-configured
fi
opts=(--user 65534 --workdir /app -v "$PWD/app:/app:ro" -v "$PWD/lib:/lib-app:ro" -e PYTHONPATH=/lib-app)
for job in observer api web cron worker; do
    flags=()
    script="$job.py"
    case $job in
        api|cron) flags=(-e API_VERSION -e PGPASSWORD -e QUEUE_PASSWORD);;
        web) flags=(-p "$source_ip:8080:8080");;
        observer) script=sink.py;;
    esac
    if [[ $job == cron ]]; then flags+=(--label "relay.producer=$producer"); fi
    launch "$job" "${opts[@]}" "${flags[@]}" northwind-python:lab python -B -u "$script"
    if [[ $job == cron ]]; then
        [[ $(docker exec northwind-cron sha256sum /app/cron.py) == "$producer  /app/cron.py" ]]
    fi
    if [[ $job == api || $job == web ]]; then
        port=8000
        if [[ $job == web ]]; then port=8080; fi
        wait_ready docker exec northwind-observer python -c "from urllib.request import urlopen;urlopen('http://$job:$port/orders',timeout=2)"
    fi
done
stage ready

#!/usr/bin/env bash
# Dedicated lab hosts only. Run after database and Point configuration.
set -euo pipefail
umask 077
cd "$(dirname "$0")"
conf=/etc/relay-ha
units=/etc/systemd/system
[[ $EUID == 0 && -f $conf/layout.json ]]
[[ $# == 0 || ( $# == 2 && $1 == --worker-ip && $2 =~ ^[0-9.]+$ ) ]] || {
    echo "Usage: sudo bash install-controller.sh [--worker-ip ADDRESS]" >&2
    exit 2
}

# A power cut immediately after 'install' can leave an empty (masked) unit.
# Persist the replacement before renaming, then sync the enable links as well.
publish() {
    local tmp
    tmp=$(mktemp "$1.XXXXXXXX")
    cat > "$tmp"
    chmod "$2" "$tmp"
    sync "$tmp"
    mv -fT "$tmp" "$1"
}

if [[ $# == 2 ]]; then
    /usr/bin/python3 -I -B pg/routes.py --check-worker "$2"
    if [[ -e $conf/worker-ip ]]; then
        [[ $(cat "$conf/worker-ip") == "$2" ]]
    else
        printf '%s\n' "$2" | publish "$conf/worker-ip" 600
    fi
    publish "$conf/routes.py" 600 < pg/routes.py
    publish "$units/relay-db-source.service" 644 < pg/relay-db-source.service
fi
publish "$units/relay-controller.service" 644 < relay-controller.service
systemctl daemon-reload
if [[ $# == 2 ]]; then
    systemctl enable relay-db-source.service
    systemctl restart relay-db-source.service
fi
systemctl enable --now relay-controller.service
sync -f "$conf" "$units" /home/ubuntu/relay /home/ubuntu/.relay-ha
cmp relay-controller.service "$units/relay-controller.service"
systemctl is-active --quiet relay-controller.service

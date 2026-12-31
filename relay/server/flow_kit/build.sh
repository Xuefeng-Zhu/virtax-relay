#!/bin/bash
set -eu
D="$(cd "$1" && pwd -P)"
{ [ -f "$D/src/app/layout.tsx" ] || [ -f "$D/app/layout.tsx" ]; } && [ -f "$D/node_modules/next/dist/bin/next" ]
NODE=$(node -p 'process.execPath')
SB="$PWD/server/app_build.sb"
cd "$D"
mkdir -p .tmp .home
ulimit -t 110
exec env -i PATH="$(dirname "$NODE"):/usr/bin:/bin" HOME="$D/.home" TMPDIR="$D/.tmp" LANG=en_US.UTF-8 NODE_ENV=production NEXT_TELEMETRY_DISABLED=1 NEXT_PRIVATE_BUILD_WORKER=1 /usr/bin/sandbox-exec -D "ROOT=$D" -D "NODE=$NODE" -f "$SB" "$NODE" node_modules/next/dist/bin/next build ${2:-}

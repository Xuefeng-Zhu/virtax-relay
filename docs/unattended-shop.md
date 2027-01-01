# Start a browser repair and come back for the decision

A Relay owner can authorize a single bounded run from Projects. The first review binds the repository, requirement, CLI identities, workspace grant and rules. After Start, the controller owns the stage transitions. Closing the browser is safe. Keep the private controller and local database running.

## Local setup

This lane uses macOS with sandbox-exec, Chrome, Git, Node 24, npm, Relay's Python 3.13 environment and PostgreSQL. Complete [local setup](../README.md#run-locally), then run `npm ci` and `npm run build` under `web/` if these have changed. The shop checker needs the locked TypeScript 5.9.3 compiler API. Relay builds its UI with TypeScript 7. The optional evidence tests need no CLI calls.

The input is the [MIT Shopfront application at d8312b6](https://github.com/OzgurVatandas/shopfront-next/tree/d8312b622424407a2c204cf7cefac6ad9c964070), included with its license and SHA-256 manifest. Populate the local npm cache once. Use the repository root for the following commands.

```sh
(
  set -eu
  CACHE="$PWD/.local/shop-cache"
  WORK="$(mktemp -d)"
  trap 'rm -rf "$WORK"' EXIT
  cp server/shop_assets/upstream/package{,-lock}.json "$WORK/"
  cd "$WORK"
  HOME="$WORK" npm ci --ignore-scripts --no-audit --no-fund --cache "$CACHE"
)
```

In a private terminal with an eligible Vibe Pro subscription and pay-as-you-go disabled, run

```sh
PYTHON=.venv/bin/python
"$PYTHON" -I -c 'import sqlite3' 2>/dev/null || PYTHON=.venv-sqlite/bin/python
env -i PATH="$PATH" HOME="$HOME" LANG=en_US.UTF-8 TMPDIR=/tmp \
  "$PYTHON" -Bu -m server.shop_launcher --allow-one-shop-run --confirm-vibe-pro
```

An operator with another approved zero-cost implementation can replace `--confirm-vibe-pro` with `--agent-config /absolute/path/to/config.json` following the [agent CLI protocol](agent-cli.md). Only use trusted adapters with independently verified usage limits. A reported zero alone cannot enforce another vendor's billing. Keep the one-use permit private. It expires after 30 minutes and cannot be used twice. Local fixture profiles are test identities. Do not expose this launcher to a network or give a browser arbitrary command or repository privileges.

1. Open [Relay](http://127.0.0.1:18972/), **Open projects → New GitHub task** in Atlas. Connect the simulated Atlas Linux pool if needed. For a stale grant, explicitly reconnect from Compute and return to Projects.
2. **Create task → Approve plan**. Review the fixed cart policy and assigned agents. Neither step starts an agent.
3. Enter the local permit and choose **Start unattended run** once. Save the task URL or find it later under Tasks. The live task allows two evaluations (original and candidate), five QA calls and one coding call plus at most one correction before compilation. The run deadline is 15 minutes.
4. Review the original and repaired screenshots, reload state, check table, actual patch, agent responses and digest. Only the owner with a current grant can select the verified change for local export. Nothing opens a PR or submits an order.

## What runs automatically

Relay verifies the pinned files and prepares an offline install without lifecycle scripts. It compiles Tailwind locally, substitutes system fonts for Google's build-time fetch, runs Next.js static export with webpack and checks the upstream Jest suite. The build and test commands use the macOS build profile. They are fixed. No model can supply a command. Chrome serves the result only on loopback.

The approved scenario is repeated additions near a ten-item limit. QA chooses a visible product, two allowed quantities whose sum crosses that limit and the visible cart link. The runner controls the allowed action types and order. QA receives real browser observations, including the cart after reload. A failed baseline needs both a QA finding and a failed observed check. A different coding session receives the issue and the public component. It authors a bounded TypeScript function body. Relay owns the component wiring. A syntax allowlist and a non-executing interpreter check all 110 current/requested quantity pairs. An explicitly rejected proposal may get one correction. Unknown CLI outcomes, unavailable tooling and invalid evidence never trigger a blind retry.

A fresh copy gets the validated change. Relay rebuilds, reruns upstream tests and repeats the recorded actions in a fresh Chrome context. A separate QA call judges the new observations without seeing the patch. All 14 browser checks, a passing verdict, source lineage, matching role calls, screenshot integrity and the report digest must agree. A failed retest does not authorize more changes. Held work requires inspection. Source isolation uses a local POSIX fork after the browser runs. Builds use separate directories. This flow does not use native Virtax or a real cloud pool, and it does not promise unattended recovery after a controller crash.

## Inspect the captured trial

If the evidence directory is present in your copy, these commands only verify files.

```sh
"$PYTHON" output/unattended/check.py
RELAY_REAL_SHOP_REPORT="$PWD/output/unattended/report.json" \
  "$PYTHON" -m pytest -q tests/test_shop_auto.py tests/test_shop_seal.py
```

The checks compare an archived trace and digests. A local database and unsigned evidence files are within the operator's trust boundary.

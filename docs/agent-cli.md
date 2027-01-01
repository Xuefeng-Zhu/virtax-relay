# Choose your coding and QA agents

A private Relay launcher binds two roles to one reviewed task. Coding proposes a change and can repair it once. QA plans a probe and judges browser observations in separate sessions. Relay drives Chrome, checks the results independently, and requires a human decision before exporting a draft.

A workstation operator chooses the executables at launcher startup. A plan records the agent ID, model, protocol and configuration fingerprint for each role. Review those in the plan and again in the terminal. Changing a role or replacing its executable blocks execution under the previous approval. Save a new plan using the intended configuration. There is no provider fallback.

## Try the interface without a model

From the repository root, complete [local setup](../README.md#run-locally) first. The following example uses two role profiles with the same deterministic Python fixture. It needs an executable `/usr/bin/python3` with SQLite support for the sample environment. It never invokes a model. The fixture reports synthetic token counts for protocol tests only.

```sh
PYTHON=.venv/bin/python
"$PYTHON" -I -c 'import sqlite3' 2>/dev/null || PYTHON=.venv-sqlite/bin/python
mkdir -p .local
"$PYTHON" - <<'PY'
from hashlib import sha256
from pathlib import Path
import json
adapter = Path("tests/fixtures/order-agent-cli").resolve()
profiles = {role: dict(id="offline-" + role, model="fixture-" + role,
    executable=str(adapter), sha256=sha256(adapter.read_bytes()).hexdigest())
    for role in ("coding", "qa")}
config = Path(".local/fixture-agents.json")
with config.open("x") as out:
    json.dump(profiles, out, indent=2)
config.chmod(0o600)
PY
"$PYTHON" -m server.order_broker --port 8788 --agent-config .local/fixture-agents.json
```

The example creates its configuration once. For later sessions use the last command with the same Python environment. Start in [Projects](http://127.0.0.1:8788/) as Atlas owner. Choose **Create order task → Offline CLI fixture**. Use the suggested shipment request. Keep the four proposed columns. Connect a simulated pool and save the plan. Approve it, review the terminal request and confirm only the expected two fixture IDs. Start the run explicitly. The first candidate stays on the current page. Inspect the missing shipments, the repair, both downloads and the approval action. Exporting the ZIP only writes a local file.

The [public field workflow](github-journey.md) has a separate launcher and [reference CLI](../tests/fixtures/journey-agent-cli). It uses the same role contract with focused plan, code and review messages. You can try the two offline roles with `./journey-demo` after local setup.

## Connect a different CLI

Use a separate local JSON file with exactly two entries, `coding` and `qa`. Each has four required fields.

| Field | Meaning |
| --- | --- |
| `id` | Short lowercase slug for this adapter. The name `vibe` is reserved. |
| `model` | Pinned model identifier of at most 64 letters, numbers, underscores, hyphens or dots. Start with a letter or digit. Reserve the `fixture-` prefix for offline tests. |
| `executable` | Absolute path to a trusted, operator-installed executable implementing the protocol below. |
| `sha256` | Lowercase SHA-256 of that executable, checked on loading and before use. |

Choose distinct executables or reuse one implementation. Keep the configuration file user-owned and private. Use regular files, without symlinks at the file name or group or world write permission. Keep the parent directories, interpreters and downstream tools under operator control. The digest covers the adapter file, not its dependencies or the identity of a remote model.

Use **one** launch option. Replace `--confirm-vibe-pro` with `--agent-config /absolute/path/to/profiles.json` in the [GitHub app](github-app.md), [GitHub form](github-form.md) or [order](order-agent.md) launcher. The built-in Vibe route retains its own Pro allowance check. A custom configuration uses the two supplied profiles. The browser cannot supply executables, flags, environment variables or credentials. The older repository text editor and native Live Factory handoff still have separate, provider-specific contracts. Historical reports keep their original provider.

### Adapter contract

An existing CLI that uses a different format needs a small trusted wrapper. See the [executable test adapter](../tests/fixtures/order-agent-cli) for the input and output shape. Translate the request to a fresh, single-turn, no-tools invocation with fixed arguments. Forward only the prompt through standard input. Return the provider's actual output and usage. Do not put prompt content into shell commands.

- One process per call, no arguments. Relay provides a private temporary working directory and home, a minimal system PATH, locale and temporary directory. Normal login files and inherited API variables are unavailable. There is no automatic account setup.
- Standard input contains a single UTF-8 JSON line with `protocol` set to `relay-cli/1`, `role` set to `coding` or `qa`, `model`, `prompt`, `prompt_sha256`, `tools` set to false and `max_cost_usd` set to zero. Prompt limit is 64 KiB.
- Return one JSON object on standard output. Echo `protocol`, `role`, `model` and `prompt_sha256`. Add `text`, `version` in numeric major.minor.patch form, `steps` equal to 1, `tools` false, `cost_usd` zero and `usage` with nonnegative integer `input_tokens`, `output_tokens`, `total_tokens` and `cached_input_tokens`. Total must be positive. Do not add extra fields. A successful call exits zero within 90 seconds and returns at most 32 KiB.
- The adapter must establish zero incremental cost **before** invoking the provider. Refuse if billing, tool restrictions, isolation, or real usage reporting cannot be guaranteed. Relay validates the report after the call. This cannot prevent a dishonest adapter from charging or accessing other files. Adapters run under the operator's OS identity. This is a trusted local integration, not a sandbox for untrusted programs.
- The server checks the two role assignments, prompt and response hashes, approved plan and execution ledger. A missing or ambiguous reply stops the run for review. A valid proposal that fails business QA may use the single approved repair. The ledger and terminal approval remain outside the CLI.

The app supports the two reviewed public project layouts, the form lane accepts constrained HTML attributes, and the order lane accepts one bounded exporter change. Choosing a CLI does not authorize additional project types, commands or publication.


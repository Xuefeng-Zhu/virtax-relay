# A coding agent with a bounded edit surface

For the live guest continuity experiment see [Agent Point on AWS](agent-point.md). The separate console replay below uses earlier model proposals and emulated lifecycle operations.

Run `./demo --agent --serve` for a fresh local replay. Open the printed loopback address and use the temporary synthetic operator token at the printed file path. The token stays in browser memory. Ctrl+C removes the temporary account file, workspace and private PostgreSQL database. The trial saves a new output directory under `output/`. Omit `--serve` to verify and exit. The normal `./demo` remains a separate, unauthenticated local fixture.

![Replay of the two recorded fee patches](agent.png)

[Phone layout](agent-mobile.png) · [Recorded proposals and test results](../results/agent/trial.json) · [Operation history](../results/agent/ledger.json) · [Selected fee.py](../results/agent/fee.py)

## What actually ran

On December 28, 2026 OpenCode v2.6.7 called Sybil DeepSeek V4.1 Flash 1214 on two synthetic prompts. The controller, private PostgreSQL, HTTP operations, standalone Python resident, file writes and checks ran locally. The Virtax lifecycle used the emulator. The [EC2 pair](aws-pair.md) and [single worker](aws-trial.md) used the original duration task. Neither AWS experiment sent code to a model.

1. A disposable workspace starts with `fee.py` returning zero. First implement free parking through minute 15, then 125 cents per started 30 minutes. The model receives this requirement, the synthetic file and relevant failing cases. The adapter asks for a single replacement expression, validates it and submits it under the agent role. The initial patch passed 7 of 9 groups. It charged 6,000 cents at 1,440 minutes.
2. Take a Point, hibernate main and fork capped from the saved state. The second model call receives the first edit, failures and a new requirement to cap fees at 1,000 cents. It returns a different expression. The new branch passes all nine groups. The controller computes expected fees independently at each integer minute from 0 to 1440. The last group fails on even one mismatch.
3. Wake main, reread both branches and check the original still has its first patch. The harness switches to a synthetic operator to select the passing file. Downloaded bytes must match the disk file and the selected SHA-256. The agent itself lacks selection authority.

The adapter controls orchestration. Two isolated model calls propose code. There is no autonomous shell or persistent model conversation. The controller tests a small Python arithmetic grammar with an AST interpreter. It never imports the candidate or calls Python eval. The standalone resident in a temporary local repository checks the same revisions on disk. Its process is separate from the emulated VM states.

## Repeating the live model path

The default replay makes no model calls and compares both synthetic input hashes. The recorded fixture uses a pinned free-only host configuration. On that configured machine only, explicitly request `./demo --agent --live-free` for a new run. The [bridge](../scripts/sybil.py) requires the existing OpenCode provider URL and reviewed per-request guard digest, checks the exact model's public catalog entry for `unbilled: true` before each prompt and enforces an expiry buffer. It disables OpenCode tools and MCP for both calls. No credentials, prompts from private repositories, local models or paid fallback are bundled. Missing proof of eligibility stops the attempt. The catalog is evidence at request time, not a final invoice. The archived trial records accepted expressions and prompt digests, without provider session credentials.

## Authority and limits

In a separately launched scoped controller, set `RELAY_OPERATORS_FILE` to an owner-only 0600 JSON file. The top level maps account names to objects with `tenant`, `role` and `token_sha256`. Generate independent, high-entropy bearer tokens outside the repo. Save only their lowercase SHA-256 digests. The isolated demo generates synthetic credentials automatically. Requests send `Authorization: Bearer <token>` to loopback. Each API call reloads the file. An invalid file fails closed. Removing access blocks new requests, including retries. Already accepted jobs continue reconciliation. The run's current report policy is checked again at mock delivery.

| Role | Scope within its tenant |
| --- | --- |
| read | List, review and download |
| agent | Fee runs only. Start, inspect, edit, capture, fork, restore, hibernate and wake |
| operator | Both tasks, including selection, policy, mock reports, move and cleanup |

Tenant-scoped starts have independent idempotency namespaces. Operations check run ownership. Commands against a branch require its current generation. The default unscoped console sees only unowned duration runs. The [authorization tests](../tests/test_access.py) cover cross-tenant read, write and artifact access, same-key requests, revocation and restart without the account file.

These are application checks on a trusted host. The roles share a database, reconciler and host. There is no tenant-specific VM admission control, production identity broker, audit of individual principals on every durable action, arbitrary repository execution, real external write guarantee, credential brokerage, HA or automatic failover. The HTTP example is confined to loopback. Protect any remote transport separately.

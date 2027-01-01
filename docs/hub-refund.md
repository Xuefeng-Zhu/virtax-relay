# Hub duplicate-refund drill

    python -m scripts.hub_refund_lab --build PATH
    pytest tests/test_hub_refund_lab.py

Use Python 3.13 with the repository dependencies, the bundled PostgreSQL installation, Git and a local Docker builder. Leave `DOCKER_HOST` unset. The active Docker context must use a local Unix socket. Preload the pinned PostgreSQL and Redis images. Pass an existing Northwind API build directory containing `summary.json` and the OCI layout as `PATH`. The default run works offline.

The drill starts with two paid orders. Two sequential requests each ask to refund 500 units on order 1105 with different request IDs. Order 1106 stays paid throughout reproduction and QA. All effects stay in disposable data stores.

| Build | Constraint | Expected refund records | Worker effects |
| --- | --- | ---: | ---: |
| Reproduction | None | 2 | 2 |
| Candidate 1 | Unique request ID | 2 | 2 |
| Candidate 2 | Unique order ID | 1 | 1 |

## What runs

1. The fixture commits an endpoint, migration, worker and executable regression test to a private temporary Git repository. It extends a cached API image. The original Northwind Web process serves the order page.
2. Before any business process starts, the lab captures a PostgreSQL dump and the single persistent string in the synthetic Redis database. Both stores must agree on a random marker. Each reproduction, QA or preview environment restores and verifies the same data on a separate private network. Migrations run twice.
3. The Hub controller runs on its own PostgreSQL instance. No Task workspace exists before plan approval. The editor reads the commit pinned to the Development Base. A failed first candidate schedules a retry with the verified failing checks. A fresh editor reopens the same Task tree. Both review diffs are compared against the original commit.
4. Two project members redeem separate tickets for the same fixed B2 preview. One refunds 1105. The other sees the result, attempts a duplicate and refunds 1106. Both see exactly two completed refunds. The gateway blocks anonymous requests and an existing session after revocation. A synthetic owner accepts the candidate. The drill stops before PR creation.

The drill verifies the reproduction before editing and checks each attempt before issuing its QA receipt. It compares the full ledger, amounts, request IDs, Worker messages, the untouched second order, Redis counters, page, migration and test result. A matching row count with an unexpected order or amount stops the drill. Each report carries a digest of the reproduction, build identity and observations. The expected duplicate on the first candidate still produces a failing report for the retry.

Results go to `output/hub-refund-<random>/report.json`. Compare the source and build digests, initial data, database rows, Redis counters, worker messages, page checks, candidate reports and preview results. The original development copy must still have two paid orders, an empty queue and zero effects. The process returns status 1 on failed checks and omits exception messages that might include credentials.

## Optional live repair

Append `--kiro-retry` to spend Kiro credits on one synthetic exercise after B1 fails. This requires a signed-in Kiro CLI with Sonnet 5.6 access. The separate CLI runs in an empty directory with workspace configuration disabled and no trusted tools. It receives a fixed toy question. No repository content, database dump, model feedback payload or user prompt is interpolated. Only a narrowly validated conflict clause, index statement and count assertion can enter the fixture. The independent database, queue and preview checks still decide the outcome. A missing or invalid response fails the run. The default B2 and all B1 changes are deterministic.

## Limits

- Service permissions, physical VM identities, Point metadata and owner actions use fixtures. Git commits, container images, database writes, worker effects and request handling run locally. The preview exercises the gateway through a test client and a loopback bridge.
- A quiescent logical copy of this small dataset proves repeatable starting conditions. Live RAM, open connections, arbitrary Redis values, crash recovery and cross-host storage remain separate Virtax tests.
- This exercise assumes a single full refund per order. It does not address partial refunds, concurrent requests, worker crashes or a real payment processor.

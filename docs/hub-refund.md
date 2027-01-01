# Hub duplicate-refund drill

    python -m scripts.hub_refund_lab --build PATH
    pytest tests/test_hub_refund_lab.py

Use Python 3.13 with the repository dependencies, the bundled PostgreSQL installation and a local Docker builder. Leave `DOCKER_HOST` unset. The active Docker context must use a local Unix socket. Preload the pinned PostgreSQL and Redis images. Pass an existing Northwind API build directory containing `summary.json` and the OCI layout as `PATH`. The drill performs no downloads.

Each run starts with two paid orders and zero refunds. Two requests each ask to refund 500 units on order 1105. The second has a different request ID. Order 1106 stays paid. All effects stay inside the temporary databases.

| Build | Constraint | Expected refund records | Worker effects |
| --- | --- | ---: | ---: |
| Reproduction | None | 2 | 2 |
| Candidate 1 | Unique request ID | 2 | 2 |
| Candidate 2 | Unique order ID | 1 | 1 |

Results go to `output/hub-refund-<random>/report.json`. Compare the build digests, initial states, PostgreSQL rows, Redis counters, worker messages, page checks, and candidate QA reports. The original development copy must still have two paid orders, an empty queue and no effects. The process exits with status 1 on failed checks. Error reports omit exception messages that might contain credentials.

## What runs

The fixture extends the cached API image with a refund endpoint, migration, refund worker and executable regression test. The unmodified Northwind Web process serves the order page. Each environment has a private Docker network with PostgreSQL and Redis. The migration runs twice to check repeatability. The test reads the HTML response and compares the records and worker logs independently.

The Hub controller uses its own temporary PostgreSQL database. The plan must be approved before Editor changes any files. A failed QA report schedules a second attempt. Both QA operations reference the same pre-edit Point and run their own immutable image with a fresh seed.

## Scope and limitations

- The drill covers one order and two sequential requests. It does not test concurrent requests or worker crashes.
- The model supplies two deterministic changes. Source grants, base SHA, VM identities and Point metadata are simulated.
- The fixture reconstructs equivalent database state by seeding each stack. It does not perform a physical snapshot restore or contact a payment processor.
- The unique-order policy is specific to this full-refund example. Partial refunds require a different business rule.

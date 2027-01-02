# Northwind on Render

This public walkthrough lets a visitor create a task, review a change, approve a
deployment, investigate a shipment incident, approve the repair and retry the
backlog separately. Reset starts a new guest session.

The server runs Relay's durable workflow engine on an isolated PostgreSQL queue.
Activity handlers return scripted Northwind results. The Evidence tab reads the
verified [archived trial](../results/hub-handoff/trial.json). No model runs, guest
machines, GitHub writes, production deployments or real order changes take place.

## Deployment

Use the repository's [Blueprint](../render.yaml) on `codex/relay-software-hub`.
Review the one Web instance and free database before applying. Render supplies
`SHOWCASE_DATABASE_URL` over its internal network. Do not point it at an existing
controller ledger. No other credentials are needed. The public entry point is
`server.showcase:create_app`, separate from the authenticated controller.

Guest cookies expire after 24 hours. New task creation prunes expired runs and
limits the queue to 3,000 runs. The Web instance runs a single embedded workflow
worker. Redeploying preserves approvals while the database is available. Changing
the Web plan to Free allows idle spin-down. Keep the Blueprint plan in sync with
the effective plan. [Free Render Postgres](https://render.com/docs/free) expires
after 30 days, independently of Web billing.

## Checks

- Run `python -I -B -S scripts/verify_hub_trial.py` to check the archived evidence.
- With the project's test dependencies, run `python -m pytest -q tests/test_showcase.py`.
- From `web/`, run `npm ci` and `npx vite build --config vite.showcase.ts`.
- From the repository root, run `node scripts/check_showcase.cjs "$DEMO_URL" output/guest-check`
  with Chrome installed. This creates two synthetic runs and verifies visitor
  isolation, approvals across reloads, recovery and reset.

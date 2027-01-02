# Northwind on Render

[Open Relay](https://virtax-relay.onrender.com/) or go directly to
[Northwind Orders](https://virtax-relay.onrender.com/app#/p/northwind).
The public build loads the regular React entry point, Hub workspace and project
pages. The Compute tab also uses Fleet's sample cluster and host controls.

## Try the workflow

1. In Compute, select **Add compute**, inspect the sample cluster and authorize
   a worker. You can also explore Northwind immediately without linking compute.
2. Open Northwind and select **New API task**. Steer the prefilled example,
   approve its plan, inspect Changes and Tests, and share the preview.
3. Accept the candidate, open and check the simulated pull request, then use
   **View deployment** and approve it. Follow the shipment incident.
4. Inspect the investigation evidence and open the linked repair task. Review
   and release the fix. Approve compensation separately, then close the incident.
5. Try a new project or use **Reset** to start over in this browser.

The public backend implements the Hub API for isolated guest workspaces. The
PostgreSQL transaction stores each change together with its durable workflow
decisions. Guest inputs affect plans and feedback. The patch, QA outcomes and
preview use fixed examples regardless of prompt. The API release in Northwind
triggers the incident scenario. Investigation evidence includes a separate
[archived trial](../results/hub-handoff/trial.json). No live models, provider
connections, external writes, untrusted builds or guest machines are used.
Use only synthetic names and instructions. Do not enter credentials or customer
data. A pinned build is scoped to the same browser session.

## Deployment

Use the repository's [Blueprint](../render.yaml) on `codex/relay-software-hub`.
Review the one Web instance and free database before applying. Render supplies
`SHOWCASE_DATABASE_URL` over its internal network. Do not point it at an existing
controller ledger. No other credentials are needed. The public entry point is
`server.showcase:create_app`, separate from the authenticated controller.

Guest cookies and workspace access expire after 24 hours. Creating a session
prunes expired guest records and their workflow runs in batches. Up to 1,500
sessions are admitted, each limited to 160 mutations and 128 KB of serialized
workspace data. Redeploying preserves approvals while the database is available. Changing
the Web plan to Free allows idle spin-down. Keep the Blueprint plan in sync with
the effective plan. [Free Render Postgres](https://render.com/docs/free) expires
after 30 days, independently of Web billing.

## Checks

- Run `python -I -B -S scripts/verify_hub_trial.py` to check the archived evidence.
- With the project's test dependencies, run `python -m pytest -q tests/test_showcase.py`.
- From `web/`, run `npm ci` and `npx vite build --config vite.showcase.ts`.
- From the repository root, run `node scripts/check_showcase.cjs "$DEMO_URL" output/guest-check`
  with Chrome installed. This creates two guest sessions and verifies visitor
  isolation, approvals across reloads, recovery and reset.

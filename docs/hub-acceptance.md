# Software Hub acceptance matrix

The 65 identifiers and dependencies follow the [approved plan](https://chatgpt.com/space/page_5fe64c7321348191b809755d4cacfaea). Each result describes only the stated scope. **Local** covers controlled inputs, adapters, browser or containers. **Lab** indicates an observed Azure experiment on synthetic data. **Partial** identifies a missing part of the requested acceptance. **Failed** records a measured miss in the stated trial. **Pending** identifies an open release gate. These results grant no production authority.

| ID | Depends on | Scope | Verified behavior and limits |
|---|---|---|---|
| C01 | — | local | Old and empty ledgers matched both snapshots. Two cases reran individually because of the macOS shared-memory limit. |
| C02 | — | local | Disposable Northwind orders, independent sink and observer. The EFI container image checks the corrected post-commit producer against the prior guest trial. W1 stays frozen. |
| C03 | — | partial | Dedicated Azure zones and observed worker identities. [Directional CPU compatibility](hub-virtax.md#request-isolation-across-workers) mattered after reallocation. The lab shares control, observation and protection functions. |
| U00 | — | local | Rebuilt the original web client and compared 43 browser observations. |
| C04 | C01 | local | Dedicated and explicit Cloud migrations, repeat startup, mode mismatch rejection. |
| C05 | C04 | local | Real PostgreSQL identities, scoped access, revocation and rejected retries. |
| C06 | C04 | local | Persistent environments and runs, generation checks and a unique live VM per environment. |
| C07 | C05, C06 | local | The controller recovers expired leases after worker process exit. Lost replies trigger read-only reconciliation. Ambiguous effects remain held. |
| C08 | C05, C06 | local | Attached inventory import with tenant and digest checks, no implicit authority. |
| C09 | C07, C08 | local | Project lists and separately versioned review queues. |
| U01 | U00, C05 | local | Existing navigation, session changes and browser history exercised with a local API. |
| U02 | U01, C09 | local | Overview sections and scoped review navigation. |
| V01 | C02, C03 | lab | Captured a live EFI guest with volatile memory and three writable disks. |
| V02 | C03, C06 | partial | Preflight guards, isolated clone networks and three live request phases tested. Independent production credential and routing checks remain open. |
| V03 | V01, V02, C07 | lab | Source advanced past order 1105, three copies stayed at 1105 and a cold control failed the memory check. Two later Docker restores matched each other on two challenges. The old source challenge was unavailable. |
| V04 | V03 | lab | Isolated A/B writes, C unchanged, inventory reconciliation and lost delete receipt. |
| P01 | C02, C03 | lab | Cross-zone PostgreSQL sync blocking and backup recovery, including a missing-WAL rejection. |
| P02 | P01 | lab | Abrupt Azure VM stop, 103 acknowledged orders reconciled, first new acknowledgement waited for the replacement receiver. |
| P03 | C02, C03 | lab | Cache rebuild and persistent Redis loss measured independently, including duplicate consumption. |
| B01 | C05, C06 | partial | Two repositories and a pinned image. Local App verification, owner consent, pinned reads, renewal, disconnection and candidate fencing exercised with PostgreSQL and a simulated provider. Live installation and revocation remain open. |
| B02 | B01, C02, C03, C07 | local | [Private TLS registry](hub-build.md#verify-images-through-a-registry) verified with pinned sources, isolated builds, independent pull, lost manifest reply and zero repeat writes. API correction retained the Web image. External publication and production isolation are unverified. |
| B03 | B02 | local | Deterministic pinned revision and service dependency validation. |
| H01 | V04, B03 | partial | [Managed startup](hub-host.md#managed-development-base) connects six Docker services to the Hub journal. The SDK inventory is offline. Separate tests rejected shared disks and mismatched images. Live provisioning and guest management still need a joined trial. |
| H02 | H01 | partial | [Gateway reader](hub.md#run-the-collectors) verified real requests across two releases with private TLS and separate route epochs. No external domain or certificate. |
| H03 | H02 | local | API-only deployment kept other service versions and isolated data. |
| H04 | H03 | partial | Two private GitHub repositories fed a local TLS registry and six Docker services. Shared API and Cron image, independent Web commit, TLS, migrations, seed, lost reply, failed compilation and corrected refresh verified. Installation grants, VM and Point inventory were simulated. |
| U03 | U01, B03 | local | Project settings show repositories, pinned images, variable references, access and Base build status. Browser tests cover setup, owner confirmation and viewer restrictions. Two projects bound the same repository independently against a simulated App. |
| U04 | U02, U03, H03 | local | Service relationships, list and topology navigation and responsive detail views. |
| U05 | U04, H04 | local | Scoped environments, deployments and logs with project-global Overview. |
| D01 | H04 | lab | [Two Azure workers](hub-virtax.md#planning-on-a-private-development-base) and one writable Task guest after ten Planning submissions, a worker process exit and natural lease expiry. The v42/v43 split was tested locally. |
| D02 | D01 | lab | [Detached Task restore](hub-virtax.md#planning-on-a-private-development-base) on the other host preserved the environment ID, boot file, PostgreSQL and Redis. Conflict handling, stale writers and migration checks remain local tests. |
| D03 | D01 | local | A local Git checkout, a real Kiro Sonnet 5.6 synthetic retry and a bounded process adapter were exercised. The checkout fenced previous writers and rejected a changed installation. The grant was a fixture. |
| D04 | D02, D03 | local | Steering idempotency, revocation, plan boundaries, cumulative diffs and lost write and build receipts. Repeated patches stopped without another build. |
| D05 | D03 | lab | [Three independent QA VMs](hub-refund.md#cross-host-refund-qa) restored the pre-edit Point across hosts. Reproduction and two fixed candidates produced 2, 2 and 1 effects. Task and Base refund data stayed clean. The live Kiro retry and incomplete-evidence checks ran locally. |
| D06 | D02, D05 | lab | [Two members woke one VM](hub-preview.md#two-members-waking-one-vm) across hosts, recovered a lost allocation response, shared a guest order update and verified revocation. The Azure gateway used an in-process client and loopback fixture. TLS, browser retries, feedback and v2/v3 isolation were tested locally. Public routing remains open under H02. |
| U06 | D04, U05 | local | Task workspace, steering, service links, per-candidate QA outcomes and last observed PR integration results. Desktop and touch browser checks used local worker receipts. |
| U07 | U06, D06 | local | Fixed candidate links, comments and rejection of stale decisions. |
| I01 | H04 | partial | Incident-only default and opt-in epoch checks passed locally. A fresh protected source produced six three-disk Points in six scheduled slots. A [separate live latency check](hub-performance.md#latency-protection-trial) vetoed five subsequent slots, preserving the gaps. [Scheduled recovery](hub-performance.md#resuming-scheduled-snapshots) persists across monitor restarts and reports its state to viewers. Hourly coverage and retention tiers remain open. |
| I02 | H04 | local | Runtime, HTTP and business probes, duplicate suppression and escalation. Independent [routine diagnostics](hub.md#run-the-collectors) exercised gateway samples and a physical PostgreSQL backup with WAL beyond the backup end. No production feed configured. |
| I03 | I01, I02 | partial | Separate urgent and recovery lanes, capacity reservations and a real loopback HTTPS delivery with lost-reply reconciliation. External on-call delivery unverified. |
| I04 | I03 | lab | A [fresh cross-host investigation](hub-virtax.md#fresh-incident-diagnosis) verified memory, three disk markers, five source digests, order 1105's conflicting states, one dead letter, clock and non-expiring keys. Changed TTLs tested locally. Both [legacy cuts](hub-virtax.md#restoring-the-retained-docker-cuts) remain unapproved. |
| I05 | I04 | lab | Three distinct [cross-worker restores](hub-virtax.md#request-isolation-across-workers) covered before, waiting and after. No inherited, retry or scheduled delivery reached the private witness. [Scoped replay decisions](hub-incidents.md#using-the-tools-from-a-trusted-repair-policy) were tested separately with local recordings. |
| U08 | I05, U05 | local | Incident and production versions rendered separately with investigation state. |
| R01 | P02, P03, H04 | local | [Four-channel partition](hub-recovery.md#single-writer-during-a-partition) on three isolated Docker networks. Real PostgreSQL and Redis, a private delivery sink and HTTP routing refused the old writer after controller restart and old-node revival. Queue outage held both writers and delivered one private alert. One engine, no physical host claim. |
| R02 | R01 | partial | Abrupt VM stop and cross-zone PostgreSQL promotion verified. Offline SDK takeover transferred resource ownership and captured the successor. Full live writer, route and queue takeover still pending. |
| R03 | P02, P03, H04 | local | [Worker restart and API rollback](hub-recovery.md#application-recovery-without-a-data-restore) preserved volumes, orders and three dead letters. Lost reply reconciled by inspection. Unknown queue format triggered an alert and HTTP 503 after gateway restart. Private containers and synthetic approvals only. |
| G01 | D04, D06, C09 | local | A pinned checkout reached a simulated ready PR after QA retry and review. A changed file, [QA receipt](hub-github.md#candidate-qa-evidence), tested service version or repository grant blocked delivery. |
| G02 | G01 | partial | GitHub App wire tests verify reconciliation and ready PR behavior. No real accepted candidate or live PR. |
| G03 | G02 | partial | Local integration invalidates changed tips, merge trees and dependencies, including a change during provider refresh. On January 1 both private lab main branches were unprotected. GitHub denied access to required checks for the current plan. |
| G04 | G03 | partial | Periodic read-only PR and branch checks, duplicate and missing events, shared repositories, branch reverts and stale gates exercised with mock GitHub transport and real PostgreSQL. Live installation pending. |
| G05 | G04 | lab | [Two independent archives](hub-virtax.md#task-and-shared-preview-archives) restored across hosts after both original VMs were released. Lost replies produced no duplicate guests. Controlled tests covered hours 167 and 168, references and deletion retries. Elapsed-time verification remains open under Q01. |
| U09 | U07, G05 | local | Current-candidate approval, pending receipt and merged/closed presentation with controlled PR outcomes. |
| L01 | I05, R02, R03, C09 | local | Independent CLI staging and owner approvals bind first launch to the full inventory and upgrades to one service. Tested revocation and stale scope rejection. |
| L02 | L01 | partial | Local Docker upgraded only the API after approval. A lost gateway reply led to one switch. Container identity, retained orders, volumes and network were checked. Controlled failures exercised fallback and an uncertain route. No external deployment target. |
| L03 | I05, R02, R03 | partial | Independent dispatch and approved-revision rollback verified with a local runtime and controlled backend. |
| U10 | L02, L03, U08 | local | Release and recovery details with stale target rejection. |
| O01 | U09, U10 | lab | [Cross-host repair](hub-repair.md#cross-host-repair-result) linked an isolated investigation to a clean reproduction, one Task, independent QA and one shared fixed Preview. The pinned Kiro edit reached human review. Live model retry was exercised separately. |
| O02 | O01 | partial | [Merge build checks](hub-github.md#build-a-merged-revision) linked a local two-parent merge, authenticated registry, independent pull, regression, release approval, one Docker cutover and separate compensation. GitHub App and PR were simulated. External delivery remains unverified. |
| O03 | U09, U10 | local | [Order drill](hub-repair.md#joint-local-drill) with PostgreSQL, Redis and a simulated carrier. Changed scope blocked stale approval. Lost fourth reply reconciled before the remaining 12 of 16 requeues. Revoked queued approvals tested separately. |
| U11 | O02, O03 | local | Independent release and compensation decisions through the Hub API. Browser fixtures cover review navigation. Closure requires current incident checks, receipts and an empty verified result for automatic scopes. |
| Q01 | G05 | pending | The seven-day timestamps and immediate Task and Preview restoration were verified. The trial copies were then removed. The two retained incident Points cannot establish seven-day development recovery or expiry. |
| Q02 | L02, L03 | failed | [Protected source](hub-performance.md#protected-northwind-measurements) P99 rose from 25.535 to 853.989 ms. [Worker comparison](hub-performance.md#worker-timing-comparison) and [one- and two-vCPU trials](hub-performance.md#writer-vcpu-comparison) reproduced the regression with complete short-run slot coverage. [An eight-vCPU host](hub-performance.md#eight-vcpu-host-comparison) also missed the latency limit in all three runs. The hourly, alert, peak and fork trials remain open. |
| Q03 | U11 | pending | Local incident, linked Task, Git merge, Docker switch, order compensation and closure joined. Live identity, physical failover and investigation, GitHub delivery and real approvals remain unverified together. |
| Q04 | U11 | partial | [Local browser journey](hub-preview.md#local-verification) checked 29 states, 13 ordered actions and four decisions at 320, 390 and 1440 CSS pixels and at 200% Chrome page zoom. Production-connected and screen reader scenarios remain unverified. |
| Q05 | Q01, Q02, Q03, Q04 | partial | Per-project gate and stale-epoch tests passed. External release authorization remains closed. |

See [setup and operating boundaries](hub.md). Evidence remains in the local output directory.

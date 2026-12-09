# Cross-backend roadmap and test coverage evaluation

December 1, 2026 · Parent revision `5228a15`

The four pinned backends passed all **188 shared conformance cases** in CI. The audit verified 47 passes per backend, with zero failures, errors or skips in the downloaded report. Several roadmap items have backend implementations and direct tests outside that suite. Others have demonstrators or narrower implementations than the roadmap describes. The strongest gaps are advanced workflow persistence, live side effects, and checked-in API specifications. [Current parent conformance run](https://github.com/bjohnson1279/inventory/actions/runs/46785825071)

## Revisions and method

The backend columns follow the parent pins: GraphQL `4d8545b`, Express `3920779`, PHP `c0f0b5c`, and Python API `01a63d1`. Client evidence refers to `6666420`. The sidecar is a supporting service. Its local checkout `d4e6864` differs from pin `76bb8ac`. The audit reads the published roadmap, API registration, domain and infrastructure code, test assertions, and retained CI results. Absence of evidence is recorded as **Unverified**. [Roadmap](../roadmap.md)

### How to read the matrix

- **C** means a shared executable scenario exercises the stated behavior on all four targets. The evidence column states the tested slice.
- **A** means an API, resolver, worker or deployment entry point was found for the stated slice. **D** means domain or infrastructure implementation evidence. **S** means sample, formula-based, simulated, or process-local behavior where the roadmap describes a broader workflow.
- **—** means the item is scoped to another component or runtime. API and domain markers describe code evidence. A test named in the evidence column may only cover one layer or one implementation.

## All 50 roadmap items

| Roadmap item | GraphQL | Express | PHP | Python API | Test evidence and open scope |
| --- | --- | --- | --- | --- | --- |
| 1.1 Backup and restore | A | A | A | A | Shell helpers in all four. Python has helper tests. A common restore drill and recovered-data assertions are unverified. |
| 1.2 Kafka and outbox | C | C | C | C | Shared stock receipt increases persisted outbox counters. Worker tests exist in all four, including Python Kafka integration. Shared execution leaves live event delivery out of scope. |
| 1.3 PostgreSQL RLS | D | D | D | D | Tenant context and policies exist. Python has restricted-role PostgreSQL tests. A shared restricted-role test for every backend is unverified. |
| 2.1 Concrete PHP domain events | — | — | A | — | PHP concrete event classes and PSR-14 dispatcher. Domain/listener/outbox tests cover pieces of dispatch, including notification listeners. |
| 2.2 PHP UUID library | — | — | D | — | Composer requires Ramsey UUID and application/test code uses it. Existing entity and integration fixtures exercise UUID handling. |
| 2.3 Performance porting | D | D | D | Unverified | Batch-save code and tests/benchmarks in TypeScript, bulk-save benchmarks in PHP. No common query-count or latency baseline. |
| 3.1 Frontend consolidation | — | — | — | — | Unified React client selects all four. Legacy Express/PHP frontend paths named in the roadmap are absent. PHP retains its separate admin UI. Client tests cover selection, with limited real-backend browser evidence. |
| 4.1 Distributed tracing | D | D | D | A | TypeScript and PHP trace-context/middleware tests and Python OpenTelemetry instrumentation/tests. End-to-end exported traces through HTTP, workers and Kafka are unverified. |
| 4.2 Costing strategies | C | C | C | C | Shared FIFO, LIFO and WAC valuation after mixed-cost receipts and dispatch. FEFO selection has a separate scenario. Backend costing tests add edge cases. |
| 4.3 Multi-location order routing | A | A | A | A | Route-order implementations in all four. The related shared pick-path scenario tests ordered warehouse stops. Splits, carrier costs and competing locations lack a common scenario. |
| 4.4 Dynamic reorder point | D | A | A | A | Express reorder-policy E2E, PHP policy/forecaster tests, GraphQL replenishment-forecaster tests and Python predictive ROP API. Identical lead-time and velocity fixtures across four backends are unverified. |
| 4.5 Optimistic concurrency retry | D | D | D | D | Decorator unit tests in TypeScript/PHP. Python has workflow concurrency tests. Shared conflict case verifies one winner and one conflict. Backoff, exhaustion and idempotent side effects require separate assertions. |
| 4.6 Outbound webhooks | C | C | C | C | Shared subscription CRUD and delivery history. Backend worker/signing tests cover pieces. Live receiver delivery, signature verification and retries are outside the shared cases. |
| 5.1 Collaborative WebSocket sync | Unverified | A | Unverified | A | Express WebSocket manager, Python WebSocket router, client subscriptions and related tests. No live browser exercise across all four for stock, discrepancy and webhook events. |
| 5.2 Warehouse map and heat visualizer | C, related | C, related | C, related | C, related | Warehouse location, putaway and ordered pick routes are exercised. Capacity heat visualization and live client rendering need their own browser contract. |
| 5.3 Demand forecasting and draft POs | C | C | C | C | Shared forecast report and independent PO lifecycle pass. Backend forecasting tests cover calculations. Forecast-triggered draft PO creation and deduplication are unverified across four. |
| 5.4 Signed compliance ledger | C | C | C | C | Shared tests assert stock-movement evidence and valid hash chains, alter one owned record, detect the tamper and verify the restored chain. Production key lifecycle and immutable retention are outside the suite. |
| 5.5 Offline barcode PWA | Unverified | Unverified | Unverified | A | React offline queue tests and Python offline-sync API tests. Browser reconnect, replay deduplication and inventory effects on all four are unverified. |
| 6.1 Tenant database provisioning | D | A | D | Unverified | TenantProvisioner tests in GraphQL, Express and PHP. Live provision, migration, request routing and isolation across distinct tenant databases are unverified. |
| 6.2 Federated GraphQL gateway | A | — | — | — | Apollo gateway and Inventory, Catalog and Accounting subgraphs. Gateway tests exercise composition. Independent deploy/recovery and cross-subgraph authorization are unverified. |
| 6.3 Slotting optimization | C | C | C | C | Shared deterministic slotting suggestion, optimizer tests in backend/sidecar. Seasonal data ingestion and relocation execution are outside the scenario. |
| 6.4 RFID bulk scans and IoT | C | C | C | C | Shared tag assignment and readback. Bulk-ingestion unit tests in both TypeScript backends and PHP, plus client tests. Broker ingestion, duplicate scans, backpressure and throughput at thousands of scans lack shared coverage. |
| 6.5 Active-active replication | D | D | D | D | CRDT stock resolvers in all four. Named tests in both TypeScript backends and Python. No multi-region deployment or partition/rejoin convergence test found. |
| 6.6 Autonomous inventory | D | D | D | D | Autonomous engine/agent unit tests across four and a React dashboard test. No shared scenario proves guarded purchasing, approval, duplicate prevention and supplier execution. |
| 7.1 Lot expiration, FEFO and recall | C | C | C | C | Shared ordered FEFO picks, quarantine state transitions, recall traceability and quarantine listing. Automated expiry quarantine and notification delivery remain outside the shared suite. |
| 7.2 Cross-docking and drop ship | C | C | C | C | Shared priority and quantity assertions plus persisted drop-ship PO. Physical dock transfer, put-away bypass and supplier confirmation are unverified. |
| 8.1 Polyglot conformance suite | C | C | C | C | 47 executable scenarios per backend. The roadmap's 100% functional scope exceeds the manifest, including the untested workflows in this table. |
| 8.2 OpenAPI and GraphQL synchronization | D | D | D | D | CI lints the checked-in Express and PHP specs directly and passes (updated 2026-12-09). The specs are compared with each other, not with the routes each backend registers. GraphQL and Python checks validate selected contracts. See schema findings below. |
| 9.1 Anomaly and shrinkage | C | C | C | C | Shared response/schema and empty-tenant checks, plus sidecar unit tests. Positive-anomaly quality against known labels and backend-to-sidecar fidelity are unverified. |
| 9.2 Warehouse rebalancing | C | C | C | C | Shared response/schema and empty-tenant checks, plus backend/sidecar algorithm tests. No shared execution contract for a known transfer followed by source and destination balance checks. |
| 10.1 Historical reconstruction and replay | C | C | C | C | Shared stock before/after reconstruction and ordered replay. Historical bin configuration and accounting balances need their own scenarios. |
| 10.2 Redis cache invalidation | C | C | C | C | Shared test observes repeat-read hits, correct post-dispatch quantity and a higher invalidation counter. Cross-instance outbox delivery, Redis restart and stale-read windows are unverified. |
| 11.1 Carrier logistics and ERP | A | A | A / S | D | Carrier/ERP use-case and adapter tests. PHP exposes both use-case routes and a label/BOL sample path. Python ERP adapter tests exist. Live provider round trips and two-way reconciliation are unverified. |
| 11.2 Reverse logistics and supplier scorecards | C / A | C / A | C / D | C / A | Shared RMA workflow. Supplier resolver/API/OTIF tests extend coverage locally. Grade-to-disposition effects and supplier identity/scorecards need shared coverage. |
| 11.3 Thermal printing and AR | Unverified | Unverified | S | Unverified | React panel tests and PHP ZPL response. PHP returns a generated job identifier without sending to a printer. Real ZPL/TSPL spooling and WebXR device behavior are unverified. |
| 11.4 Digital twin and copilot | Unverified | Unverified | S | S | PHP returns formula/sample data. Python exposes simulation/copilot routes. Sidecar formula/intent tests and React panel tests exist. Discrete-event fidelity and LLM answers grounded in live tenant data are unverified. |
| 11.5 ESG emissions | Unverified | Unverified | S | A | PHP returns fixed sample totals. Python endpoint calculates transport Scope 3. Sidecar calculator and React panel tests exist. Scope 1–3 evidence and source-data reconciliation are incomplete. |
| 12.1 Granular RBAC | C / A | C / A | C / A | C / A | Shared user-role changes and smoke denial. Backend permission tests and React role-management tests. Non-admin action/scope matrices, stale claims and cross-tenant denial need a shared contract. |
| 12.2 Configurable approvals | A | A | A | S | GraphQL/Express/PHP workflow and decision tests. Python route uses a process-local tenant engine. Restart durability, escalation, dual authorization and execution/outbox coupling need shared assertions. |
| 13.1 Reports, saved views and exports | A | A | A | A | Resolver/controller/export worker tests and Python reporting/concurrency tests. No shared export-content, schedule, expiring share-link or dashboard persistence scenario. |
| 14.1 Omnichannel | D | A | D | A | Shopify, Amazon and WooCommerce code/tests vary by runtime. Shared ingress, allocation pools, CSV/EDI workflows, oversell races and outbound fulfillment callbacks remain unverified. |
| 15.1 Advanced cycle counts | C / A | C / A | C / S | C / A | Basic count workflow passes. GraphQL resolver, Express E2E and Python API tests add depth. PHP's public start route uses a temporary JSON file and accepts a request-supplied tenant field. Durable blind counts, tenant isolation, recount dispatch and offline entry need shared checks. |
| 15.2 Supplier portal and ASN/OTIF | A | D | D | A | GraphQL resolver, Express supplier E2E, PHP domain and Python portal API tests. Confirm Express route registration and PHP front-controller wiring, then test durable PO/ASN matching and isolated supplier identities. |
| 15.3 Notification center | A | A | A | A | Resolver, Express E2E, PHP listener/service and Python API tests. Shared coverage for alert-source fan-in, preferences, retries, history and snooze/escalation is absent. |
| 15.4 Aging and dead stock | A | D | D | A | GraphQL resolver, Express aging workflow, PHP domain and Python API tests. Same bucket cutoffs, demand inputs and Scope 3 waste linkage remain unverified across four. |
| 16.1 Intercompany accounting | A | D | D | A | Services and calculation endpoints generate prices/journals. Shared ledger tests exercise ordinary journals. Persisted intercompany eliminations, tariff recording and consolidated totals need dedicated coverage. |
| 16.2 Rate limits, usage and billing | A | D | D | A | Billing service/resolver tests and Python overage calculation. Verify tenant-tier enforcement across instances, durable counters and billing outbox events under retries. |
| 17.1 Computer vision QA | A | D | D | A | Vision service/resolver/API tests. Sidecar `cv_gateway.py` explicitly mocks dimensioning, OCR and damage. Image-fixture accuracy and persisted QA decisions before stock entry remain unverified. |
| 18.1 Dynamic pricing and liquidation | A | D | D | A | Yield calculations and domain transitions are tested, including Python recommendation API. Expiration-derived price changes and delivered Shopify/Amazon markdowns lack a shared scenario. |
| 19.1 Labor management and predictive scheduling | D | D | D | A | Backend labor services, Python workforce API/concurrency tests, sidecar scheduler and React panels. Forecast-to-shift planning and operator KPI accuracy with live data are unverified across four. |

Implementation entry points and representative test sources are available in the [GraphQL schema composition](../gql-ddd-inventory/src/infrastructure/graphql), [Express registration](../js-ddd-inventory/src/index.ts), [PHP front controller](../php-ddd-inventory/public/index.php), [Python router registration](../python-ddd-inventory/src/presentation/main.py), [Python advanced routes](../python-ddd-inventory/src/presentation/advanced_capabilities_router.py), [sidecar vision implementation](../inventory-python-sidecar/app/cv_gateway.py), and [shared scenarios](../tests/conformance).

## Executed test and code coverage evidence

- Parent CI passed all 12 jobs. Its backend unit jobs reported 1,598 GraphQL, 1,232 Express, 813 PHP and 1,188 Python passes, with 13 Python skips. It also passed 107 harness checks and 65 PostgreSQL database contracts for canonical schema, import and shared-ledger compatibility. A local rerun passed all 107 hermetic harness checks. [Parent CI](https://github.com/bjohnson1279/inventory/actions/runs/46785825071)
- The shared suite runs each backend against its own disposable PostgreSQL database. It contains three smoke scenarios and 44 inventory, administration and other business/AI scenarios. Its report covers stock versions and valuation, accounting, RFID tag persistence, FEFO/recall, compliance replay, cross-dock/drop-ship, outbox, webhooks, cache and warehouse routing. [Harness methodology](../tests/conformance/README.md) · [CI report artifact](https://github.com/bjohnson1279/inventory/actions/runs/46785825071/artifacts/15559896321)

| Application | Lines | Branches | Measurement scope |
| --- | ---: | ---: | --- |
| GraphQL `4d8545b` | 78.88% | 61.20% | 7,527/9,542 lines and 2,794/4,565 branches. [CI artifact](https://github.com/bjohnson1279/gql-ddd-inventory/actions/runs/45680209994) |
| Express `3920779` | 81.05% | 63.14% | 7,382/9,107 lines and 2,325/3,682 branches. [CI artifact](https://github.com/bjohnson1279/js-ddd-inventory/actions/runs/45686455150) |
| PHP `c0f0b5c` | 45.17% | 60.01% | Xdebug pilot, 813 unit tests. 5,311/11,759 lines across 394 files. 3,019/5,031 branches reported across 281 files with branch data. The branch figure uses the set reported by the exporter. [Pilot CI artifact](https://github.com/bjohnson1279/inventory/actions/runs/46784708649) |
| Python API `01a63d1` | 78.22% | 51.06% | 7,767/9,930 lines and 1,306/2,558 branches. [CI artifact](https://github.com/bjohnson1279/python-ddd-inventory/actions/runs/45293706932) |
| React client `6666420` | 83.15% | 72.73% | 3,451/4,150 lines and 2,278/3,132 branches from Vitest. CI also passed 14 Playwright tests, with backend responses intercepted in several suites. [Client CI](https://github.com/bjohnson1279/react-ddd-inventory-client/actions/runs/46777628459) |
| Python sidecar `76bb8ac` | 96.52% | 88.31% | 805/834 lines and 219/248 branches, with 74 tests passed. These measurements come from the parent-pinned revision. [Sidecar CI](https://github.com/bjohnson1279/inventory-python-sidecar/actions/runs/46723247910) |

Coverage is scoped to each report's instrumentation and source filter. Selected file-level evidence exposes gaps hidden by repo-wide totals. GraphQL report resolvers cover 36.17% of branches. Express `ReportController.ts` covers 5.40% of lines and 0/17 branches. Python's report router covers 8.33% of branches and its workforce router covers 14.29%. Python's advanced-capabilities router reports 95% branch coverage, including routes that return calculated responses without demonstrating durable workflow effects.

## Schema findings

Running `python scripts/lint_schema_drift.py` directly on the checked-out pins produced five errors. Express documents 22 routes absent from the committed PHP spec. PHP documents six absent from the committed Express spec. The two documents also disagree on methods for purchase orders, reorder policies and webhook subscriptions. Some missing spec entries have actual PHP routes, including approval endpoints. The checker also found all 28 required Python routes and all five required GraphQL types. Across the broader SDL, 22 of 83 types map to OpenAPI schemas.

At the time of this audit, the CI job generated the same OpenAPI contract for Express and PHP before linting, so it checked generated consistency rather than the committed documents.

**Update 2026-12-09.** PR #11 removed the generation step. The `lint-schemas` job now lints the committed `docs/openapi.yaml` files in both submodules, and `tests/harness/test_ci_contracts.py` fails if the generator returns to that job. The unused `scripts/generate_openapi.py` has been deleted. At the current pins the lint passes with 91 Express and 84 PHP operations, and every difference is on the script's explicit Express-only or PHP-only allowlist. The remaining gap: Express and PHP specs are not checked against the routes each backend actually registers, as the Python routes are. [Lint implementation](../scripts/lint_schema_drift.py) · [CI workflow](../.github/workflows/conformance.yml) · [CI contract test](../tests/harness/test_ci_contracts.py)

## Priorities for closing the gaps

1. **Inventory and tenant correctness.** Exercise rollback after a later cost-layer, ledger or dispatch write fails. Add a two-tenant actor/permission matrix, run each backend as a restricted PostgreSQL role, and verify durable tenant-scoped cycle counts and approvals across process restart.
2. **API contracts and live workflows.** Check spec changes inside each owning submodule against the mounted runtime API. Add shared tests for approval transitions, supplier ASN/OTIF, reports and exports, intercompany journals, and channel allocation/oversell. Add a browser case that authenticates, switches backends, receives and dispatches stock, and verifies persisted balances.
3. **Asynchronous and external effects.** Verify broker delivery, signed webhook retries, cross-instance invalidation, offline deduplication and forecast-triggered draft POs. Require provider sandbox, device or fixture evidence for thermal printing, vision, carrier/ERP, channel markdowns and load-sensitive RFID. Use measured model and data quality criteria for digital twin, copilot, anomaly and ESG workflows.

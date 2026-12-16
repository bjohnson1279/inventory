# Cross-backend roadmap and test coverage evaluation

December 15, 2026 · Parent revision `588eb2a`

All four pinned backends pass **216 shared conformance cases** (54 executable scenarios × 4 backends, zero failures, zero skips, zero coverage gaps) in CI, plus the **Canonical PostgreSQL 16** shared-storage & `NOBYPASSRLS` isolation suite (migrations `0001`–`0007`, covering identity/catalog/stock, journals/outbox, extended features, cycle counts, durable approvals, and idempotent stock mutations/barcode scans) and live PG16 Playwright E2E tests. Compared to the [December 1 baseline](cross-backend-roadmap-audit-2026-12-01.md), items **5.5**, **6.1**, **6.5**, **6.6**, **8.2**, **12.2**, **13.1**, and **15.1** all advanced substantially.

## Pinned revisions

- **Parent (`inventory`)**: `588eb2a`
- **GraphQL (`gql-ddd-inventory`)**: `1d003ad` (mounts CRDT 6.5, Autonomous 6.6, Reporting 13.1, canonical 0005–0007, tenantless-token hardening)
- **Express (`js-ddd-inventory`)**: `32bb0e7` (CRDT 6.5, Autonomous 6.6, canonical 0005–0007, backup/restore tests, tenantless-token hardening)
- **PHP (`php-ddd-inventory`)**: `f090371a` (CRDT 6.5, Autonomous 6.6, canonical 0005–0007, approval DDL `VARCHAR(255)` fix, +13 unit test suites / 940 unit tests, `64%` PCOV gate)
- **Python API (`python-ddd-inventory`)**: `9ea4851` (Multi-DB tenant provisioning 6.1, CRDT 6.5, Autonomous 6.6, offline-sync outbox durability 5.5, canonical 0005–0007, explicit `--cov-fail-under=90` gate)
- **React Client (`react-ddd-inventory-client`)**: `1ce2d7b` (default `canonical` mode, live PG16 Playwright E2E, ordered offline scan replay under stable idempotency keys)
- **Python Sidecar (`inventory-python-sidecar`)**: `8f5a18d` (`99.2%` line / `96.8%` branch coverage)

## Key changes since December 1, 2026

| Roadmap item | Dec 1 status | Dec 15 status | Evidence added since Dec 1 |
| --- | --- | --- | --- |
| 5.5 Offline barcode PWA | Partial (Python only) | **Partial** (4-backend idempotency verified; browser reconnect E2E open) | Migration `0007` + `test_canonical_stock_idempotency.py` verifies idempotent `/stock/receive`, `/stock/dispatch`, and `/barcodes/scan` (`scanBarcode`) across all 4 backends under `NOBYPASSRLS` + process restart + parallel race; React client buffers/replays under stable idempotency keys (`7abd088`, `1ce2d7b`). |
| 6.1 Tenant DB provisioning | Partial (Python unverified) | **Partial** (all 4 implemented; live cross-DB drill open) | Python PR #276 (`29bd885`) added Multi-DB tenant provisioning, LRU connection pool, and `/admin/tenants` API. |
| 6.5 Active-active CRDTs | Implemented | **Verified** | Persistent CRDT sync routes/resolvers wired across all 4 backends + 2 shared black-box conformance scenarios (`test_crdt_and_autonomous.py`). |
| 6.6 Autonomous inventory | Implemented | **Verified** | Scheduled worker, execution logs, and APIs wired across all 4 backends + 2 shared black-box conformance scenarios (`test_crdt_and_autonomous.py`). |
| 8.1 Polyglot conformance suite | Verified (47 / 188) | **Verified (54 / 216)** | Added 7 scenarios (CRDT ×2, Autonomous ×2, Reporting ×2, Approval Workflows ×1) + canonical PG16 shared-storage harness (`0001`–`0007`). |
| 8.2 OpenAPI & GraphQL sync | Partial | **Verified** | Removed fake OpenAPI regeneration (Dec 9); `scripts/lint_schema_drift.py` now statically verifies mounted runtime routes on **Express (212)**, **PHP (184)**, and **Python (268)** against all 28 canonical REST routes, alongside committed OpenAPI parity and GraphQL/client checks. |
| 12.2 Configurable approvals | Partial (Python process-local) | **Verified** | Migration `0006` + `test_canonical_approvals.py` verifies durable two-tenant approvals, restart survival, and approver-role enforcement across all 4 backends under `NOBYPASSRLS`; shared conformance scenario `test_approval_workflow_definition_and_registration` passes across all 4. |
| 13.1 Reports, views & exports | Implemented | **Verified** | Mounted `reportTypeDefs`/`reportResolvers` on GraphQL (#888); 2 shared conformance scenarios (`test_report_definition_crud_and_persistence`, `test_report_schedule_and_async_execution`) pass across all 4 backends. |
| 15.1 Advanced cycle counts | Partial (PHP temp JSON) | **Verified** | Migration `0005` + `test_canonical_cycle_counts.py` verifies durable two-tenant cycle counts under `NOBYPASSRLS` across all 4 backends, replacing PHP's temp JSON path. |

## Test coverage & CI gates

| Application | CI Gate / Current Coverage | Notes |
| --- | --- | --- |
| GraphQL (`1d003ad`) | Jest gate: `85%` stmts/lines, `70%` branches, `85%` funcs | Per-file `100%` gate on `ManageJournals.ts`. |
| Express (`32bb0e7`) | Jest gate: `79%` stmts, `80%` lines, `62%` branches | Per-file `100%` gates on `ReceiveStock.ts` and `DispatchStock.ts`. |
| PHP (`f090371a`) | PCOV gate: `64%` statements (`phpunit.yml`); Parent Xdebug pilot gate: `>=50%` lines, `>=60%` branches (`coverage-baseline.yml`) | 940 unit tests (+13 new test suites added Dec 15), plus Postgres integration suite. |
| Python API (`9ea4851`) | Pytest gate: `--cov-fail-under=90` (`test.yml` & `.coveragerc`, `branch = True`, greenlet tracing) | Plus dedicated Postgres costing/security/concurrency and live Kafka delivery jobs. |
| React Client (`1ce2d7b`) | Vitest gate: `85%` stmts/lines, `74%` branches, `84%` funcs | Plus Playwright E2E (including live PG16 canonical E2E). |
| Python Sidecar (`8f5a18d`) | `99.2%` lines, `96.8%` branches | Supporting intelligence/forecasting/slotting service. |

## Remaining open scope

1. **Shared conformance breadth**: Add shared 4-backend scenarios for Notification Center (`15.3`), Inventory Aging & Dead Stock (`15.4`), Supplier Portal & ASN/OTIF (`15.2`), Intercompany Accounting (`16.1`), Rate Limiting / Billing (`16.2`), and a two-tenant non-admin RBAC denial matrix (`12.1`).
2. **Browser & real-time E2E (`5.1`, `5.2`, `5.5`)**: Extend `scripts/run_canonical_browser_e2e.py` beyond Python to test backend switching across all 4 backends, offline PWA reconnect replay, WebSocket live updates, and the 2D warehouse heat visualizer.
3. **Sample / mock paths (`11.1`, `11.3`, `11.4`, `11.5`, `17.1`, `2.3`)**: Replace PHP sample label/BOL, ZPL job stub, formula/sample digital twin & copilot, and fixed ESG totals; wire real vision models in `inventory-python-sidecar/app/cv_gateway.py`; establish a shared query-count/latency baseline including Python (`2.3`).

# Inventory test coverage implementation plan

The target is **100% of instrumented executable lines and branches in each of the six submodules**, with 100% statements and functions where the runner reports them. Maintain a separate, passing four-backend conformance run and a small live browser suite for user workflows. Treat these behavior checks as part of the exit criteria because executing a branch alone does not verify its outcome.

## 1. Establish a reproducible baseline

Start from the exact submodule commits pinned by the parent repository. Record each SHA and run the suites in CI against disposable services. Collect the default-branch reports already available for GraphQL, Express, and Python. Bring equivalent reporting to the PHP, React, and sidecar default-branch workflows using the existing coverage PRs as starting points. Keep all current required checks and coverage floors in place.

- Inventory the owned runtime source for each package. Include uncovered files in the denominator. Bring the GraphQL and Express server entrypoints into scope and cover startup and graceful shutdown through a supervised process or small boot module. Review generated code, type declarations, and non-runtime fixtures separately. Record any exclusion with its exact path and reason. A difficult failure branch belongs in scope until the code is removed or its unreachability is demonstrated and reviewed.
- Use Jest and Vitest reports for TypeScript and coverage.py JSON for Python. Validate separate line and branch counts in both Python packages because the current threshold combines them. For PHP, run a pilot with PHPUnit and Xdebug path coverage enabled. Check that the selected machine-readable report exposes actual branch counts on a small fixture. Clover currently establishes statement coverage. Retain it for the fast job if useful and publish branch-capable output from the instrumented job.
- Combine coverage from unit and in-process integration suites by merging raw execution data under the same revision and source layout. Where a test exercises a separate process, collect that process’s coverage explicitly before crediting those executions. Report live browser and conformance results independently when there is no compatible coverage artifact.
- Publish the source manifest, covered and total counts, and test results for each submodule. Fail on missing or empty artifacts, unexpected skips in required service jobs, and reports for a mismatched revision. Keep conformance independent of percentage targets. Run all 188 existing scenarios against the pinned commits in GitHub Actions and record the result. The last local run passed all 188 and published parent CI still needs to verify the newer revisions.

**Exit:** Six reports are reproducible on the pinned revision. PHP has an initial branch measurement and the team has a file-level list of uncovered branches with usable source locations.

### First implementation slice

Run `python scripts/coverage_source_manifest.py --output coverage-baseline/source-manifest.json` from the parent checkout after initializing the six submodules. The manifest reads each pinned Git tree, records the parent and submodule revisions, and lists runtime paths, exclusions, and the expected file-level report format. The parent deploys `react-ddd-inventory-client` as its React app. The manifest records the standalone PHP frontend's source as outside that deployment.

The **Coverage Baseline Pilot** workflow publishes the manifest, PHPUnit JUnit results, and PHP branch JSON in the `coverage-baseline-pilot` artifact. It runs for pull requests affecting the pilot or submodule pins and supports manual runs. The branch report counts the raw Xdebug branch blocks and records missing blocks by file, function, and line range. A file with `branches: null` has no measured branch denominator. The workflow verifies that the PHP unit report covers the manifest's `src/` file set and lists the entrypoints outside the unit filter.

In the local pinned run at PHP revision `b49ff6446ed04a95b4622bbe8b99bc7559f3aceb`, all **813** unit tests passed. The suite hit **5,311 of 11,759 executable lines** and **3,019 of 5,031 observed Xdebug branch blocks**. Branch counts were available for **281 of 400 runtime PHP files**. Another 113 files had line data only, and six runtime entrypoints were outside the unit filter. The fixture hit its executable line in both runs, while branch coverage increased from **3/4** to **4/4** after exercising its second outcome.

## 2. Cover high-impact behavior

The figures below come from the November 27 audit, which used default-branch CI for three backends and local runs for PHP, React and the sidecar. Use the Phase 1 baseline to set the first enforceable floors. The numbers below are planning targets, expressed as line / branch percentages unless otherwise noted.

| Submodule | Audit starting point | First target | First test batches |
|---|---:|---:|---|
| PHP | 45.16% statements, branches unmeasured | 60% statements, with a branch target set after the first measurement | Serialized item and warehouse controllers, Eloquent ledger persistence, audit processing and approval transitions. Exercise PostgreSQL commit, rollback, idempotency, and repository error mapping. |
| Python REST | 78.22% / 51.06% | 85% / 65% | Finance, returns, procurement and workforce. Verify balance and costing invariants, partial settlement and replay, transaction rollback, rejected state transitions, and outbox publication after commit. Retain the dedicated PostgreSQL and Kafka jobs. |
| GraphQL | 78.88% / 61.20% | 85% / 70% | Main resolvers and inventory subgraph. Pair focused resolver tests with GraphQL operation tests for validation, empty and paginated results, permission and tenant decisions, and error translation. Exercise provider initialization and shutdown. |
| Express | 81.05% / 63.14% | 87% / 72% | Accounting, inventory and shipping controllers, followed by event delivery. Cover every material status and error mapping. Verify lot shortages, duplicate requests, and that writes roll back when a later costing or persistence operation fails. |
| React | 78.85% / 68.02% | 85% / 75% | App state transitions, the PHP and Python API adapters, and shared error/retry behavior. Cover stale responses, rejected operations, permission-dependent views, session changes and offline recovery. Add one live browser flow for login, product creation, receipt, allocation/dispatch and persisted readback. |
| Python sidecar | 96.52% / 88.31% | 98% / 95% | Start in `app/main.py` and the remaining anomaly and rebalance paths. Test lifecycle, request validation, empty or invalid input, deterministic fallback, and service failures. |

Open small PRs by behavior group. Start the PHP, Python finance and React workflow batches after the measurement changes land. The GraphQL and Express accounting suites can reuse shared business fixtures for amounts, dates and tenant identities while asserting their own HTTP or GraphQL contracts. Add a failing test before correcting a defect exposed by coverage work. Use test doubles for controlled failures and real services for behavior that depends on database transactions, message delivery or browser storage.

**Exit:** Every first target is met on the same measurement basis as the baseline. Coverage reports show gains in the named files, and tests assert the observable result of each high-impact failure.

## 3. Ratchet to 90%, 95%, then 100%

1. Reach **90% lines and branches per submodule**, then **95%**. Raise each floor as soon as a stable CI run supports it. Compare exact counts and inspect changed files for regressions. Add a changed-code gate that requires coverage for new executable lines and branches once the report can map them to the PR diff reliably. Keep per-file floors for critical code so a high aggregate cannot hide gaps there.
2. Work the remaining uncovered locations by module. Group them by input validation, failure handling, concurrency, boundary values, and startup or shutdown. Use parameterized cases for repeated contracts and deterministic clocks or fault injection for retry and expiry behavior. Delete dead code where safe. For genuine unreachable branches, require a narrow, reviewed exclusion with a reason that can be checked again.
3. Enforce **100% using raw covered and total counts** to avoid rounding. Every in-scope file must appear in the report. Track legitimately empty branch sets separately from instrumentation that failed to collect branch data. Verify the gate fails when a branch loses its only test or a required report is absent. Run the complete workflow from a fresh checkout, then verify it on the default branches and on the parent’s pinned submodule set.

**Done when** all six repositories enforce the target in their required CI checks, the combined reports account for every in-scope source file, every required suite passes without unexpected skips, and the parent’s 188 conformance scenarios plus the live browser workflow pass on the pinned revisions. The first implementation PR should establish the source manifests and report formats, with the PHP branch-instrumentation pilot supplying the first new measurement.

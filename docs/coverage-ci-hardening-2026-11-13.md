# Coverage and CI hardening — November 13, 2026

## Delivery and scope

The first implementation batch adds 47 regression cases across stock costing, journal tenant boundaries/publication, client authentication/navigation/catalog retries/bootstrap/offline recovery, resolver process lifecycle, and CI policy consistency.

The application and workflow changes are in seven draft pull requests. They are not merged into the default branches. Branch-protection settings are already active and were verified through GitHub's effective branch-rules API. Unrelated local edits and the original branch checkouts were preserved; review commits were prepared in isolated worktrees from the latest remote defaults.

| Repository | Draft PR | Approval count retained | New required checks |
| --- | --- | ---: | ---: |
| Parent | [inventory #4](https://github.com/bjohnson1279/inventory/pull/4) | 0 | 13 |
| GraphQL | [gql-ddd-inventory #862](https://github.com/bjohnson1279/gql-ddd-inventory/pull/862) | 0 | 2 |
| Express | [js-ddd-inventory #961](https://github.com/bjohnson1279/js-ddd-inventory/pull/961) | 0 | 2 |
| PHP | [php-ddd-inventory #701](https://github.com/bjohnson1279/php-ddd-inventory/pull/701) | 1 | 3 |
| Python | [python-ddd-inventory #259](https://github.com/bjohnson1279/python-ddd-inventory/pull/259) | 0 | 4 |
| Client | [react-ddd-inventory-client #494](https://github.com/bjohnson1279/react-ddd-inventory-client/pull/494) | 1 | 2 |
| Sidecar | [inventory-python-sidecar #112](https://github.com/bjohnson1279/inventory-python-sidecar/pull/112) | 0 | 2 |

## Bugs fixed and targeted verification

- Receipt catalog validation now happens before inventory mutation/persistence. Missing products or variants no longer leave received stock behind a rejected request.
- Dispatch reads and validates the selected lot before mutating stock, cost layers, or dispatch records. Insufficient selected lots and failed cost-layer reads no longer reduce inventory.
- Successful dashboard refresh clears a stale error while preserving successful operation notifications.
- The GraphQL login-attempt cleanup interval is unreferenced. Previously all 1,583 tests passed in roughly a minute, but the serial runner stayed alive until CI's 15-minute timeout. The fixed full CI test step exited naturally in 69 seconds; a lifecycle regression checks the timer's reference state. CI also bounds the test command and retains open-handle diagnostics.
- Local and session storage mocks use separate stores and reset between tests.

Targeted tests reached 100% line coverage in both Express stock use cases, with 100% receipt and 96.55% dispatch branch coverage. Journal use cases reached 100% line/branch coverage, including missing/foreign-tenant lookup and persistence failure before event publication. The client workflow/bootstrap run passed 22 cases, and the resolver/journal lifecycle run passed seven cases without forcing the process to exit.

## Measured full-suite baselines and gates

These values come from successful CI against the latest remote bases. They are not directly comparable to the earlier local domain/application subsets or imported-file-only reports. Recent upstream changes also contribute to differences from the November 12 audit.

| Application | Measured lines | Measured branches | Enforced floors |
| --- | ---: | ---: | --- |
| GraphQL | 79.75% | 62.92% | Statements 77%, branches 61%, functions 73%, lines 78%; journals 100% in all four metrics |
| Express | 80.74% | 63.43% | Global statements 79%, branches 62%, functions 81%, lines 80%; receipt 100%; dispatch 100% lines/statements/functions and 95% branches |
| Client | 73.10% | 62.29% | Statements/lines 73%, branches 62%, functions 69%; separate App floors: statements 31%, lines 32%, branches 26%, functions 17% |
| Python | 77.00% | 50.16% | Combined line/branch coverage 71%; measured combined 71.35% |
| Sidecar | 96.04% | 85.89% | Combined line/branch coverage 93%; measured combined 93.72%; test files excluded |
| PHP | 44.12% statements | Not collected by PCOV | Statement coverage 44%; missing/empty Clover reports fail |

Jest's global threshold calculation excludes files with separate file-specific thresholds. Express's global floors were calculated accordingly. Python's combined percentage is coverage.py's combined statement/branch result, not the arithmetic average of the line and branch percentages.

The first PHP coverage gate was calibrated after instrumentation established the baseline. Its checker was verified to pass at 44%, fail at 45%, and fail for a missing report. The client gate also exposed a scoped function-coverage shortfall on the newer remote base; catalog retry coverage was added instead of lowering that scoped gate.

## CI changes

- All six application workflows collect coverage and retain machine-readable reports; test failures and coverage failures remain job failures.
- Node/client source includes are explicit. GraphQL and Express omit the server entrypoint and declaration files; the client now measures its actual bootstrap.
- Python test requirements pin pytest-cov and coverage.py. Sidecar source coverage excludes its tests.
- PHP enables PCOV, SQLite and cURL support, retains unit/integration output, and validates the report before allowing the coverage gate to pass.
- The parent always runs PostgreSQL canonical-schema, import and shared-ledger compatibility contracts. All 65 passed locally; the new CI database job also passed. Service-dependent tests are no longer represented by skips in the hermetic harness job: they run in their dedicated database job.
- The hermetic harness passed all 102 tests, including five new workflow/policy consistency checks. Actionlint validated the prepared workflows.
- Bot security-audit command failures are no longer discarded. Bot auto-merge queues behind required checks and only runs when repository auto-merge is enabled.
- Scheduled submodule synchronization proposes a PR instead of pushing directly to the protected default branch. It explicitly dispatches the required parent workflow because PRs created with GITHUB_TOKEN do not automatically trigger pull-request workflows.
- The parent repository's combined Actions PR creation/approval setting was enabled so that PR creation is permitted, with default token permissions retained as read-only. The workflows do not submit approving reviews. GitHub combines these capabilities in [one repository setting](https://docs.github.com/en/repositories/managing-your-repositorys-settings-and-features/enabling-features-for-your-repository/managing-github-actions-settings-for-a-repository#preventing-github-actions-from-creating-or-approving-pull-requests).

## Active protection policy

The additive `Inventory CI enforcement` ruleset applies to each repository's actual default branch, including `master` for PHP and Python. It preserves existing approval counts and leaves all existing rulesets in place.

It requires PRs, resolved review discussions, up-to-date branches and the named checks from the GitHub Actions integration. It blocks branch deletion and force pushes. It has no bypass actors; readback reported the authenticated administrator's bypass ability as `never` on all seven rulesets. Each default branch reported `protected: true`, and every intended required check was present in its effective rules.

`scripts/manage_ci_protection.py` audits by default and requires `--apply` to mutate settings. It saves rollback evidence before changes and verifies the saved policy after each write. Live readback and effective-rule snapshots are under `.pytest_cache/ci-protection-applied.json` and `.pytest_cache/ci-protection-effective.json`.

## Remaining work and limits

All six application PRs have green CI, including the new coverage gates and the applicable PostgreSQL/Kafka/browser checks. All eleven parent prerequisite jobs passed: four syntax jobs, four unit-test jobs, schema lint, hermetic harness tests and database contracts.

The [final pinned parent run](https://github.com/bjohnson1279/inventory/actions/runs/43439702269) completed full conformance with **35 passed, 101 failed and 52 setup errors across all 188 attributed results**—the same totals as the retained pre-change default-branch run. GraphQL had 2 passes/45 failures; Express 2 passes/4 failures/41 setup errors; PHP 11 passes/36 failures; Python 20 passes/16 failures/11 setup errors. Failures include permission/API contract mismatches, missing capabilities and fixture authentication rate limits. This batch does not implement missing backend features or turn those failures into passing skips. Full conformance remains a required gate and blocks the parent PR from merging.

The stock fixes protect validation/read failures before writes. They do not introduce one transaction spanning inventory, cost layers and dispatch records. Atomic rollback after later persistence failures remains a separate high-priority implementation and integration-test task.

Client browser tests still mainly stub APIs. A live-backend browser workflow suite, stronger App orchestration coverage, and additional Python/PHP branch coverage remain follow-up work. This batch establishes measured gates and addresses the first critical gaps; it does not claim complete coverage or cross-backend parity.

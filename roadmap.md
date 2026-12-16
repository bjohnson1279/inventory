# Roadmap

Status labels follow the [cross-backend roadmap audit](docs/cross-backend-roadmap-audit-2026-12-15.md) of December 15, 2026 (updating the [December 1 baseline](docs/cross-backend-roadmap-audit-2026-12-01.md)). Item numbers match the audit's matrix, which lists the evidence and open scope for each item.

- **Verified**: a shared conformance scenario exercises the item's core behavior on all four backends.
- **Implemented**: API or domain code exists on the applicable targets, without a shared scenario.
- **Partial**: at least one target is sample, simulated, unverified or drifting.

#### 1. Backend Feature & Implementation Parity

• Database Backup & Restore Helpers: Standardized compressed daily/weekly/monthly database snapshot automation
exists for PostgreSQL in gql-ddd-inventory/infra/db/ but has not been ported to the js-ddd-inventory (Express)
or php-ddd-inventory (Laravel) infrastructure. — **Implemented** (1.1)
• Kafka & Outbox Worker Integration: The Laravel backend (README.md) features distributed Kafka messaging and
a dedicated background outbox worker. The TypeScript backends use local listeners / event-emitters or in-memory
publish-subscribe patterns and need parity for high-scale environments. — **Verified** (1.2)
• Row-Level Security (RLS): Multi-tenant database RLS is fully configured on PostgreSQL in the Laravel/PHP app, but
hasn't been adapted for the Express/Prisma and GraphQL/Prisma setups. — **Implemented** (1.3)

#### 2. Architecture & Code Health Refactoring

• Concrete Domain Events in PHP: As noted in the PHP README.md, domain events in the PHP app currently use
lightweight placeholder types. These need to be refactored into concrete classes and paired with an event-
dispatcher pipeline. — **Implemented** (2.1)
• UUID Generation Library in PHP: PHP integration tests rely on an internal utility for generating mock UUIDs; this
should be updated to a robust community library like ramsey/uuid . — **Implemented** (2.2)
• Performance Optimization Porting: Several N+1 bottlenecks and spatial/memory allocation issues (like caching
spread arrays on getters or converting sequential Promise.all fallbacks to batch transactions) have been
implemented dynamically in Express/Prisma, but need to be systematically audited and ported to the GraphQL and
Laravel repository codebases. — **Partial** (2.3): no Python evidence; no shared query-count or latency baseline.

#### 3. Frontend Consolidation

• Deprecated Frontend Codebases: While the new unified App.tsx handles all 4 backends, legacy independent
frontends still exist in js-ddd-inventory/webapp/ and php-ddd-inventory/frontend/ . Deleting these folders and
fully relying on the centralized client remains to be finalized. — **Implemented** (3.1)

#### 4. Advanced Domain Features & Observability

• **Distributed Tracing & Observability Parity**: Integrate OpenTelemetry to correlate and trace actions (like stock updates, Kafka outbox events, and accounting mappings) across the GraphQL, Express, PHP, and Python backends. — **Implemented** (4.1)
• **Plug-and-Play Costing Strategies**: Implement a domain-layer strategy pattern to support LIFO and WAC (Weighted Average Cost) costing methods in addition to FIFO. — **Verified** (4.2)
• **Intelligent Multi-Location Order Routing**: Build a warehouse routing engine optimizing splits, shipping fees, and location distance. — **Implemented** (4.3)
• **Dynamic Reorder Point (ROP) Tuning**: Implement automated ROP calculations based on sales velocity and lead-time variance. — **Implemented** (4.4)
• **Auto-Retry Use Case Decorator**: Intercept version-based `ConcurrencyException` failures and automatically retry command execution with exponential backoff. — **Implemented** (4.5)
• **Outbound Webhook Delivery Engine**: Build webhook subscription, payload signing, and retry queues for tenant-facing integrations. — **Verified** (4.6)

#### 5. Enterprise Scaling & Predictive Systems

• **Real-Time Collaborative UI via WebSocket Event Sync**: Transition unified client to react immediately to backend WebSocket events (stock changes, discrepancy updates, webhook delivery issues). — **Partial** (5.1): GraphQL and PHP unverified; no live browser test.
• **Interactive 2D Warehouse Bin Map & Heat Visualizer**: Design spatial warehouse visualization in UI highlighting capacity metrics and drawing optimized pick routing paths. — **Partial** (5.2): shared scenarios cover pick routes only; heat visualizer has no browser contract.
• **Machine Learning-Based Demand Forecasting**: Upgrade reorder point calculations with seasonal forecasting algorithms and automated draft Purchase Order creation. — **Verified** (5.3)
• **Cryptographically Signed Compliance Ledger**: Add an immutable event-sourced audit trail securing inventory transactions with cryptographic hash chaining. — **Verified** (5.4)
• **Offline Barcode Buffer & Sync (PWA)**: Implement PWA and IndexedDB support to buffer scan items locally in industrial network dead zones and sync on connection recovery. — **Partial** (5.5): idempotent stock/scan replay verified across all 4 backends (`0007`) and React client; live browser reconnect E2E open.

#### 6. High-Scale Cloud & Autonomous Systems

• **Dynamic Multi-Database Tenant Provisioning (SaaS)**: Move beyond shared-database Row Level Security (RLS) to support runtime database/schema partitioning per tenant. — **Partial** (6.1): implemented across all 4 backends (including Python PR #276); live cross-database isolation drill unverified.
• **Federated GraphQL Gateway**: Subgraph-based architecture (Apollo Federation) dividing Domain contexts (Inventory, Catalog, Accounting) into standalone microservices. — **Implemented** (6.2)
• **AI-Driven Slotting Optimization**: Automatically analyze grid coordinate maps and seasonal sales aggregates to recommend relocations of high-velocity items closer to dispatch areas. — **Verified** (6.3)
• **RFID Bulk Scanning & IoT Integrations**: Integrate event brokers with IoT endpoints to ingest thousands of serial number check-ins simultaneously without UI latency. — **Verified** (6.4)
• **Multi-Region Active-Active Replication & Conflict Resolution**: Strategies and schemas for geo-distributed database clusters utilizing conflict-free replicated data types (CRDTs). — **Verified** (6.5)
• **Autonomous Inventory Management**: Implement an autonomous agentic inventory rebalancing and purchase order engine driven by predictive stockout risk, lead-time variance, and automated supplier workflows. — **Verified** (6.6)

#### 7. Enterprise Supply Chain & Operational Resilience

• **Lot Expiration, FEFO Quarantine & Automated Recall Engine**: Traceability engine with serial lot tracking, expiration enforcement (FEFO), automated lot quarantine, and recall notification pipelines across all 4 backends. — **Verified** (7.1)
• **Dynamic Cross-Docking & Direct Supplier Fulfillment Routing**: Direct transfer from inbound receiving docks to outbound dispatch bays bypassing warehouse bin put-away, and third-party supplier drop-ship routing logic. — **Verified** (7.2)


#### 8. Cross-Backend Conformance & Developer Experience

• **Polyglot Cross-Backend Conformance Test Suite**: Unified black-box integration test runner verifying 100% functional and behavioral parity across GraphQL, Express REST, PHP REST, and Python REST backends. — **Verified** (8.1)
• **Automated OpenAPI & GraphQL Schema Specification Synchronizer**: Automated generator and schema linting tool keeping OpenAPI 3.0 specs and GraphQL IDL definitions in sync with zero drift. — **Verified** (8.2)

#### 9. AI & Intelligent Automation

• **AI Inventory Anomaly & Shrinkage Detection Engine**: Machine learning model in Python sidecar analyzing stock adjustments, cycle counts, and scan timestamps to flag inventory theft, damage, or data entry errors. — **Verified** (9.1)
• **Multi-Warehouse Rebalancing Optimization Matrix**: Smart rebalancing algorithm calculating inter-warehouse transfers based on regional demand spikes, lead times, and shipping costs. — **Verified** (9.2)

#### 10. Platform Resiliency & Event Sourcing

• **Event-Sourced Point-in-Time State Reconstruction & Audit Replay**: Reconstruct historical stock levels, bin configurations, and account balances as of any exact timestamp using the cryptographic ledger. — **Verified** (10.1)
• **Tier-2 Distributed Redis Cache with Outbox Invalidation**: High-performance caching layer in front of DB repositories with pub/sub cache invalidation driven by transactional outbox events. — **Verified** (10.2)

#### 11. Enterprise Logistics, Hardware & Intelligence Extensions

• **Enterprise Logistics & ERP Integrations Framework**: Carrier shipping rate calculation, shipping label / BOL generation (FedEx, UPS, DHL, LTL), and 2-way sync adapters for QuickBooks, NetSuite, and Xero journal postings. — **Partial** (11.1): PHP label/BOL path is sample data; no live provider round trips.
• **Reverse Logistics & Supplier Portal Workflow**: Customer RMA returns inspection, quality grading (Restock, Refurbish, Scrap), and supplier ASN / OTIF performance scorecard portal. — **Verified** (11.2)
• **Thermal Printing & AR-Guided Operations**: Direct ZPL/TSPL thermal printing engine for bin/lot tags and WebXR/AR visual pick-and-pack guidance. — **Partial** (11.3): PHP returns a generated job id without printing; others unverified.
• **Warehouse Digital Twin & Conversational AI Copilot**: Discrete-event scenario simulator for stress-testing fulfillment strategies and LLM-powered natural language warehouse metrics assistant. — **Partial** (11.4): PHP and Python return formula or sample data.
• **ESG Carbon Footprint & Scope 1-3 Emissions Tracking**: Transport mode and warehouse energy carbon emissions calculator for regulatory ESG sustainability reporting. — **Partial** (11.5): PHP returns fixed sample totals.

---

#### 12. Governance & Access Control

• **Granular Role-Based Access Control (RBAC) & Permission Engine**: Permission matrix (resource × action × scope), predefined role templates (warehouse_operator, inventory_manager, finance_auditor, admin, read_only), JWT claims enrichment with permissions array, middleware/guard decorators across all 4 backends, and a UI role management panel with permission toggles. — **Verified** (12.1)
• **Configurable Approval Workflows Engine**: Generic workflow engine defining trigger event → approval chain → escalation timeout → execution. Pre-built templates for PO approval (by $ threshold), stock adjustment sign-off, write-off dual authorization, and RMA disposition review. UI pending approvals inbox, approval history timeline, and webhook/outbox integration for external approval tools. — **Verified** (12.2)

#### 13. Reporting & Analytics

• **Reporting, Saved Views & Export Engine**: Saved report definitions (filters, date range, grouping) stored per-tenant. Scheduled report generation (daily/weekly/monthly) via cron + outbox. Export formats: CSV, PDF (branded templates), Excel (XLSX). Report sharing with expiry and viewer permissions. Dashboard builder for custom KPI widget layouts. — **Verified** (13.1)

#### 14. Ecosystem & Channel Integrations

• **Omnichannel Sales Integration Framework**: Generalized channel adapter interface (sync_inventory, ingest_orders, push_fulfillment_status). Adapters for Shopify (upgrade from stub), Amazon SP-API, WooCommerce REST, and generic CSV/EDI. Channel-specific inventory allocation pools, centralized order ingestion feeding the existing fulfillment routing engine, and oversell conflict resolution across channels. — **Implemented** (14.1)

#### 15. Operational Depth

• **Advanced Cycle Count Program Management**: ABC classification-based frequency scheduling, zone/aisle/bin-based count assignments, blind count mode, variance thresholds triggering automatic recounts, count accuracy KPIs per operator/zone/SKU class, and mobile-first count entry extending the existing PWA/offline capability. — **Verified** (15.1)
• **Supplier Collaboration Portal & ASN/OTIF Expansion**: Supplier-facing portal with separate auth and tenant scoping, electronic ASN submission with PO matching, PO acknowledgment and ship-date commitment workflows, supplier performance dashboard (OTIF %, lead time variance, defect rate), and recall collaboration tracking. — **Implemented** (15.2)
• **Notification Center & Alert Management**: Unified notification aggregator across all alert sources (low-stock, anomalies, rebalance, webhook failures), in-app notification bell with categorized inbox, per-user notification preferences (email, in-app, webhook, SMS), snooze/acknowledge/escalate workflows, and notification history with search and filtering. — **Implemented** (15.3)
• **Inventory Aging & Dead Stock Analysis**: Aging buckets (0–30d, 31–60d, 61–90d, 91–180d, 180d+), dead stock identification (zero-velocity for configurable period), overstock detection vs. projected demand, markdown/liquidation recommendation engine, and integration with ESG module for dead stock waste as Scope 3 emissions. — **Implemented** (15.4)

#### 16. Financial & Platform Maturity

• **Intercompany & Multi-Entity Transfer Accounting**: Entity/legal-entity layer above tenant, intercompany transfer pricing rules (cost-plus, market-based), automatic intercompany elimination journal entries, transfer duty/tariff recording for cross-border movements, and consolidation reports across entities. — **Implemented** (16.1)
• **API Rate Limiting, Usage Metering & Tenant Billing Hooks**: Per-tenant rate limiting (sliding window, token bucket), API usage metering (requests/day, storage, active SKUs, active locations), usage dashboard per tenant, billing event hooks (outbox events for Stripe/billing system ingestion), and configurable tier limits. — **Implemented** (16.2)

#### 17. Computer Vision & Automated QA

• **Computer Vision Receiving & QA Gateway**: Extension of the Python AI/FastAPI sidecar utilizing OpenCV and lightweight vision models (e.g., YOLO) at inbound docks. Features include automated volumetric dimensioning (L×W×H), OCR for recovering damaged/smudged supplier barcodes, and visual anomaly detection for damaged packaging prior to ledger entry. — **Partial** (17.1): sidecar mocks dimensioning, OCR and damage detection.

#### 18. Yield Management & Dynamic Pricing

• **Dynamic Pricing & Algorithmic Liquidation Engine**: Automated yield-management module that calculates holding costs vs. historical demand. Integrates with FEFO lot expiration proximity to automatically push progressive pricing markdowns via Omnichannel adapters (Shopify/Amazon) to maximize capital recovery on aging stock. — **Implemented** (18.1)

#### 19. Workforce & Labor Management

• **Labor Management System (LMS) & Predictive Scheduling**: Tracks warehouse operator KPIs (picks/hour, cycle count accuracy, traversal distance). Correlates with the Machine Learning Demand Forecasting engine to generate predictive labor schedules, preventing understaffing during peak inbound/outbound waves. Includes a gamified UI dashboard for operator engagement. — **Implemented** (19.1)

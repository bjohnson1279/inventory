# Polyglot Inventory Management DDD Study

An enterprise-grade, multi-backend Domain-Driven Design (DDD) comparative architecture study. This repository orchestrates multiple independent backend implementations, a React single-page application client, an AI/ML FastAPI microservice sidecar, and a black-box cross-backend conformance test suite.

The [canonical database contract](database/README.md) provides parent-owned,
versioned PostgreSQL migrations and physical drift checks. It currently installs
alongside legacy backend tables; backend migration and shared-storage parity are
still in progress.

---

## 🏛️ Architecture Overview

The system models a complex warehouse inventory domain featuring multi-tenancy, transactional outbox event streams, FEFO lot expiration, serial lifecycles, and AI-driven warehouse slotting optimization.

```
                                  +------------------------------+
                                  |  react-ddd-inventory-client  |
                                  +--------------+---------------+
                                                 |
                       +-------------------------+-------------------------+
                       |                         |                         |
                       v                         v                         v
            +--------------------+    +--------------------+    +--------------------+    +--------------------+
            |  gql-ddd-inventory |    |  js-ddd-inventory  |    |  php-ddd-inventory |    |python-ddd-inventory|
            |  (GraphQL / TS)    |    |  (Fastify REST / TS|    |  (Hexagonal / PHP) |    |  (FastAPI / Python)|
            +----------+---------+    +----------+---------+    +----------+---------+    +----------+---------+
                       |                         |                         |
                       +-------------------------+-------------------------+
                                                 |
                                                 v
                                 +-------------------------------+
                                 |   inventory-python-sidecar    |
                                 | (FastAPI 3D Slotting & AI)    |
                                 +-------------------------------+
```

---

## 📦 Submodule Ecosystem

This parent repository links five standalone Git repositories as submodules:

| Submodule | Technology Stack | Architecture Pattern | Key Features |
| :--- | :--- | :--- | :--- |
| **[gql-ddd-inventory](https://github.com/bjohnson1279/gql-ddd-inventory)** | TypeScript, Node.js, Express, Apollo Server, Prisma, PostgreSQL | Layered DDD / Subgraph Federation | GraphQL API, Apollo Federation v2, Prisma ORM |
| **[js-ddd-inventory](https://github.com/bjohnson1279/js-ddd-inventory)** | TypeScript, Node.js, Fastify, Prisma, PostgreSQL | Bounded Context DDD | REST API, Bounded Context module structure |
| **[php-ddd-inventory](https://github.com/bjohnson1279/php-ddd-inventory)** | PHP 8.2, Eloquent ORM, TimescaleDB, Mosquitto MQTT | Hexagonal (Ports & Adapters) | Pure PHP Hexagonal architecture, TimescaleDB ledgers |
| **[python-ddd-inventory](https://github.com/bjohnson1279/python-ddd-inventory)** | Python 3.11, FastAPI, SQLAlchemy | Layered DDD | High-performance Python backend with async FastAPI |
| **[react-ddd-inventory-client](https://github.com/bjohnson1279/react-ddd-inventory-client)** | React, TypeScript, Vite, TailwindCSS | SPA Client | Multi-backend admin dashboard & developer panels |
| **[inventory-python-sidecar](https://github.com/bjohnson1279/inventory-python-sidecar)** | Python 3.11, FastAPI, NumPy, SciPy | Microservice Sidecar | 3D Manhattan distance slotting & ML shrinkage detection |

---

## 🚀 Quick Start

### 1. Clone with Submodules

To clone the entire repository along with all 5 submodules:

```bash
git clone --recursive https://github.com/bjohnson1279/inventory.git
cd inventory
```

If you already cloned without `--recursive`, initialize and pull the submodules:

```bash
git submodule update --init --recursive
```

### 2. Boot Full Multi-Backend Stack via Docker Compose

First copy `.env.example` to `.env` and set `JWT_SECRET`, `ENCRYPTION_KEY` and `TENANT_ENCRYPTION_KEY` to your own random values. The stack does not start without them; the comments in the file show how to make one.

To build and start all 8 containers simultaneously (4 Backends, React Frontend, Python Sidecar, PostgreSQL, and Redis):

```bash
docker compose up -d --build
```

If you ran the stack before the Express backend was renamed to Fastify, rename `EXPRESS_PORT` to `FASTIFY_PORT` in `.env` and remove the old container once with `docker rm -f inventory-express-backend`. It uses the same port.

GraphQL, Fastify and Python each keep their data in their own database on the same Postgres server: `inventory_gql`, `inventory_fastify` and `inventory_python`. Each database and its tables are created on startup. PHP uses `inventory_db`. The shared canonical tables are also there, and the other three use them. Data that the other three saved in `inventory_db` before this change stays there and is not copied.

GraphQL, PHP and Python do not let anyone create an account until you set `SETUP_TOKEN` in `.env` and run `docker compose up -d gql-backend php-backend python-backend`. Then send the same value in the `X-Setup-Token` header. GraphQL reads it for its `setup` mutation, and PHP for `/api/setup`. For Python:

```bash
curl -X POST http://localhost:8001/api/auth/setup \
  -H "Content-Type: application/json" -H "X-Setup-Token: <your SETUP_TOKEN>" \
  -d '{"tenantId":"my-shop","orgName":"My Shop","adminName":"Your Name","adminEmail":"you@example.com","adminPassword":"<a long password>"}'
```

#### Service Endpoints & Port Map

| Container | Service / Architecture | Host Port | In-Container Port | Healthcheck Endpoint |
| :--- | :--- | :--- | :--- | :--- |
| **`inventory-react-client`** | React 19 Frontend SPA (Nginx) | `http://localhost:3000` | `80` | `GET /` |
| **`inventory-gql-backend`** | GraphQL TypeScript (Apollo Server) | `http://localhost:4000` | `4000` | `GET /health` |
| **`inventory-fastify-backend`** | Fastify TypeScript REST | `http://localhost:5000` | `5000` | `GET /health` |
| **`inventory-php-backend`** | PHP 8.2 Hexagonal REST (TimescaleDB) | `http://localhost:8000` | `8000` | `GET /health` |
| **`inventory-python-backend`** | Python 3.11 FastAPI REST | `http://localhost:8001` | `8000` | `GET /health` |
| **`inventory-python-sidecar`** | Python AI/FastAPI (3D Slotting) | `http://localhost:5005` | `5000` | `GET /health` |
| **`inventory-postgres`** | TimescaleDB / PostgreSQL 16 | `localhost:5432` | `5432` | `pg_isready` |
| **`inventory-redis`** | Redis 7 Cache & Broker | `localhost:6379` | `6379` | `redis-cli ping` |

Postgres and Redis accept connections from this computer only. If you started them before this was added, recreate them with `docker compose up -d postgres redis`. The Postgres data is kept.

To stop all containers:
```bash
docker compose down
```

---

## 🧪 Cross-Backend Conformance Test Suite

The repository includes an automated pytest-based black-box conformance test suite ([docker-compose.conformance.yml](docker-compose.conformance.yml)) that runs identical test vectors against all four backend variants to verify 100% behavioral, API payload, and error parity.

### Run Conformance Tests via Docker Compose

```bash
docker-compose -f docker-compose.conformance.yml up --build --exit-code-from conformance-runner
```

The conformance suite verifies:
* **Inventory CRUD & Allocations**: Stock receiving, dispatches, reservations, and backorders.
* **Lot Expiration & FEFO Recalls**: First-Expired-First-Out picking logic and lot quarantine.
* **Serial Item Lifecycles**: Serialized barcode registration, state transitions, and audit logs.
* **Kit Assembly & Disassembly**: Bill of Materials (BOM) explosion and multi-component stock checks.
* **Warehouse Slotting Optimization**: 3D grid spatial layout and travel-distance minimization via Python sidecar.
* **Cryptographic Compliance Ledger**: Sequence numbering, SHA-256 hash chains, and tamper verification.

---

## 📑 Core Documentation

* 📜 **[Architecture Summary](ARCHITECTURE_SUMMARY.md)**: In-depth comparison of the DDD patterns used across GraphQL, Fastify, PHP, and Python backends.
* 🗺️ **[Feature Roadmap](roadmap.md)**: Active and completed features across domain components, resilience patterns, and AI automation.

---

## 🔄 Updating Submodules

To pull the latest updates across all submodules simultaneously:

```bash
git submodule update --remote --merge
```

---

## 📜 License

This comparative DDD study is open source under the MIT License.

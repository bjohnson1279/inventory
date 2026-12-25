# Inventory Serverless AWS CDK Stack

Deploys all 4 Node and Python Inventory DDD services as **AWS Lambda Container Images** behind **API Gateway HTTP API v2**, **RDS Proxy + PostgreSQL 16**, and **EventBridge Scheduler** worker Lambdas.

## Architecture

- **HTTP API Lambdas (4):**
  - `inventory-<stage>-js-api` (`js-ddd-inventory/Dockerfile.lambda` → `dist/lambda.handler`)
  - `inventory-<stage>-gql-api` (`gql-ddd-inventory/Dockerfile.lambda` → `dist/lambda.handler`)
  - `inventory-<stage>-python-api` (`python-ddd-inventory/Dockerfile.lambda` → `src.presentation.lambda_handler.handler`)
  - `inventory-<stage>-sidecar-api` (`inventory-python-sidecar/Dockerfile.lambda` → `app.lambda_handler.handler`)
- **EventBridge Worker Lambdas (3, reusing the same ECR images with `ImageConfig.Command` overrides):**
  - `inventory-<stage>-js-worker` (`dist/lambda-worker.handler`, `rate(1 minute)`)
  - `inventory-<stage>-gql-worker` (`dist/lambda-worker.handler`, `rate(1 minute)` + daily `audit` schedule)
  - `inventory-<stage>-python-worker` (`src.presentation.lambda_worker.handler`, `rate(1 minute)`)
- **Data Plane:** PostgreSQL 16 in private isolated subnets fronted by **RDS Proxy** (`requireTLS: true`).

## Usage

```bash
cd infra/cdk
npm install
npm test                    # Runs hermetic CDK template assertions (no Docker or AWS account needed)
npx cdk synth -c stage=dev  # Synthesizes CloudFormation template
npx cdk deploy -c stage=dev # Builds & pushes Lambda container images to ECR and deploys stack
```

> **Note:** After the first deploy, populate `JWT_SECRET`, `ENCRYPTION_KEY`, and `SIDECAR_API_KEY` in the Secrets Manager secret created at `inventory/<stage>/app-secrets`.

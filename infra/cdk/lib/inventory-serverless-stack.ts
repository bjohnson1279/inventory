import * as path from "path";
import * as cdk from "aws-cdk-lib";
import * as ec2 from "aws-cdk-lib/aws-ec2";
import * as rds from "aws-cdk-lib/aws-rds";
import * as lambda from "aws-cdk-lib/aws-lambda";
import * as ecr from "aws-cdk-lib/aws-ecr";
import * as apigwv2 from "aws-cdk-lib/aws-apigatewayv2";
import * as integrations from "aws-cdk-lib/aws-apigatewayv2-integrations";
import * as events from "aws-cdk-lib/aws-events";
import * as targets from "aws-cdk-lib/aws-events-targets";
import * as secretsmanager from "aws-cdk-lib/aws-secretsmanager";
import { Construct } from "constructs";

export interface InventoryServerlessStackProps extends cdk.StackProps {
  /** Deployment stage label (e.g. dev, staging, prod). */
  stage?: string;
  /**
   * Optional override for unit tests so CDK synth can run without invoking Docker.
   * When true, placeholder ECR image references are used instead of DockerImageAsset builds.
   */
  usePlaceholderImages?: boolean;
}

export class InventoryServerlessStack extends cdk.Stack {
  public readonly httpApi: apigwv2.HttpApi;
  public readonly dbProxy: rds.DatabaseProxy;

  constructor(scope: Construct, id: string, props: InventoryServerlessStackProps = {}) {
    super(scope, id, props);

    const stage = props.stage ?? "prod";
    const repoRoot = path.resolve(__dirname, "../../..");

    // 1. Networking (2 AZs: public for NAT/egress, private with egress for Lambdas & RDS Proxy)
    const vpc = new ec2.Vpc(this, "InventoryVpc", {
      maxAzs: 2,
      natGateways: 1,
      subnetConfiguration: [
        { name: "Public", subnetType: ec2.SubnetType.PUBLIC, cidrMask: 24 },
        { name: "PrivateApp", subnetType: ec2.SubnetType.PRIVATE_WITH_EGRESS, cidrMask: 24 },
        { name: "PrivateDb", subnetType: ec2.SubnetType.PRIVATE_ISOLATED, cidrMask: 24 },
      ],
    });

    const lambdaSecurityGroup = new ec2.SecurityGroup(this, "LambdaSecurityGroup", {
      vpc,
      description: "Security group for Inventory serverless API and worker Lambdas",
      allowAllOutbound: true,
    });

    const dbSecurityGroup = new ec2.SecurityGroup(this, "DatabaseSecurityGroup", {
      vpc,
      description: "Security group for PostgreSQL 16 and RDS Proxy",
      allowAllOutbound: false,
    });
    dbSecurityGroup.addIngressRule(
      lambdaSecurityGroup,
      ec2.Port.tcp(5432),
      "Allow PostgreSQL access from Inventory Lambdas"
    );

    // 2. Shared application secrets (JWT signing, field encryption, sidecar API key)
    const appSecrets = new secretsmanager.Secret(this, "InventoryAppSecrets", {
      secretName: `inventory/${stage}/app-secrets`,
      description: "Shared JWT_SECRET, ENCRYPTION_KEY, and SIDECAR_API_KEY for Inventory Lambdas",
      generateSecretString: {
        secretStringTemplate: JSON.stringify({
          JWT_SECRET: "REPLACE_ME_IN_SECRETS_MANAGER",
          ENCRYPTION_KEY: "REPLACE_ME_IN_SECRETS_MANAGER",
          SIDECAR_API_KEY: "REPLACE_ME_IN_SECRETS_MANAGER",
        }),
        generateStringKey: "GENERATED_NONCE",
      },
    });

    // 3. PostgreSQL 16 + RDS Proxy (prevents connection exhaustion across concurrent Lambdas)
    const dbCredentials = rds.Credentials.fromGeneratedSecret("inventory_admin", {
      secretName: `inventory/${stage}/db-credentials`,
    });

    const database = new rds.DatabaseInstance(this, "CanonicalPostgres", {
      engine: rds.DatabaseInstanceEngine.postgres({
        version: rds.PostgresEngineVersion.VER_16,
      }),
      vpc,
      vpcSubnets: { subnetType: ec2.SubnetType.PRIVATE_ISOLATED },
      securityGroups: [dbSecurityGroup],
      instanceType: ec2.InstanceType.of(ec2.InstanceClass.T4G, ec2.InstanceSize.MICRO),
      databaseName: "inventory_canonical",
      credentials: dbCredentials,
      allocatedStorage: 20,
      maxAllocatedStorage: 100,
      storageEncrypted: true,
      multiAz: stage === "prod",
      removalPolicy: stage === "prod" ? cdk.RemovalPolicy.RETAIN : cdk.RemovalPolicy.DESTROY,
      deletionProtection: stage === "prod",
    });

    this.dbProxy = database.addProxy("CanonicalPostgresProxy", {
      secrets: [database.secret!],
      vpc,
      vpcSubnets: { subnetType: ec2.SubnetType.PRIVATE_WITH_EGRESS },
      securityGroups: [dbSecurityGroup],
      requireTLS: true,
      maxConnectionsPercent: 90,
      idleClientTimeout: cdk.Duration.minutes(10),
    });

    // Helper to build Lambda Container Image code from each submodule's Dockerfile.lambda
    const placeholderRepo = props.usePlaceholderImages
      ? ecr.Repository.fromRepositoryName(this, "PlaceholderEcrRepo", "inventory-placeholder")
      : undefined;

    const imageCodeFor = (
      serviceDir: string,
      cmdOverride?: string[]
    ): lambda.DockerImageCode => {
      if (placeholderRepo) {
        return lambda.DockerImageCode.fromEcr(placeholderRepo, {
          tagOrDigest: `${serviceDir}-latest`,
          cmd: cmdOverride,
        });
      }
      return lambda.DockerImageCode.fromImageAsset(path.join(repoRoot, serviceDir), {
        file: "Dockerfile.lambda",
        cmd: cmdOverride,
      });
    };

    const commonDbEnv = {
      SERVERLESS: "true",
      STORAGE_MODE: "canonical",
      DB_HOST: this.dbProxy.endpoint,
      DB_PORT: "5432",
      DB_NAME: "inventory_canonical",
      DB_SECRET_ARN: database.secret!.secretArn,
      APP_SECRETS_ARN: appSecrets.secretArn,
      PG_POOL_MAX: "2",
      SKIP_STARTUP_MIGRATIONS: "true",
    };

    // 4. Inventory Python ML Sidecar Lambda (Container Image: Python 3.13 + numpy/scipy/sklearn)
    const sidecarFunction = new lambda.DockerImageFunction(this, "SidecarApiFunction", {
      functionName: `inventory-${stage}-sidecar-api`,
      code: imageCodeFor("inventory-python-sidecar"),
      memorySize: 1024,
      timeout: cdk.Duration.seconds(30),
      vpc,
      vpcSubnets: { subnetType: ec2.SubnetType.PRIVATE_WITH_EGRESS },
      securityGroups: [lambdaSecurityGroup],
      environment: {
        SERVERLESS: "true",
        DISABLE_IN_MEMORY_RATE_LIMIT: "true",
        APP_SECRETS_ARN: appSecrets.secretArn,
      },
    });
    appSecrets.grantRead(sidecarFunction);

    // 5. Node Fastify REST API Lambda (js-ddd-inventory)
    const jsApiFunction = new lambda.DockerImageFunction(this, "JsApiFunction", {
      functionName: `inventory-${stage}-js-api`,
      code: imageCodeFor("js-ddd-inventory"),
      memorySize: 512,
      timeout: cdk.Duration.seconds(30),
      vpc,
      vpcSubnets: { subnetType: ec2.SubnetType.PRIVATE_WITH_EGRESS },
      securityGroups: [lambdaSecurityGroup],
      environment: {
        ...commonDbEnv,
        DISABLE_WORKERS: "true",
        DISABLE_WEBSOCKETS: "true",
      },
    });
    database.secret!.grantRead(jsApiFunction);
    appSecrets.grantRead(jsApiFunction);

    // 6. Node Express + Apollo GraphQL API Lambda (gql-ddd-inventory)
    const gqlApiFunction = new lambda.DockerImageFunction(this, "GqlApiFunction", {
      functionName: `inventory-${stage}-gql-api`,
      code: imageCodeFor("gql-ddd-inventory"),
      memorySize: 512,
      timeout: cdk.Duration.seconds(30),
      vpc,
      vpcSubnets: { subnetType: ec2.SubnetType.PRIVATE_WITH_EGRESS },
      securityGroups: [lambdaSecurityGroup],
      environment: {
        ...commonDbEnv,
        DISABLE_WORKERS: "true",
        DISABLE_WEBSOCKETS: "true",
      },
    });
    database.secret!.grantRead(gqlApiFunction);
    appSecrets.grantRead(gqlApiFunction);

    // 7. Python FastAPI REST API Lambda (python-ddd-inventory)
    const pythonApiFunction = new lambda.DockerImageFunction(this, "PythonApiFunction", {
      functionName: `inventory-${stage}-python-api`,
      code: imageCodeFor("python-ddd-inventory"),
      memorySize: 512,
      timeout: cdk.Duration.seconds(30),
      vpc,
      vpcSubnets: { subnetType: ec2.SubnetType.PRIVATE_WITH_EGRESS },
      securityGroups: [lambdaSecurityGroup],
      environment: {
        ...commonDbEnv,
        OUTBOX_ENABLED: "false",
        DISABLE_WEBSOCKETS: "true",
      },
    });
    database.secret!.grantRead(pythonApiFunction);
    appSecrets.grantRead(pythonApiFunction);

    // 8. API Gateway HTTP API v2 routing all 4 backends
    this.httpApi = new apigwv2.HttpApi(this, "InventoryHttpApi", {
      apiName: `inventory-${stage}-http-api`,
      description: "Unified HTTP API v2 gateway for Node and Python Inventory DDD Lambdas",
      corsPreflight: {
        allowHeaders: ["Authorization", "Content-Type", "X-Tenant-ID", "Idempotency-Key", "X-API-Key"],
        allowMethods: [
          apigwv2.CorsHttpMethod.GET,
          apigwv2.CorsHttpMethod.POST,
          apigwv2.CorsHttpMethod.PUT,
          apigwv2.CorsHttpMethod.PATCH,
          apigwv2.CorsHttpMethod.DELETE,
          apigwv2.CorsHttpMethod.OPTIONS,
        ],
        allowOrigins: ["*"],
      },
    });

    const jsIntegration = new integrations.HttpLambdaIntegration("JsApiIntegration", jsApiFunction);
    const gqlIntegration = new integrations.HttpLambdaIntegration("GqlApiIntegration", gqlApiFunction);
    const pyIntegration = new integrations.HttpLambdaIntegration("PythonApiIntegration", pythonApiFunction);
    const sidecarIntegration = new integrations.HttpLambdaIntegration("SidecarApiIntegration", sidecarFunction);

    this.httpApi.addRoutes({
      path: "/js/{proxy+}",
      methods: [apigwv2.HttpMethod.ANY],
      integration: jsIntegration,
    });
    this.httpApi.addRoutes({
      path: "/gql/{proxy+}",
      methods: [apigwv2.HttpMethod.ANY],
      integration: gqlIntegration,
    });
    this.httpApi.addRoutes({
      path: "/graphql",
      methods: [apigwv2.HttpMethod.GET, apigwv2.HttpMethod.POST],
      integration: gqlIntegration,
    });
    this.httpApi.addRoutes({
      path: "/py/{proxy+}",
      methods: [apigwv2.HttpMethod.ANY],
      integration: pyIntegration,
    });
    this.httpApi.addRoutes({
      path: "/sidecar/{proxy+}",
      methods: [apigwv2.HttpMethod.ANY],
      integration: sidecarIntegration,
    });

    // 9. EventBridge-Scheduled Worker Lambdas (reusing the same container images with CMD overrides)
    const jsWorkerFunction = new lambda.DockerImageFunction(this, "JsWorkerFunction", {
      functionName: `inventory-${stage}-js-worker`,
      code: imageCodeFor("js-ddd-inventory", ["dist/lambda-worker.handler"]),
      memorySize: 512,
      timeout: cdk.Duration.seconds(60),
      vpc,
      vpcSubnets: { subnetType: ec2.SubnetType.PRIVATE_WITH_EGRESS },
      securityGroups: [lambdaSecurityGroup],
      environment: {
        ...commonDbEnv,
        DISABLE_WORKERS: "true",
        DISABLE_WEBSOCKETS: "true",
      },
    });
    database.secret!.grantRead(jsWorkerFunction);
    appSecrets.grantRead(jsWorkerFunction);

    const gqlWorkerFunction = new lambda.DockerImageFunction(this, "GqlWorkerFunction", {
      functionName: `inventory-${stage}-gql-worker`,
      code: imageCodeFor("gql-ddd-inventory", ["dist/lambda-worker.handler"]),
      memorySize: 512,
      timeout: cdk.Duration.seconds(60),
      vpc,
      vpcSubnets: { subnetType: ec2.SubnetType.PRIVATE_WITH_EGRESS },
      securityGroups: [lambdaSecurityGroup],
      environment: {
        ...commonDbEnv,
        DISABLE_WORKERS: "true",
        DISABLE_WEBSOCKETS: "true",
      },
    });
    database.secret!.grantRead(gqlWorkerFunction);
    appSecrets.grantRead(gqlWorkerFunction);

    const pythonWorkerFunction = new lambda.DockerImageFunction(this, "PythonWorkerFunction", {
      functionName: `inventory-${stage}-python-worker`,
      code: imageCodeFor("python-ddd-inventory", ["src.presentation.lambda_worker.handler"]),
      memorySize: 512,
      timeout: cdk.Duration.seconds(60),
      vpc,
      vpcSubnets: { subnetType: ec2.SubnetType.PRIVATE_WITH_EGRESS },
      securityGroups: [lambdaSecurityGroup],
      environment: {
        ...commonDbEnv,
        OUTBOX_ENABLED: "false",
        DISABLE_WEBSOCKETS: "true",
      },
    });
    database.secret!.grantRead(pythonWorkerFunction);
    appSecrets.grantRead(pythonWorkerFunction);

    // 1-minute EventBridge schedule for outbox & webhook delivery ticks
    new events.Rule(this, "WorkerOneMinuteSchedule", {
      schedule: events.Schedule.rate(cdk.Duration.minutes(1)),
      description: "Triggers outbox and webhook delivery worker Lambdas every minute",
      targets: [
        new targets.LambdaFunction(jsWorkerFunction),
        new targets.LambdaFunction(gqlWorkerFunction),
        new targets.LambdaFunction(pythonWorkerFunction),
      ],
    });

    // Daily EventBridge schedule for GraphQL inventory consistency audits
    new events.Rule(this, "GqlDailyAuditSchedule", {
      schedule: events.Schedule.rate(cdk.Duration.days(1)),
      description: "Triggers daily consistency audit tick in gql-ddd-inventory worker Lambda",
      targets: [
        new targets.LambdaFunction(gqlWorkerFunction, {
          event: events.RuleTargetInput.fromObject({
            detail: { tasks: ["audit"] },
          }),
        }),
      ],
    });

    // 10. Stack Outputs
    new cdk.CfnOutput(this, "HttpApiUrl", {
      value: this.httpApi.url ?? "",
      description: "API Gateway HTTP API v2 base URL",
    });

    new cdk.CfnOutput(this, "RdsProxyEndpoint", {
      value: this.dbProxy.endpoint,
      description: "RDS Proxy endpoint for PostgreSQL 16 canonical storage",
    });

    new cdk.CfnOutput(this, "AppSecretsArn", {
      value: appSecrets.secretArn,
      description: "Secrets Manager ARN containing JWT_SECRET, ENCRYPTION_KEY, and SIDECAR_API_KEY",
    });
  }
}

import * as cdk from "aws-cdk-lib";
import { Match, Template } from "aws-cdk-lib/assertions";
import { InventoryServerlessStack } from "../lib/inventory-serverless-stack";

describe("InventoryServerlessStack", () => {
  const app = new cdk.App();
  const stack = new InventoryServerlessStack(app, "TestInventoryServerlessStack", {
    stage: "test",
    usePlaceholderImages: true,
  });
  const template = Template.fromStack(stack);

  it("provisions all 4 HTTP API Lambdas and 3 EventBridge Worker Lambdas as Container Images", () => {
    template.resourceCountIs("AWS::Lambda::Function", 7);

    template.hasResourceProperties("AWS::Lambda::Function", {
      FunctionName: "inventory-test-sidecar-api",
      PackageType: "Image",
      MemorySize: 1024,
      Environment: {
        Variables: Match.objectLike({
          SERVERLESS: "true",
          DISABLE_IN_MEMORY_RATE_LIMIT: "true",
        }),
      },
    });

    template.hasResourceProperties("AWS::Lambda::Function", {
      FunctionName: "inventory-test-js-api",
      PackageType: "Image",
      Environment: {
        Variables: Match.objectLike({
          SERVERLESS: "true",
          STORAGE_MODE: "canonical",
          DISABLE_WORKERS: "true",
          DISABLE_WEBSOCKETS: "true",
          PG_POOL_MAX: "2",
        }),
      },
    });

    template.hasResourceProperties("AWS::Lambda::Function", {
      FunctionName: "inventory-test-gql-api",
      PackageType: "Image",
      Environment: {
        Variables: Match.objectLike({
          SERVERLESS: "true",
          STORAGE_MODE: "canonical",
          DISABLE_WORKERS: "true",
          DISABLE_WEBSOCKETS: "true",
        }),
      },
    });

    template.hasResourceProperties("AWS::Lambda::Function", {
      FunctionName: "inventory-test-python-api",
      PackageType: "Image",
      Environment: {
        Variables: Match.objectLike({
          SERVERLESS: "true",
          STORAGE_MODE: "canonical",
          OUTBOX_ENABLED: "false",
          DISABLE_WEBSOCKETS: "true",
        }),
      },
    });
  });

  it("overrides container CMD for the 3 EventBridge worker Lambdas", () => {
    template.hasResourceProperties("AWS::Lambda::Function", {
      FunctionName: "inventory-test-js-worker",
      ImageConfig: { Command: ["dist/lambda-worker.handler"] },
    });

    template.hasResourceProperties("AWS::Lambda::Function", {
      FunctionName: "inventory-test-gql-worker",
      ImageConfig: { Command: ["dist/lambda-worker.handler"] },
    });

    template.hasResourceProperties("AWS::Lambda::Function", {
      FunctionName: "inventory-test-python-worker",
      ImageConfig: { Command: ["src.presentation.lambda_worker.handler"] },
    });
  });

  it("provisions PostgreSQL 16 RDS instance with RDS Proxy", () => {
    template.hasResourceProperties("AWS::RDS::DBInstance", {
      Engine: "postgres",
      EngineVersion: Match.stringLikeRegexp("^16"),
      DBName: "inventory_canonical",
    });
    template.resourceCountIs("AWS::RDS::DBProxy", 1);
  });

  it("wires API Gateway HTTP API v2 routes for all 4 backends", () => {
    template.resourceCountIs("AWS::ApiGatewayV2::Api", 1);
    template.hasResourceProperties("AWS::ApiGatewayV2::Route", { RouteKey: "ANY /js/{proxy+}" });
    template.hasResourceProperties("AWS::ApiGatewayV2::Route", { RouteKey: "ANY /gql/{proxy+}" });
    template.hasResourceProperties("AWS::ApiGatewayV2::Route", { RouteKey: "POST /graphql" });
    template.hasResourceProperties("AWS::ApiGatewayV2::Route", { RouteKey: "ANY /py/{proxy+}" });
    template.hasResourceProperties("AWS::ApiGatewayV2::Route", { RouteKey: "ANY /sidecar/{proxy+}" });
  });

  it("wires 1-minute and daily EventBridge rules targeting worker Lambdas", () => {
    template.hasResourceProperties("AWS::Events::Rule", {
      ScheduleExpression: "rate(1 minute)",
    });
    template.hasResourceProperties("AWS::Events::Rule", {
      ScheduleExpression: "rate(1 day)",
    });
  });
});

#!/usr/bin/env node
import * as cdk from "aws-cdk-lib";
import { InventoryServerlessStack } from "../lib/inventory-serverless-stack";

const app = new cdk.App();

new InventoryServerlessStack(app, "InventoryServerlessStack", {
  env: {
    account: process.env.CDK_DEFAULT_ACCOUNT,
    region: process.env.CDK_DEFAULT_REGION || "us-east-1",
  },
  stage: app.node.tryGetContext("stage") || "prod",
});

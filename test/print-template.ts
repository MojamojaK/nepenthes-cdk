// Prints the stack's CloudFormation template as JSON, without bundling the Lambda package (no pip, no network).
// The Python integration tests (lambda/tests/integration) read the functions, topics and alarms from it.
import * as cdk from 'aws-cdk-lib';
import { NepenthesCDKStack } from '../lib/nepenthes_cdk-stack';

const app = new cdk.App({ context: { 'aws:cdk:bundling-stacks': [] } });
const stack = new NepenthesCDKStack(app, 'NepenthesCDKStack');
process.stdout.write(JSON.stringify(app.synth().getStackByName(stack.stackName).template));

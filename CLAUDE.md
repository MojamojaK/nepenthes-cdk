# CLAUDE.md

## Project Overview

Nepenthes-CDK is an AWS CDK (TypeScript) project with one job: noticing when the Raspberry Pi that runs the Nepenthes terrarium goes silent. It turns the Pi's plug on, and pages the owner if that doesn't help. Readings, dashboards and every other alert are in nepenthes-server on the owner's Mac.

## Architecture

```
Pi --MQTT--> IoT rules --> Heartbeat metric (every plug and a meter seen)
                       --> LoopAlive metric (the Pi's loop runs and can switch plugs)

LoopAlive: 1 bad 15-min period --> NHeartbeatPowerOnAlarm --> NPiPowerOnTopic --> pi_plug_on Lambda (SwitchBot turnOn)
LoopAlive: 3 bad periods       --> NLoopSilentAlarm --> NSafeOffTopic --> safe_off Lambda (heating/cooling off) --> NFormattedAlarmTopic --> Email
Heartbeat: 3 bad periods       --> NHomeHeartbeatMissingAlarm --> NAlarmTopic --> Pushover Lambda + Email formatter Lambda --> NFormattedAlarmTopic --> Email
                                                            \--> NOkActionTopic (recovery) --> Email formatter Lambda
```

The page says whether NLoopSilentAlarm is on too, so "Pi down" can be told from "a plug or every meter missing". A Pi that sends no `loop_alive` yet counts by its heartbeat, so either repo can be deployed first.

Any of the 4 Lambdas fails --> its error alarm --> NFormattedAlarmTopic --> Email (no Lambda in between)

Pi --MQTT--> NSecurityAlertRule --> NFormattedAlarmTopic --> Email, and NSecurityTopic --> Pushover Lambda. NSecurityLogRule keeps every notice in the NSecurityLog log group for a year. (Logins, sudo use and new code on the Pi: `helpers/security_alerts.py` in sb-nepenthes-environment.)

The heartbeat rule writes 1 when every plug and at least one meter answer the Pi, and otherwise nothing. The loop rule writes LoopAlive 1 when the Pi says `loop_alive` (its loop has run for 5 minutes and Bluetooth works). The alarms count a period without one as bad.

## Build & Test

```bash
# Install dependencies
npm ci

# Build TypeScript
npm run build

# Run CDK tests (Jest, 100% coverage threshold)
npm run test

# Run Python Lambda tests (pytest, 100% coverage threshold), the integration tests included
cd lambda && uv sync && uv run pytest tests/ -v

# CDK operations
npx cdk diff
npx cdk deploy --all --require-approval never
```

The integration tests (`lambda/tests/integration`) build a made-up account from the stack's template (`test/print-template.ts`, no bundling), run each function in its own process as Lambda would (`lambda_runner.py`), and pass messages on through the topics and alarms as the template wires them. AWS is moto, SwitchBot and Pushover are local stand-ins (`stand_ins.py`; their replies follow the APIs' documented shapes, not recordings), and the runner refuses every connection off the machine. Each run writes what the owner would receive to `tests/integration/last-run/` (git-ignored): read it after a change to the emails or pages.

Secrets are in SSM Parameter Store (`/nepenthes/...`, us-west-2), created by hand; their names are in `lib/constants.ts`. Never put a secret or the alarm email in this public repo, a Lambda environment variable or the template: the Lambdas get the parameter names and read the values at run time (`lambda/secrets_store.py`, 10-minute cache), and the email is resolved by CloudFormation at deploy. The `.env` this repo once committed (dotenvx-encrypted, 2026-02 to 2026-12) is gone, but its history stays public, so no key that was ever in it may be reused.

## Project Structure

- `bin/nepenthes_cdk.ts` - CDK app entry point (includes cdk-nag)
- `lib/constants.ts` - The secrets' SSM parameter names and the heartbeat metric's name
- `lib/nepenthes_cdk-stack.ts` - Main stack: IoT rule and its role, SNS topics, the 4 Lambda error alarms
- `lib/lambda-functions.ts` - The 4 Lambda functions (Python 3.15, ARM64)
- `lib/nepenthes-alarms.ts` - The 3 alarms on the Pi's heartbeat and loop
- `lambda/` - Python Lambda source code and tests
- `test/` - CDK unit tests (Jest)
- `deploy/` - The one npm package the deploy job installs
- `bootstrap/` - Copies of the CloudFormation execution policy and the roles' permissions boundary; the real ones are in `aws-infra`
- `.github/workflows/deploy.yml` - CI/CD: test, build, then deploy on push to main

## Lambda Functions

| Function | Trigger | Purpose |
|---|---|---|
| `nepenthes_pushover` | SNS (NAlarmTopic, NSecurityTopic), EventBridge (11:00 JST) | Sends critical Pushover notifications (priority 2, skips OK state). Silent (priority -1) from 23:00 to 11:00 JST; at 11:00 it rings for alarms that started in that time and are still on. Fails if Pushover refuses the message |
| `nepenthes_alarm_email_formatter` | SNS (NAlarmTopic + NOkActionTopic) | Formats alarm JSON into readable email, publishes to NFormattedAlarmTopic |
| `nepenthes_pi_plug_on` | SNS (NPiPowerOnTopic) | Turns the Pi's plug ("N. Pi") on through the SwitchBot API |
| `nepenthes_safe_off` | SNS (NSafeOffTopic; acts only on NLoopSilentAlarm) | When the Pi has shown no sign for 45 minutes that it can switch its plugs, switches N. Peltier Upper/Lower, N. UV and N. Heater off (one at a time; a failure doesn't stop the others) and emails which went off. Pump, fans and fogger are left alone |

## CloudWatch Metrics

- **Namespace**: `NHomeZero`
- **Heartbeat** and **LoopAlive** (no dimensions) are the only metrics still written. Older ones (Temperature, Power, ...) stay readable until CloudWatch expires them, after 15 months.

## AWS CLI

AWS credentials may be configured via AWS CLI profiles (`aws configure` / `aws sso login`), instance roles, or environment variables (`AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`, `AWS_DEFAULT_REGION`) as a fallback. Region is `us-west-2`. Install the CLI with `pip install awscli` if not present. Verify access with `aws sts get-caller-identity`.

### Useful commands

```bash
# CloudFormation stack status
aws cloudformation describe-stack-events --stack-name NepenthesCDKStack \
  --query 'StackEvents[:10].[Timestamp,ResourceStatus,LogicalResourceId,ResourceStatusReason]' --output table

# List custom metrics
aws cloudwatch list-metrics --namespace "NHomeZero" \
  --query 'Metrics[*].[MetricName, Dimensions[0].Name, Dimensions[0].Value]' --output table

# Heartbeat over the last hour
aws cloudwatch get-metric-data \
  --metric-data-queries '[{"Id":"h","MetricStat":{"Metric":{"Namespace":"NHomeZero","MetricName":"Heartbeat"},"Period":300,"Stat":"Maximum"},"ReturnData":true}]' \
  --start-time "$(date -u -d '1 hour ago' +%Y-%m-%dT%H:%M:%SZ)" \
  --end-time "$(date -u +%Y-%m-%dT%H:%M:%SZ)" --output json

# Check alarm states
aws cloudwatch describe-alarms --state-value ALARM --output table

# List all alarms
aws cloudwatch describe-alarms \
  --query 'MetricAlarms[*].[AlarmName,StateValue,MetricName]' --output table

# Invoke a Lambda function (e.g. test Pushover with a mock alarm)
aws lambda invoke --function-name <function-name> --payload file://payload.json /tmp/response.json

# List Lambda functions in the stack
aws lambda list-functions \
  --query 'Functions[?starts_with(FunctionName, `NepenthesCDKStack`)].FunctionName' --output table

# View recent Lambda logs
aws logs tail /aws/lambda/<function-name> --since 1h
```

### Invoking the Pushover Lambda for testing

The Pushover Lambda expects an SNS-wrapped CloudWatch alarm event. Example test payload:

```json
{
  "Records": [{
    "Sns": {
      "Subject": "ALARM: Test Notification",
      "Message": "{\"AlarmName\":\"Test Alarm\",\"NewStateValue\":\"ALARM\",\"OldStateValue\":\"OK\",\"NewStateReason\":\"Threshold Crossed: 1 out of 1 datapoints [99.0] was >= threshold (42.0).\",\"StateChangeTime\":\"2026-01-01T00:00:00.000+0000\",\"Trigger\":{\"MetricName\":\"Humidity\",\"Dimensions\":[{\"name\":\"Meter\",\"value\":\"N. Meter 1\"}],\"Threshold\":42.0,\"ComparisonOperator\":\"GreaterThanOrEqualToThreshold\",\"Statistic\":\"Average\",\"Period\":300,\"DatapointsToAlarm\":1,\"EvaluationPeriods\":1,\"TreatMissingData\":\"missing\"}}"
    }
  }]
}
```

**Warning**: The Pushover Lambda sends priority 2 (critical) notifications that repeat every 2 minutes until acknowledged (silent ones from 23:00 to 11:00 JST). Only invoke for genuine testing.

## CI/CD

GitHub Actions workflow (`.github/workflows/deploy.yml`):
1. **Test job**: Build + Jest CDK tests + pytest Lambda tests (both require 100% coverage)
2. **Build job**: `cdk synth`, which installs everything and has no access to AWS
3. **Deploy job**: installs only the CDK command (`deploy/package.json`, same version as the root one), signs in to AWS with OIDC, then `cdk diff` and `cdk deploy` of what the build job made

Triggers on push to `main` only. GitHub Actions logs require admin repo access to download via API.

## Coding Conventions

- CDK infrastructure in TypeScript (strict mode)
- Lambda functions in Python (3.15 runtime, ARM64 architecture)
- All Lambdas share a single code asset from the `lambda/` directory
- Use `logging` module (not `print()`) in Lambda code
- Dependencies bundled at deploy time (no Lambda layers) from `lambda/requirements.txt`, pinned with hashes. After changing `uv.lock`, run in `lambda/`: `uv export --frozen --no-dev --no-emit-project --no-annotate -o requirements.txt` (a test checks that they match)
- Every role gets the `NepenthesStackBoundary` permissions boundary. A new permission must be in it (`aws-infra`) before a role can use it
- cdk-nag (AWS Solutions) enforced — suppression requires explicit reason
- Commit messages: imperative mood, concise single-line summary of the change

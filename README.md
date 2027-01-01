# Nepenthes CDK

AWS CDK infrastructure with one job: noticing when the Raspberry Pi that runs the Nepenthes (tropical pitcher plant) terrarium goes silent. It turns the Pi's plug on, pages the owner if that doesn't help, and switches the heating and cooling off when the Pi can no longer switch them itself.

Readings, charts, settings and every other alert are in `nepenthes-server`, on the owner's Mac. This part stays in AWS because it has to work when the house's own machines don't.

## Architecture

1. The Pi ([sb-nepenthes-environment](https://github.com/MojamojaK/sb-nepenthes-environment)) publishes to the MQTT topic `log/nepenthes/nhome` every 2 minutes, with two flags:
   - `should_heartbeat`: every plug and at least one meter answer it.
   - `loop_alive`: its control loop has run for 5 minutes and Bluetooth works, so it can switch its plugs. Until the Pi sends this flag, `should_heartbeat` stands in for it.
2. Two IoT topic rules write 1 to the CloudWatch metrics `NHomeZero` / `Heartbeat` and `NHomeZero` / `LoopAlive` when the flag is true, and nothing otherwise. No Lambda is involved.
3. Three alarms look at them in 15-minute periods, where a period without the signal is bad:
   - **No LoopAlive for 1 period:** `nepenthes_pi_plug_on` turns the plug "N. Pi" on through the SwitchBot API. Nobody is told.
   - **No LoopAlive for 3 periods:** `nepenthes_safe_off` switches N. Peltier Upper, N. Peltier Lower, N. UV and N. Heater off, and emails which went off. The pump, fans and fogger are left alone.
   - **No heartbeat for 3 periods:** `nepenthes_pushover` pages the owner and `nepenthes_alarm_email_formatter` sends an email. Both say whether the Pi's loop is gone too. Recovery is emailed.
4. Pushover makes no sound from 23:00 to 11:00 Japan time. At 11:00 it rings if the page alarm started in that time and is still on.
5. Security notices from the Pi (logins, sudo, new code) go by email and Pushover through `NSecurityAlertRule`, and are kept for a year in the `NSecurityLog` log group.
6. Each function that fails sends an email through its own error alarm.

Shared Lambda modules: `alarm_formatter` (readable titles and bodies from alarm JSON) and `switchbot` (API client that finds device IDs by name).

## Prerequisites

- [Node.js](https://nodejs.org/) >= 20
- [uv](https://docs.astral.sh/uv/) (`brew install uv`)
- [AWS CDK CLI](https://docs.aws.amazon.com/cdk/v2/guide/cli.html) (`npm install -g aws-cdk`)
- AWS credentials configured (`aws configure` or environment variables)
- CDK bootstrap completed in your target account/region

## Setup

1. **Clone the repo**

   ```sh
   git clone https://github.com/MojamojaK/nepenthes-cdk.git
   cd nepenthes-cdk
   ```

2. **Install dependencies**

   ```sh
   npm install
   ```

3. **Set up secrets**

   Secrets are in AWS Systems Manager Parameter Store in `us-west-2`, never in this repo. Create them once in the
   console (Systems Manager > Parameter Store > Create parameter), pasting each value there:

   | Parameter | Type | Value |
   |---|---|---|
   | `/nepenthes/switchbot/token` | SecureString | SwitchBot token (SwitchBot app > Profile > Preferences > About > tap App Version 10 times > Developer Options) |
   | `/nepenthes/switchbot/secret` | SecureString | SwitchBot secret key (same screen) |
   | `/nepenthes/pushover/app-token` | SecureString | The Pushover application's API token |
   | `/nepenthes/pushover/user-key` | SecureString | The Pushover user key that gets the pages |
   | `/nepenthes/alarm-email` | String | Where alarm emails go |

   SecureString uses the default `aws/ssm` key. The Lambdas read the values when they run and keep each for
   10 minutes, so a changed value needs no deploy. The alarm email is read by CloudFormation at deploy.

4. **Bootstrap CDK** (first time only)

   CloudFormation deploys with the policy in `bootstrap/cdk-execution-policy.json` instead of CDK's default,
   `AdministratorAccess`, and every role in the stack has the permissions boundary in `bootstrap/stack-boundary.json`.
   Both are copies: the `aws-infra` repo manages the real ones, so change them there first. In a new account, create them, then bootstrap with it (the toolkit stack is `TestToolkitStack`, see `cdk.json`):

   ```sh
   aws iam create-policy --policy-name NepenthesCdkExecution \
     --policy-document file://bootstrap/cdk-execution-policy.json
   aws iam create-policy --policy-name NepenthesStackBoundary \
     --policy-document file://bootstrap/stack-boundary.json
   npx cdk bootstrap aws://<account-id>/us-west-2 --toolkit-stack-name TestToolkitStack \
     --cloudformation-execution-policies arn:aws:iam::<account-id>:policy/NepenthesCdkExecution
   ```

   A stack change that adds a new kind of resource needs its permissions added to that policy first, or the deploy fails.
   A role that needs a new permission needs it in the boundary too, or the function is refused when it runs.

## Build

```sh
npm run build
```

## Test

Both CDK and Python tests enforce 100% code coverage thresholds.

```sh
# CDK (TypeScript) tests with coverage
npm run test

# Lambda (Python) tests with coverage, the integration tests included
cd lambda && uv run pytest tests/ -v

# Only the integration tests (about a minute)
cd lambda && uv run pytest tests/integration --no-cov
```

The integration tests (`lambda/tests/integration`) run each function as AWS runs it: a process of its own, with the
environment, timeout and retries the stack's template gives it, chained the way the template wires the topics and
alarms. AWS is a local moto server, and SwitchBot and Pushover are local stand-ins. Every connection that leaves the
machine is refused, and a test proves that. What you would have received (emails, Pushover messages, SwitchBot
commands) is written to `lambda/tests/integration/last-run/`, which git ignores.

## Deploy

### Local deployment

```sh
# Preview changes
npx cdk diff

# Deploy
npx cdk deploy
```

### Automated deployment (CI)

Pushes to `main` trigger a GitHub Actions workflow that:

1. Checks out the code
2. Installs uv and npm dependencies
3. Builds the TypeScript
4. Runs CDK tests (Jest) with coverage
5. Runs Python tests (pytest) with coverage
6. Makes the template and the Lambda package (`cdk synth`), without access to AWS
7. In a separate job that installs only the CDK command, signs in to AWS via OIDC and runs `cdk diff` and `cdk deploy`

Tests must pass before deployment proceeds.

CI needs no secrets besides the deploy role: the values stay in Parameter Store.

#### GitHub secrets required

| Secret | Description |
|---|---|
| `AWS_ROLE_ARN` | IAM role ARN for OIDC authentication |

## Project Structure

```
.
├── bin/
│   └── nepenthes_cdk.ts          # CDK app entry point
├── lib/
│   ├── nepenthes_cdk-stack.ts    # Main stack (IoT rules, SNS, error alarms)
│   ├── lambda-functions.ts       # Lambda function definitions
│   ├── nepenthes-alarms.ts       # The alarms on the Pi's heartbeat and loop
│   └── constants.ts              # Environment variables and metric names
├── lambda/                       # Python Lambda function source code
│   ├── nepenthes_pushover.py
│   ├── nepenthes_alarm_email_formatter.py
│   ├── nepenthes_pi_plug_on.py
│   ├── nepenthes_safe_off.py      # Heating and cooling off when the Pi can't switch them
│   ├── loop_state.py              # Whether the Pi's loop is gone too, for the page
│   ├── quiet_hours.py
│   ├── secrets_store.py           # SSM parameters, cached for 10 minutes
│   ├── alarm_formatter.py         # Shared alarm formatting logic
│   ├── switchbot.py               # SwitchBot API client with dynamic device discovery
│   ├── tests/                     # Python unit tests (pytest); tests/integration: the functions chained, against stand-ins
│   └── pyproject.toml             # Python dev dependencies and coverage config (uv)
├── test/                         # CDK Jest tests
├── .github/workflows/deploy.yml  # CI/CD pipeline
├── cdk.json                      # CDK configuration
├── package.json
└── tsconfig.json
```

## Useful Commands

| Command | Description |
|---|---|
| `npm run build` | Compile TypeScript |
| `npm run watch` | Watch mode — recompile on changes |
| `npm run test` | Run CDK unit tests with coverage |
| `cd lambda && uv run pytest tests/ -v` | Run Python unit tests with coverage |
| `npx cdk synth` | Emit CloudFormation template |
| `npx cdk diff` | Compare deployed stack with local |
| `npx cdk deploy` | Deploy to AWS |

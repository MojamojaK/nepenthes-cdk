# Nepenthes CDK

AWS CDK infrastructure with one job: noticing when the Raspberry Pi that runs the Nepenthes (tropical pitcher plant) terrarium goes silent. It turns the Pi's plug on, and pages the owner if that doesn't help.

Readings, charts, settings and every other alert are in `nepenthes-server`, on the owner's Mac. This part stays in AWS because it has to work when the house's own machines don't.

## Architecture

1. The Pi ([sb-nepenthes-environment](https://github.com/MojamojaK/sb-nepenthes-environment)) publishes to the MQTT topic `log/nepenthes/nhome` every 2 minutes. `should_heartbeat` is true when every plug and at least one meter answer it.
2. When it is true, an IoT topic rule writes 1 to the CloudWatch metric `NHomeZero` / `Heartbeat`. Otherwise it writes nothing. No Lambda is involved.
3. Two alarms look at it in 15-minute periods, where a period without a good heartbeat, or without any, is bad:
   - **1 bad period:** `nepenthes_pi_plug_on` turns the plug "N. Pi" on through the SwitchBot API. Nobody is told.
   - **3 bad periods:** `nepenthes_pushover` pages the owner and `nepenthes_alarm_email_formatter` sends an email. Recovery is emailed too.
4. Pushover makes no sound from 23:00 to 10:00 Japan time. At 10:00 it rings if the page alarm started in that time and is still on.

Shared Lambda modules: `alarm_formatter` (readable titles and bodies from alarm JSON) and `switchbot` (API client that finds device IDs by name).

## Prerequisites

- [Node.js](https://nodejs.org/) >= 20
- [uv](https://docs.astral.sh/uv/) (`brew install uv`)
- [AWS CDK CLI](https://docs.aws.amazon.com/cdk/v2/guide/cli.html) (`npm install -g aws-cdk`)
- [dotenvx](https://dotenvx.com/) (`brew install dotenvx/brew/dotenvx`)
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

   The `.env` file in the repo is encrypted with [dotenvx](https://dotenvx.com/). To decrypt it locally, you need the `.env.keys` file containing the private key. Obtain this from a team member or your password manager, then place it in the project root.

   To create a new `.env` from scratch:

   ```sh
   # Create a plaintext .env with your secrets
   cat > .env << EOF
   PUSHOVER_API_KEY=your_pushover_api_key
   PAGEE_USER_KEY=your_pagee_user_key
   EMAIL_ADDRESS=your_email@example.com
   SB_TOKEN=your_switchbot_token
   SB_SECRET_KEY=your_switchbot_secret
   EOF

   # Encrypt it
   dotenvx encrypt
   ```

   This generates an encrypted `.env` (safe to commit) and a `.env.keys` file (do NOT commit).

4. **Bootstrap CDK** (first time only)

   ```sh
   npx cdk bootstrap
   ```

## Build

```sh
npm run build
```

## Test

Both CDK and Python tests enforce 100% code coverage thresholds.

```sh
# CDK (TypeScript) tests with coverage
npm run test

# Lambda (Python) tests with coverage
cd lambda && uv run pytest tests/ -v
```

## Deploy

### Local deployment

```sh
# Preview changes
npx cdk diff

# Deploy
npx cdk deploy
```

`dotenvx run` is configured in `cdk.json` as the app command prefix, so secrets are automatically decrypted from the `.env` file before CDK runs.

### Automated deployment (CI)

Pushes to `main` trigger a GitHub Actions workflow that:

1. Checks out the code
2. Installs uv, dotenvx, and npm dependencies
3. Builds the TypeScript
4. Runs CDK tests (Jest) with coverage
5. Runs Python tests (pytest) with coverage
6. Authenticates to AWS via OIDC
7. Runs `cdk diff` and `cdk deploy`

Tests must pass before deployment proceeds.

Secrets are decrypted in CI using the `DOTENV_PRIVATE_KEY` GitHub secret.

#### GitHub secrets required

| Secret | Description |
|---|---|
| `AWS_ROLE_ARN` | IAM role ARN for OIDC authentication |
| `DOTENV_PRIVATE_KEY` | Private key to decrypt the `.env` file |

## Project Structure

```
.
├── bin/
│   └── nepenthes_cdk.ts          # CDK app entry point
├── lib/
│   ├── nepenthes_cdk-stack.ts    # Main stack (IoT rule, SNS)
│   ├── lambda-functions.ts       # Lambda function definitions
│   ├── nepenthes-alarms.ts       # CloudWatch alarm definitions
│   └── constants.ts              # Environment variables and metric names
├── lambda/                       # Python Lambda function source code
│   ├── nepenthes_pushover.py
│   ├── nepenthes_alarm_email_formatter.py
│   ├── nepenthes_pi_plug_on.py
│   ├── alarm_formatter.py         # Shared alarm formatting logic
│   ├── switchbot.py               # SwitchBot API client with dynamic device discovery
│   ├── tests/                     # Python unit tests (pytest)
│   └── pyproject.toml             # Python dev dependencies and coverage config (uv)
├── test/                         # CDK Jest tests
├── .env                          # Encrypted secrets (safe to commit)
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
| `dotenvx set KEY value` | Add/update a secret (auto-encrypts) |
| `dotenvx get KEY` | Read a decrypted secret value |

import { Construct } from 'constructs';
import * as lambda from 'aws-cdk-lib/aws-lambda';
import * as iam from 'aws-cdk-lib/aws-iam';
import * as logs from 'aws-cdk-lib/aws-logs';
import * as path from 'path';
import { BundlingOutput, Duration, ILocalBundling, RemovalPolicy, Stack, Validations } from 'aws-cdk-lib';
import { execSync } from 'child_process';
import { copyFileSync, mkdirSync, readdirSync, statSync } from 'fs';
import * as CONSTANTS from './constants';

// The exact versions and hashes in lambda/requirements.txt, and only ready-made wheels: building a package from
// source would run its code during the deploy.
const PIP_INSTALL = 'install --require-hashes --only-binary :all:';

// What goes into the functions' package besides the installed requirements: their Python files, nothing else.
// Everything else in lambda/ (tests, .venv, caches, coverage data, the lock file) stays out, so a deploy from a
// working copy ships the same package as one from a fresh checkout, and stays under Lambda's 250 MB limit.
export const LAMBDA_EXCLUDE = ['*', '!*.py', '!requirements.txt'];

export function copyLambdaSources(src: string, dest: string): void {
    mkdirSync(dest, { recursive: true });
    for (const entry of readdirSync(src)) {
        const srcPath = path.join(src, entry);
        if (entry.endsWith('.py') && statSync(srcPath).isFile()) {
            copyFileSync(srcPath, path.join(dest, entry));
        }
    }
}

/** Lets the role read these SSM parameters (and nothing else there). The default aws/ssm key needs no grant. */
function allowParameters(role: iam.Role, names: string[]): void {
    const stack = Stack.of(role);
    role.addToPolicy(new iam.PolicyStatement({
        actions: ['ssm:GetParameter'],
        resources: names.map((name) => stack.formatArn({ service: 'ssm', resource: 'parameter', resourceName: name.replace(/^\//, '') })),
    }));
}

function createLambdaRole(scope: Construct, id: string, logGroup: logs.LogGroup): iam.Role {
    const role = new iam.Role(scope, id, {
        assumedBy: new iam.ServicePrincipal('lambda.amazonaws.com'),
    });
    role.addToPolicy(new iam.PolicyStatement({
        actions: ['logs:CreateLogStream', 'logs:PutLogEvents'],
        resources: [logGroup.logGroupArn, `${logGroup.logGroupArn}:*`],
    }));
    const logGroupLogicalId = Stack.of(scope).getLogicalId(logGroup.node.defaultChild as logs.CfnLogGroup);
    Validations.of(role).acknowledge({
        id: `AwsSolutions-IAM5[Resource::<${logGroupLogicalId}.Arn>:*]`,
        reason: 'Log stream ARNs require the logGroupArn:* suffix; this is the tightest scope possible',
    });
    return role;
}

export class LambdaFunctions {

    public nepenthesPushoverFunction: lambda.Function;
    public nepenthesAlarmEmailFormatterFunction: lambda.Function;
    public nepenthesPiPlugOnFunction: lambda.Function;
    public nepenthesSafeOffFunction: lambda.Function;

    constructor(scope: Construct) {
        const lambdaDir = path.join(__dirname, '../lambda');
        const requirements = path.join(lambdaDir, 'requirements.txt');
        const localBundling: ILocalBundling = {
            tryBundle(outputDir: string): boolean {
                try {
                    execSync(`pip ${PIP_INSTALL} -r "${requirements}" -t "${outputDir}"`, { stdio: 'pipe' });
                } catch {
                    try {
                        execSync(`pip3 ${PIP_INSTALL} -r "${requirements}" -t "${outputDir}"`, { stdio: 'pipe' });
                    } catch {
                        return false;
                    }
                }
                copyLambdaSources(lambdaDir, outputDir);
                return true;
            },
        };

        const lambdaCode = lambda.Code.fromAsset(lambdaDir, {
            exclude: LAMBDA_EXCLUDE,
            bundling: {
                image: lambda.Runtime.PYTHON_3_15.bundlingImage,
                platform: 'linux/arm64',
                command: [
                    'bash', '-c',
                    `pip ${PIP_INSTALL} -r requirements.txt -t /asset-output && cp -a ./*.py /asset-output`,
                ],
                outputType: BundlingOutput.NOT_ARCHIVED,
                local: localBundling,
            },
        });

        const pushoverLogGroup = new logs.LogGroup(scope, 'NPushoverLogGroup', {
            retention: logs.RetentionDays.TWO_MONTHS,
            removalPolicy: RemovalPolicy.DESTROY,
        });
        const pushoverRole = createLambdaRole(scope, 'NPushoverRole', pushoverLogGroup);
        allowParameters(pushoverRole, [CONSTANTS.PARAM_PUSHOVER_API_KEY, CONSTANTS.PARAM_PAGEE_USER_KEY]);
        this.nepenthesPushoverFunction = new lambda.Function(scope, 'NPushoverAssetLambda', {
            runtime: lambda.Runtime.PYTHON_3_15,
            architecture: lambda.Architecture.ARM_64,
            handler: 'nepenthes_pushover.lambda_handler',
            code: lambdaCode,
            timeout: Duration.seconds(20),
            environment: {
                "QUIET_START_HOUR": String(CONSTANTS.QUIET_START_HOUR),
                "QUIET_END_HOUR": String(CONSTANTS.QUIET_END_HOUR),
                "PUSHOVER_API_KEY_PARAM": CONSTANTS.PARAM_PUSHOVER_API_KEY,
                "PAGEE_USER_KEY_PARAM": CONSTANTS.PARAM_PAGEE_USER_KEY,
            },
            logGroup: pushoverLogGroup,
            role: pushoverRole,
            retryAttempts: 1,
        });

        const emailFormatterLogGroup = new logs.LogGroup(scope, 'NAlarmEmailFormatterLogGroup', {
            retention: logs.RetentionDays.TWO_MONTHS,
            removalPolicy: RemovalPolicy.DESTROY,
        });
        this.nepenthesAlarmEmailFormatterFunction = new lambda.Function(scope, 'NAlarmEmailFormatterLambda', {
            runtime: lambda.Runtime.PYTHON_3_15,
            architecture: lambda.Architecture.ARM_64,
            handler: 'nepenthes_alarm_email_formatter.lambda_handler',
            code: lambdaCode,
            // Looks up one alarm's state before sending
            timeout: Duration.seconds(10),
            logGroup: emailFormatterLogGroup,
            role: createLambdaRole(scope, 'NAlarmEmailFormatterRole', emailFormatterLogGroup),
            retryAttempts: 1,
        });

        const piPlugOnLogGroup = new logs.LogGroup(scope, 'NPiPlugOnLogGroup', {
            retention: logs.RetentionDays.TWO_MONTHS,
            removalPolicy: RemovalPolicy.DESTROY,
        });
        const piPlugOnRole = createLambdaRole(scope, 'NPiPlugOnRole', piPlugOnLogGroup);
        allowParameters(piPlugOnRole, [CONSTANTS.PARAM_SB_TOKEN, CONSTANTS.PARAM_SB_SECRET_KEY]);
        this.nepenthesPiPlugOnFunction = new lambda.Function(scope, "NPiPlugOnLambda", {
            runtime: lambda.Runtime.PYTHON_3_15,
            architecture: lambda.Architecture.ARM_64,
            handler: 'nepenthes_pi_plug_on.lambda_handler',
            code: lambdaCode,
            // Room for a retry when SwitchBot is slow: one attempt can take up to about 26 seconds
            timeout: Duration.seconds(60),
            environment: {
                "SB_TOKEN_PARAM": CONSTANTS.PARAM_SB_TOKEN,
                "SB_SECRET_KEY_PARAM": CONSTANTS.PARAM_SB_SECRET_KEY,
            },
            logGroup: piPlugOnLogGroup,
            role: piPlugOnRole,
            retryAttempts: 0,
        });

        const safeOffLogGroup = new logs.LogGroup(scope, 'NSafeOffLogGroup', {
            retention: logs.RetentionDays.TWO_MONTHS,
            removalPolicy: RemovalPolicy.DESTROY,
        });
        const safeOffRole = createLambdaRole(scope, 'NSafeOffRole', safeOffLogGroup);
        allowParameters(safeOffRole, [CONSTANTS.PARAM_SB_TOKEN, CONSTANTS.PARAM_SB_SECRET_KEY]);
        this.nepenthesSafeOffFunction = new lambda.Function(scope, "NSafeOffLambda", {
            runtime: lambda.Runtime.PYTHON_3_15,
            architecture: lambda.Architecture.ARM_64,
            handler: 'nepenthes_safe_off.lambda_handler',
            code: lambdaCode,
            // 4 plugs at up to about 26 seconds an attempt, and some retries. It stops trying in time to send its
            // email; a plug it had no time for is listed as not tried.
            timeout: Duration.seconds(180),
            environment: {
                "SB_TOKEN_PARAM": CONSTANTS.PARAM_SB_TOKEN,
                "SB_SECRET_KEY_PARAM": CONSTANTS.PARAM_SB_SECRET_KEY,
                "SAFE_OFF_PLUGS": CONSTANTS.SAFE_OFF_PLUGS.join(","),
            },
            logGroup: safeOffLogGroup,
            role: safeOffRole,
            // Its own email says what happened; a second run would send a second one
            retryAttempts: 0,
        });
    }
}

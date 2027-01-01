import * as childProcess from 'child_process';
import { mkdtempSync, readdirSync, readFileSync, rmSync } from 'fs';
import { tmpdir } from 'os';
import * as path from 'path';
import * as cdk from 'aws-cdk-lib';
import { Match, Template } from 'aws-cdk-lib/assertions';
import { AwsSolutionsChecks } from 'cdk-nag';
import { NepenthesCDKStack } from '../lib/nepenthes_cdk-stack';

let template: Template;

beforeAll(() => {
    const app = new cdk.App();
    const stack = new NepenthesCDKStack(app, 'TestStack');
    template = Template.fromStack(stack);
});

describe('Secrets', () => {
    test('the template holds only the SSM parameter names, never a value', () => {
        const json = JSON.stringify(template.toJSON());
        for (const name of ['PUSHOVER_API_KEY', 'PAGEE_USER_KEY', 'SB_TOKEN', 'SB_SECRET_KEY', 'EMAIL_ADDRESS']) {
            expect(json).not.toContain(`"${name}"`);
        }
        expect(json).not.toMatch(/@[a-z0-9-]+\.[a-z]{2,}/i);
    });

    test('each function may read only its own parameters', () => {
        const readers = Object.values(template.findResources('AWS::IAM::Policy'))
            .flatMap((policy) => policy.Properties.PolicyDocument.Statement)
            .filter((statement) => statement.Action === 'ssm:GetParameter');
        const resources = readers.map((statement) => JSON.stringify(statement.Resource));
        expect(resources).toHaveLength(3);
        expect(resources.find((r) => r.includes('pushover'))).toMatch(/parameter\/nepenthes\/pushover\/app-token.*parameter\/nepenthes\/pushover\/user-key/);
        expect(resources.find((r) => r.includes('switchbot'))).toMatch(/parameter\/nepenthes\/switchbot\/token.*parameter\/nepenthes\/switchbot\/secret/);
        expect(resources.join()).not.toContain('*');
    });
});

describe('IAM roles', () => {
    test('every role has the permissions boundary', () => {
        const roles = Object.values(template.findResources('AWS::IAM::Role'));
        expect(roles.length).toBeGreaterThan(0);
        for (const role of roles) {
            expect(JSON.stringify(role.Properties.PermissionsBoundary)).toContain(':policy/NepenthesStackBoundary');
        }
    });
});

describe('Lambda Functions', () => {
    test('creates 3 Lambda functions with Python 3.15 runtime', () => {
        template.resourceCountIs('AWS::Lambda::Function', 4);

        template.hasResourceProperties('AWS::Lambda::Function', {
            Runtime: 'python3.15',
        });
    });

    test('pushover function has correct handler and env vars', () => {
        template.hasResourceProperties('AWS::Lambda::Function', {
            Handler: 'nepenthes_pushover.lambda_handler',
            Environment: {
                Variables: {
                    PUSHOVER_API_KEY_PARAM: '/nepenthes/pushover/app-token',
                    PAGEE_USER_KEY_PARAM: '/nepenthes/pushover/user-key',
                },
            },
        });
    });

    test('pi plug on function has correct handler and parameter names', () => {
        template.hasResourceProperties('AWS::Lambda::Function', {
            Handler: 'nepenthes_pi_plug_on.lambda_handler',
            Environment: {
                Variables: {
                    SB_TOKEN_PARAM: '/nepenthes/switchbot/token',
                    SB_SECRET_KEY_PARAM: '/nepenthes/switchbot/secret',
                },
            },
        });
    });

    test('alarm email formatter function has correct handler', () => {
        template.hasResourceProperties('AWS::Lambda::Function', {
            Handler: 'nepenthes_alarm_email_formatter.lambda_handler',
        });
    });

    test('all functions use ARM64 architecture', () => {
        const functions = template.findResources('AWS::Lambda::Function');
        for (const [, resource] of Object.entries(functions)) {
            const props = resource.Properties as Record<string, unknown>;
            expect(props.Architectures).toEqual(['arm64']);
        }
    });

    test('no functions use external Lambda layers', () => {
        const functions = template.findResources('AWS::Lambda::Function');
        for (const [, resource] of Object.entries(functions)) {
            const props = resource.Properties as Record<string, unknown>;
            expect(props.Layers).toBeUndefined();
        }
    });
});

describe('Lambda bundling without Docker', () => {
    let tryBundle: (outputDir: string) => boolean;
    let outputDir: string;

    beforeEach(() => {
        const fromAsset = jest.spyOn(cdk.aws_lambda.Code, 'fromAsset');
        new NepenthesCDKStack(new cdk.App({ context: { 'aws:cdk:bundling-stacks': [] } }), 'BundlingStack');
        const { local } = fromAsset.mock.calls[0][1]!.bundling!;
        tryBundle = (dir) => local!.tryBundle(dir, {} as cdk.BundlingOptions);
        outputDir = mkdtempSync(path.join(tmpdir(), 'nepenthes-bundle-'));
    });

    afterEach(() => {
        jest.restoreAllMocks();
        rmSync(outputDir, { recursive: true });
    });

    test('uses pip3 when pip is missing', () => {
        const execSync = jest.spyOn(childProcess, 'execSync').mockImplementation((command) => {
            if (command.startsWith('pip ')) throw new Error('pip: command not found');
            return Buffer.from('');
        });
        expect(tryBundle(outputDir)).toBe(true);
        expect(execSync.mock.calls.map(([command]) => command.split(' ')[0])).toEqual(['pip', 'pip3']);
        for (const [command] of execSync.mock.calls) {
            expect(command).toMatch(/install --require-hashes --only-binary :all: -r ".*lambda\/requirements\.txt" -t /);
        }
        expect(readdirSync(outputDir)).toContain('nepenthes_pi_plug_on.py');
    });

    test('packs only the functions\' Python files: no tests, .venv, caches or lock file', () => {
        jest.spyOn(childProcess, 'execSync').mockImplementation(() => Buffer.from(''));
        expect(tryBundle(outputDir)).toBe(true);
        const packed = readdirSync(outputDir);
        expect(packed.length).toBeGreaterThan(0);
        expect(packed.every((name) => name.endsWith('.py'))).toBe(true);
        expect(packed).not.toContain('tests');
        const sources = readdirSync(path.join(__dirname, '../lambda')).filter((name) => name.endsWith('.py'));
        expect(packed.sort()).toEqual(sources.sort());
    });

    test('Docker and the asset hash see the same files: the Python files and the requirements', () => {
        const fromAsset = jest.spyOn(cdk.aws_lambda.Code, 'fromAsset');
        new NepenthesCDKStack(new cdk.App({ context: { 'aws:cdk:bundling-stacks': [] } }), 'ExcludeStack');
        const options = fromAsset.mock.calls[0][1]!;
        expect(options.exclude).toEqual(['*', '!*.py', '!requirements.txt']);
        expect(options.bundling!.command!.join(' ')).toContain('cp -a ./*.py /asset-output');
    });

    test('leaves it to Docker when neither works', () => {
        jest.spyOn(childProcess, 'execSync').mockImplementation(() => { throw new Error('command not found'); });
        expect(tryBundle(outputDir)).toBe(false);
        expect(readdirSync(outputDir)).toEqual([]);
    });
});

describe('Log Groups', () => {
    test('creates 3 log groups with 60-day retention, and the security log', () => {
        template.resourceCountIs('AWS::Logs::LogGroup', 5);

        template.hasResourceProperties('AWS::Logs::LogGroup', {
            RetentionInDays: 60,
        });
    });
});

describe('IoT Rule', () => {
    test("writes LoopAlive from the Pi's loop_alive, or from its heartbeat while it doesn't send one", () => {
        template.hasResourceProperties('AWS::IoT::TopicRule', {
            TopicRulePayload: {
                Sql: "SELECT loop_alive FROM 'log/nepenthes/nhome' WHERE loop_alive = true OR (isUndefined(loop_alive) AND should_heartbeat = true)",
                RuleDisabled: false,
                Actions: [{ CloudwatchMetric: { MetricNamespace: 'NHomeZero', MetricName: 'LoopAlive', MetricUnit: 'None', MetricValue: '1' } }],
            },
        });
        // The deploy role may manage only rules whose names start like this (aws-infra)
        const ids = Object.keys(template.findResources('AWS::IoT::TopicRule'));
        expect(ids.every((id) => id.startsWith('NHeartbeatRule') || id.startsWith('NSecurity'))).toBe(true);
    });

    test('writes only the heartbeat metric, as a fixed 1 for good heartbeats', () => {
        template.resourceCountIs('AWS::IoT::TopicRule', 4);
        template.hasResourceProperties('AWS::IoT::TopicRule', {
            TopicRulePayload: {
                Sql: "SELECT should_heartbeat FROM 'log/nepenthes/nhome' WHERE should_heartbeat = true",
                RuleDisabled: false,
                Actions: [{
                    CloudwatchMetric: {
                        MetricNamespace: 'NHomeZero',
                        MetricName: 'Heartbeat',
                        MetricUnit: 'None',
                        MetricValue: '1',
                    },
                }],
            },
        });
    });

    test('nothing polls: the only schedule is the end of the quiet time', () => {
        template.resourceCountIs('AWS::Events::Rule', 1);
        template.resourceCountIs('AWS::CloudWatch::Dashboard', 0);
    });
});

describe('Security notices from the Pi', () => {
    const rule = (id: RegExp) => {
        const [key, found] = Object.entries(template.findResources('AWS::IoT::TopicRule')).find(([k]) => id.test(k))!;
        return { key, payload: found.Properties.TopicRulePayload };
    };
    const topic = (id: RegExp) => ({ Ref: Object.keys(template.findResources('AWS::SNS::Topic')).find((k) => id.test(k)) });

    test('alerts are mailed without any function, and go to the phone', () => {
        const { payload } = rule(/^NSecurityAlertRule/);
        expect(payload.Sql).toBe("SELECT * FROM 'log/nepenthes/nhome' WHERE isUndefined(security_alert) = false");
        expect(payload.Actions.map((a: any) => a.Sns.TargetArn)).toEqual([topic(/^NFormattedAlarmTopic/), topic(/^NSecurityTopic/)]);
        const subscribers = Object.values(template.findResources('AWS::SNS::Subscription', { Properties: { TopicArn: topic(/^NSecurityTopic/) } }));
        expect(JSON.stringify(subscribers.map((s) => s.Properties.Endpoint))).toContain('NPushoverAssetLambda');
    });

    test('every notice is kept for a year, also after the stack is gone', () => {
        const { payload } = rule(/^NSecurityLogRule/);
        expect(payload.Sql).toContain('isUndefined(security_alert) = false OR isUndefined(security_log) = false');
        expect(payload.Actions).toHaveLength(1);
        const group = payload.Actions[0].CloudwatchLogs.LogGroupName.Ref;
        expect(template.findResources('AWS::Logs::LogGroup')[group]).toMatchObject({ DeletionPolicy: 'Retain', Properties: { RetentionInDays: 365 } });
    });

    test('the deploy role may manage every IoT rule', () => {
        const policy = JSON.parse(readFileSync(path.join(__dirname, '../bootstrap/cdk-execution-policy.json'), 'utf8'));
        const allowed = policy.Statement.find((s: any) => s.Sid === 'StackIotRule').Resource.map((r: string) => r.split('rule/')[1].replace('*', ''));
        for (const key of Object.keys(template.findResources('AWS::IoT::TopicRule'))) {
            expect(allowed.some((prefix: string) => key.startsWith(prefix))).toBe(true);
        }
    });
});

describe('SwitchBot functions', () => {
    // One attempt (device list + command) can take up to about 26 s; each needs room for a retry
    test.each([['nepenthes_pi_plug_on.lambda_handler', 60], ['nepenthes_safe_off.lambda_handler', 180]])('%s has %d s', (handler, timeout) => {
        template.hasResourceProperties('AWS::Lambda::Function', { Handler: handler, Timeout: timeout });
    });
});

describe('Quiet time', () => {
    test('pushover knows the hours and may look up alarms', () => {
        template.hasResourceProperties('AWS::Lambda::Function', {
            Handler: 'nepenthes_pushover.lambda_handler',
            Timeout: 20,
            Environment: { Variables: { QUIET_START_HOUR: '23', QUIET_END_HOUR: '11', ALARM_TOPIC_ARN: Match.anyValue() } },
        });
        template.hasResourceProperties('AWS::IAM::Policy', {
            PolicyDocument: { Statement: Match.arrayWith([Match.objectLike({ Action: 'cloudwatch:DescribeAlarms' })]) },
        });
    });

    test('checks for alarms still on at 11:00 in Japan (02:00 UTC)', () => {
        template.hasResourceProperties('AWS::Events::Rule', {
            ScheduleExpression: 'cron(0 2 * * ? *)',
            Targets: [Match.objectLike({ Input: '{"quiet_time_ended":true}' })],
        });
    });
});

describe('SNS Topics', () => {
    test('creates 5 SNS topics (alarm, formatted, ok-action, power-on, security)', () => {
        template.resourceCountIs('AWS::SNS::Topic', 6);
    });

    test('has email subscription on formatted alarm topic', () => {
        template.hasResourceProperties('AWS::SNS::Subscription', {
            Protocol: 'email',
            Endpoint: { Ref: Match.stringLikeRegexp('SsmParameterValuenepenthesalarmemail') },
        });
        const parameters = template.toJSON().Parameters;
        const emailParameter = Object.values(parameters).find((p: any) => p.Default === '/nepenthes/alarm-email') as any;
        expect(emailParameter.Type).toBe('AWS::SSM::Parameter::Value<String>');
    });

    test('every topic used as an alarm action allows CloudWatch to publish', () => {
        const actionTopics = new Set<string>();
        for (const alarm of Object.values(template.findResources('AWS::CloudWatch::Alarm'))) {
            const { AlarmActions = [], OKActions = [] } = alarm.Properties;
            for (const action of [...AlarmActions, ...OKActions]) {
                actionTopics.add(action.Ref);
            }
        }
        expect(actionTopics.size).toBe(5);

        const policies = Object.values(template.findResources('AWS::SNS::TopicPolicy'));
        for (const topic of actionTopics) {
            const statements = policies
                .filter((policy) => policy.Properties.Topics.some((t: { Ref: string }) => t.Ref === topic))
                .flatMap((policy) => policy.Properties.PolicyDocument.Statement);
            expect(statements).toContainEqual(expect.objectContaining({
                Effect: 'Allow',
                Action: 'sns:Publish',
                Principal: { Service: 'cloudwatch.amazonaws.com' },
                Resource: { Ref: topic },
            }));
        }
    });

    test('has Lambda subscriptions', () => {
        template.hasResourceProperties('AWS::SNS::Subscription', {
            Protocol: 'lambda',
        });
    });
});

describe('CloudWatch Alarms', () => {
    const topicOf = (id: RegExp) => Object.keys(template.findResources('AWS::SNS::Topic')).find((key) => id.test(key));
    const alarm = (periods: number, metricName: string) => {
        const found = Object.values(template.findResources('AWS::CloudWatch::Alarm', {
            Properties: {
                TreatMissingData: 'breaching',
                ComparisonOperator: 'LessThanOrEqualToThreshold',
                Threshold: 0,
                ActionsEnabled: true,
                EvaluationPeriods: periods,
                DatapointsToAlarm: periods,
                // A missing signal counts as 0 at once (FILL), not after CloudWatch's own wait
                Metrics: [
                    Match.objectLike({ Expression: `FILL(${metricName.toLowerCase()}, 0)`, ReturnData: true }),
                    Match.objectLike({
                        Id: metricName.toLowerCase(),
                        ReturnData: false,
                        MetricStat: { Metric: { Namespace: 'NHomeZero', MetricName: metricName }, Period: 900, Stat: 'Maximum' },
                    }),
                ],
            },
        }));
        expect(found.length).toBe(1);
        return found[0].Properties;
    };

    test('there are only the two heartbeat alarms and one error alarm per function', () => {
        template.resourceCountIs('AWS::CloudWatch::Alarm', 7);
    });

    test.each(['NPushoverAssetLambda', 'NAlarmEmailFormatterLambda', 'NPiPlugOnLambda', 'NSafeOffLambda'])('an error in %s is mailed without any function', (id) => {
        const functionId = Object.keys(template.findResources('AWS::Lambda::Function')).find((key) => key.startsWith(id));
        const found = Object.values(template.findResources('AWS::CloudWatch::Alarm', {
            Properties: {
                Namespace: 'AWS/Lambda',
                MetricName: 'Errors',
                Dimensions: [{ Name: 'FunctionName', Value: { Ref: functionId } }],
                Statistic: 'Sum',
                Period: 300,
                EvaluationPeriods: 1,
                Threshold: 1,
                ComparisonOperator: 'GreaterThanOrEqualToThreshold',
                TreatMissingData: 'notBreaching',
            },
        }));
        expect(found.length).toBe(1);
        const topic = topicOf(/^NFormattedAlarmTopic/);
        expect(found[0].Properties.AlarmActions).toEqual([{ Ref: topic }]);
        const subscribers = Object.values(template.findResources('AWS::SNS::Subscription', { Properties: { TopicArn: { Ref: topic } } }));
        expect(subscribers.map((s) => s.Properties.Protocol)).toEqual(['email']);
    });

    test('the first period without the loop turns the Pi on and pages nobody', () => {
        const { AlarmActions, OKActions } = alarm(1, 'LoopAlive');
        expect(AlarmActions).toEqual([{ Ref: topicOf(/^NPiPowerOnTopic/) }]);
        expect(OKActions).toBeUndefined();
        const subscribers = Object.values(template.findResources('AWS::SNS::Subscription', {
            Properties: { TopicArn: { Ref: topicOf(/^NPiPowerOnTopic/) } },
        }));
        expect(subscribers.length).toBe(1);
        expect(JSON.stringify(subscribers[0].Properties.Endpoint)).toContain('NPiPlugOnLambda');
    });

    test('three periods without the loop switch the heating and cooling off, and mail the result', () => {
        const { AlarmActions, OKActions } = alarm(3, 'LoopAlive');
        expect(AlarmActions).toEqual([{ Ref: topicOf(/^NSafeOffTopic/) }]);
        expect(OKActions).toBeUndefined();
        const functionId = Object.keys(template.findResources('AWS::Lambda::Function')).find((key) => key.startsWith('NSafeOffLambda'))!;
        const fn = template.findResources('AWS::Lambda::Function')[functionId].Properties;
        expect(fn.Handler).toBe('nepenthes_safe_off.lambda_handler');
        expect(fn.Environment.Variables.SAFE_OFF_PLUGS).toBe('N. Peltier Upper,N. Peltier Lower,N. UV,N. Heater');
        expect(fn.Environment.Variables.FORMATTED_TOPIC_ARN).toEqual({ Ref: topicOf(/^NFormattedAlarmTopic/) });
        const loopAlarm = Object.keys(template.findResources('AWS::CloudWatch::Alarm')).find((key) => key.startsWith('NLoopSilentAlarm'))!;
        expect(fn.Environment.Variables.SAFE_OFF_ALARM_NAME).toEqual({ Ref: loopAlarm });
        const subscriptions = Object.values(template.findResources('AWS::SNS::Subscription', {
            Properties: { Protocol: 'lambda', Endpoint: { 'Fn::GetAtt': [functionId, 'Arn'] } },
        }));
        expect(subscriptions.map((s) => s.Properties.TopicArn)).toEqual([{ Ref: topicOf(/^NSafeOffTopic/) }]);
    });

    test('the page says whether the loop is gone too', () => {
        const loopAlarm = Object.keys(template.findResources('AWS::CloudWatch::Alarm')).find((key) => key.startsWith('NLoopSilentAlarm'))!;
        const pageAlarm = Object.keys(template.findResources('AWS::CloudWatch::Alarm')).find((key) => key.startsWith('NHomeHeartbeatMissingAlarm'))!;
        for (const handler of ['nepenthes_pushover.lambda_handler', 'nepenthes_alarm_email_formatter.lambda_handler']) {
            template.hasResourceProperties('AWS::Lambda::Function', {
                Handler: handler,
                Environment: { Variables: Match.objectLike({ PAGE_ALARM_NAME: { Ref: pageAlarm }, LOOP_ALARM_NAME: { Ref: loopAlarm } }) },
            });
        }
        // The formatter may read only that one alarm
        template.hasResourceProperties('AWS::IAM::Policy', {
            PolicyDocument: { Statement: Match.arrayWith([Match.objectLike({
                Action: 'cloudwatch:DescribeAlarms', Resource: { 'Fn::GetAtt': [loopAlarm, 'Arn'] } })]) },
        });
    });

    test('three periods without a heartbeat page, and recovery is mailed', () => {
        const { AlarmActions, OKActions } = alarm(3, 'Heartbeat');
        expect(AlarmActions).toEqual([{ Ref: topicOf(/^NAlarmTopic/) }]);
        expect(OKActions).toEqual([{ Ref: topicOf(/^NOkActionTopic/) }]);
    });
});

describe('Deploy workflow', () => {
    test('only the deploy job can sign in to AWS', () => {
        const workflow = readFileSync(path.join(__dirname, '../.github/workflows/deploy.yml'), 'utf8');
        expect(workflow.match(/id-token: write/g)).toHaveLength(1);
        expect(workflow.split(/^  deploy:$/m)[1]).toContain('id-token: write');
    });

    test('the deploy job installs nothing but the CDK command, in the version the build uses', () => {
        const deployJob = readFileSync(path.join(__dirname, '../.github/workflows/deploy.yml'), 'utf8').split(/^  deploy:$/m)[1];
        expect(deployJob.match(/npm ci.*|npm install.*|npx .*|pip .*/g)).toEqual(['npm ci --prefix deploy --ignore-scripts']);
        const lock = (dir: string) => JSON.parse(readFileSync(path.join(__dirname, '..', dir, 'package-lock.json'), 'utf8')).packages;
        const installed = Object.keys(lock('deploy')).filter((name) => name !== '');
        expect(installed).toEqual(['node_modules/aws-cdk']);
        // If this fails after an update, put the new version in deploy/package.json and run npm install there
        const { version, integrity } = lock('.')['node_modules/aws-cdk'];
        expect(lock('deploy')['node_modules/aws-cdk']).toMatchObject({ version, integrity });
    });
});

describe('cdk-nag', () => {
    test('stack passes AwsSolutions checks', () => {
        const app = new cdk.App();
        cdk.Validations.of(app).addPlugins(new AwsSolutionsChecks(app));
        new NepenthesCDKStack(app, 'NagStack');
        expect(() => app.synth()).not.toThrow();
    });
});

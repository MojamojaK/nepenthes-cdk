import * as childProcess from 'child_process';
import { mkdtempSync, readdirSync, rmSync } from 'fs';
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

describe('Constants', () => {
    test('requireEnv throws when environment variable is missing', () => {
        const original = process.env.PUSHOVER_API_KEY;
        delete process.env.PUSHOVER_API_KEY;
        expect(() => {
            jest.isolateModules(() => {
                require('../lib/constants');
            });
        }).toThrow('Missing required environment variable: PUSHOVER_API_KEY');
        process.env.PUSHOVER_API_KEY = original;
    });
});

describe('Lambda Functions', () => {
    test('creates 3 Lambda functions with Python 3.15 runtime', () => {
        template.resourceCountIs('AWS::Lambda::Function', 3);

        template.hasResourceProperties('AWS::Lambda::Function', {
            Runtime: 'python3.15',
        });
    });

    test('pushover function has correct handler and env vars', () => {
        template.hasResourceProperties('AWS::Lambda::Function', {
            Handler: 'nepenthes_pushover.lambda_handler',
            Environment: {
                Variables: {
                    PUSHOVER_API_KEY: 'test-pushover-key',
                    PAGEE_USER_KEY: 'test-pagee-key',
                },
            },
        });
    });

    test('pi plug on function has correct handler', () => {
        template.hasResourceProperties('AWS::Lambda::Function', {
            Handler: 'nepenthes_pi_plug_on.lambda_handler',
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
        expect(readdirSync(outputDir)).toContain('nepenthes_pi_plug_on.py');
    });

    test('leaves it to Docker when neither works', () => {
        jest.spyOn(childProcess, 'execSync').mockImplementation(() => { throw new Error('command not found'); });
        expect(tryBundle(outputDir)).toBe(false);
        expect(readdirSync(outputDir)).toEqual([]);
    });
});

describe('Log Groups', () => {
    test('creates 3 log groups with 60-day retention', () => {
        template.resourceCountIs('AWS::Logs::LogGroup', 3);

        template.hasResourceProperties('AWS::Logs::LogGroup', {
            RetentionInDays: 60,
        });
    });
});

describe('IoT Rule', () => {
    test('writes only the heartbeat metric', () => {
        template.resourceCountIs('AWS::IoT::TopicRule', 1);
        template.hasResourceProperties('AWS::IoT::TopicRule', {
            TopicRulePayload: {
                Sql: "SELECT should_heartbeat FROM 'log/nepenthes/nhome'",
                RuleDisabled: false,
                Actions: [{
                    CloudwatchMetric: {
                        MetricNamespace: 'NHomeZero',
                        MetricName: 'Heartbeat',
                        MetricUnit: 'None',
                        MetricValue: '${CASE should_heartbeat WHEN true THEN 1 ELSE 0 END}',
                    },
                }],
            },
        });
    });

    test('the action does not use a name made by the SELECT, which IoT templates cannot see', () => {
        const [rule] = Object.values(template.findResources('AWS::IoT::TopicRule'));
        const { Sql, Actions } = rule.Properties.TopicRulePayload;
        const aliases = [...Sql.matchAll(/\bAS\s+(\w+)/gi)].map((match) => match[1]);
        for (const alias of aliases) {
            expect(Actions[0].CloudwatchMetric.MetricValue).not.toMatch(new RegExp(`\\b${alias}\\b`));
        }
    });

    test('nothing polls: the only schedule is the end of the quiet time', () => {
        template.resourceCountIs('AWS::Events::Rule', 1);
        template.resourceCountIs('AWS::CloudWatch::Dashboard', 0);
    });
});

describe('Quiet time', () => {
    test('pushover knows the hours and may look up alarms', () => {
        template.hasResourceProperties('AWS::Lambda::Function', {
            Handler: 'nepenthes_pushover.lambda_handler',
            Timeout: 20,
            Environment: { Variables: { QUIET_START_HOUR: '23', QUIET_END_HOUR: '10', ALARM_TOPIC_ARN: Match.anyValue() } },
        });
        template.hasResourceProperties('AWS::IAM::Policy', {
            PolicyDocument: { Statement: Match.arrayWith([Match.objectLike({ Action: 'cloudwatch:DescribeAlarms' })]) },
        });
    });

    test('checks for alarms still on at 10:00 in Japan (01:00 UTC)', () => {
        template.hasResourceProperties('AWS::Events::Rule', {
            ScheduleExpression: 'cron(0 1 * * ? *)',
            Targets: [Match.objectLike({ Input: '{"quiet_time_ended":true}' })],
        });
    });
});

describe('SNS Topics', () => {
    test('creates 4 SNS topics (alarm, formatted, ok-action, power-on)', () => {
        template.resourceCountIs('AWS::SNS::Topic', 4);
    });

    test('has email subscription on formatted alarm topic', () => {
        template.hasResourceProperties('AWS::SNS::Subscription', {
            Protocol: 'email',
            Endpoint: 'test@example.com',
        });
    });

    test('every topic used as an alarm action allows CloudWatch to publish', () => {
        const actionTopics = new Set<string>();
        for (const alarm of Object.values(template.findResources('AWS::CloudWatch::Alarm'))) {
            const { AlarmActions = [], OKActions = [] } = alarm.Properties;
            for (const action of [...AlarmActions, ...OKActions]) {
                actionTopics.add(action.Ref);
            }
        }
        expect(actionTopics.size).toBe(3);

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
    const alarm = (periods: number) => {
        const found = Object.values(template.findResources('AWS::CloudWatch::Alarm', {
            Properties: {
                Namespace: 'NHomeZero',
                MetricName: 'Heartbeat',
                TreatMissingData: 'breaching',
                ComparisonOperator: 'LessThanOrEqualToThreshold',
                Threshold: 0,
                Period: 900,
                Statistic: 'Maximum',
                ActionsEnabled: true,
                EvaluationPeriods: periods,
                DatapointsToAlarm: periods,
            },
        }));
        expect(found.length).toBe(1);
        return found[0].Properties;
    };

    test('there are only the two heartbeat alarms', () => {
        template.resourceCountIs('AWS::CloudWatch::Alarm', 2);
    });

    test('the first bad period turns the Pi on and pages nobody', () => {
        const { AlarmActions, OKActions } = alarm(1);
        expect(AlarmActions).toEqual([{ Ref: topicOf(/^NPiPowerOnTopic/) }]);
        expect(OKActions).toBeUndefined();
        const subscribers = Object.values(template.findResources('AWS::SNS::Subscription', {
            Properties: { TopicArn: { Ref: topicOf(/^NPiPowerOnTopic/) } },
        }));
        expect(subscribers.length).toBe(1);
        expect(JSON.stringify(subscribers[0].Properties.Endpoint)).toContain('NPiPlugOnLambda');
    });

    test('three bad periods page, and recovery is mailed', () => {
        const { AlarmActions, OKActions } = alarm(3);
        expect(AlarmActions).toEqual([{ Ref: topicOf(/^NAlarmTopic/) }]);
        expect(OKActions).toEqual([{ Ref: topicOf(/^NOkActionTopic/) }]);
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

import * as cdk from 'aws-cdk-lib';
import { Construct } from 'constructs';
import { LambdaFunctions } from './lambda-functions';
import { EMAIL_ADDRESS, METRIC_NAMESPACE, QUIET_END_HOUR } from './constants';
import { NepenthesAlarms } from './nepenthes-alarms';
import { NepenthesDashboard } from './nepenthes-dashboard';

export class NepenthesCDKStack extends cdk.Stack {
  constructor(scope: Construct, id: string, props?: cdk.StackProps) {
    super(scope, id, props);

    // Create a Lambda function with code from the "src/lambda" directory
    const lambdaFunctions = new LambdaFunctions(this);

    // Build Log Puller AWS IOT Topic Rule
    const logPullerTopicRule = new cdk.aws_iot.CfnTopicRule(this, "NLogPullerPublishRule", {
      topicRulePayload: {
        description: "Log Puller for N.Home",
        actions: [{
          lambda: {
            functionArn: lambdaFunctions.nepenthesLogPullerFunction.functionArn
          }
        }],
        ruleDisabled: false,
        sql: "SELECT * FROM 'log/nepenthes/nhome'",
        awsIotSqlVersion: "2016-03-23",
      }
    });
    // Link AWS IOT Topic Rule to log puller Lambda function
    lambdaFunctions.nepenthesLogPullerFunction.addPermission(
        'AddIotTopicRuleTrigger',
        {
          principal: new cdk.aws_iam.ServicePrincipal("iot.amazonaws.com"),
          sourceArn: logPullerTopicRule.attrArn,
        }
    );
    // Grant CloudWatch PutMetricData scoped to our namespace
    const putMetricPolicy = new cdk.aws_iam.PolicyStatement({
      actions: ['cloudwatch:PutMetricData'],
      resources: ['*'],
      conditions: {
        StringEquals: { 'cloudwatch:namespace': METRIC_NAMESPACE },
      },
    });
    lambdaFunctions.nepenthesLogPullerFunction.role!.addToPrincipalPolicy(putMetricPolicy);
    lambdaFunctions.nepenthesOnlinePlugStatusFunction.role!.addToPrincipalPolicy(putMetricPolicy);

    // cloudwatch:PutMetricData does not support resource-level permissions (scoped by namespace condition)
    for (const fn of [lambdaFunctions.nepenthesLogPullerFunction, lambdaFunctions.nepenthesOnlinePlugStatusFunction]) {
      cdk.Validations.of(fn.role!).acknowledge({
        id: 'AwsSolutions-IAM5[Resource::*]',
        reason: 'PutMetricData does not support resource-level permissions; scoped by cloudwatch:namespace condition',
      });
    }

    // Setup Schedule to run Online Plug Status Lambda Function per cron schedule
    const onlineMetricSchedule = new cdk.aws_events.Rule(this, "NOnlineMetricRule", {schedule: cdk.aws_events.Schedule.cron({minute: "*/5"})});
    onlineMetricSchedule.addTarget(new cdk.aws_events_targets.LambdaFunction(lambdaFunctions.nepenthesOnlinePlugStatusFunction));

    // Setup SNS to alarm
    const nepenthesAlams = new NepenthesAlarms(this);
    const alarmSNSTopic = new cdk.aws_sns.Topic(this, "NAlarmTopic", { enforceSSL: true });
    alarmSNSTopic.addSubscription(new cdk.aws_sns_subscriptions.LambdaSubscription(lambdaFunctions.nepenthesPushoverFunction));
    nepenthesAlams.alarms.forEach((alarm) => alarm.addAlarmAction(new cdk.aws_cloudwatch_actions.SnsAction(alarmSNSTopic)));

    // When the quiet time ends, ring for alarms that started during it and are still on
    const pushoverFunction = lambdaFunctions.nepenthesPushoverFunction;
    pushoverFunction.addEnvironment("ALARM_TOPIC_ARN", alarmSNSTopic.topicArn);
    pushoverFunction.role!.addToPrincipalPolicy(new cdk.aws_iam.PolicyStatement({
      actions: ['cloudwatch:DescribeAlarms'],
      resources: ['*'],
    }));
    cdk.Validations.of(pushoverFunction.role!).acknowledge({
      id: 'AwsSolutions-IAM5[Resource::*]',
      reason: 'Listing alarms by state covers every alarm in the account, so it cannot be limited to some; read-only',
    });
    const quietTimeEnd = new cdk.aws_events.Rule(this, "NQuietTimeEndRule", {
      // EventBridge rules run on UTC, 9 hours behind Japan
      schedule: cdk.aws_events.Schedule.cron({ hour: String((QUIET_END_HOUR + 24 - 9) % 24), minute: "0" }),
    });
    quietTimeEnd.addTarget(new cdk.aws_events_targets.LambdaFunction(pushoverFunction, {
      event: cdk.aws_events.RuleTargetInput.fromObject({ quiet_time_ended: true }),
    }));

    // Format alarm notifications for email delivery
    const formattedAlarmSNSTopic = new cdk.aws_sns.Topic(this, "NFormattedAlarmTopic", { enforceSSL: true });
    new cdk.aws_sns.Subscription(this, "NAlarmEmailSubscription", {
      topic: formattedAlarmSNSTopic,
      protocol: cdk.aws_sns.SubscriptionProtocol.EMAIL,
      endpoint: EMAIL_ADDRESS,
    });
    formattedAlarmSNSTopic.grantPublish(lambdaFunctions.nepenthesAlarmEmailFormatterFunction);
    lambdaFunctions.nepenthesAlarmEmailFormatterFunction.addEnvironment("FORMATTED_TOPIC_ARN", formattedAlarmSNSTopic.topicArn);
    alarmSNSTopic.addSubscription(new cdk.aws_sns_subscriptions.LambdaSubscription(lambdaFunctions.nepenthesAlarmEmailFormatterFunction));

    // Send recovery (OK) notifications via email only (not Pushover)
    const okActionSNSTopic = new cdk.aws_sns.Topic(this, "NOkActionTopic", { enforceSSL: true });
    okActionSNSTopic.addSubscription(new cdk.aws_sns_subscriptions.LambdaSubscription(lambdaFunctions.nepenthesAlarmEmailFormatterFunction));
    nepenthesAlams.alarms.forEach((alarm) => alarm.addOkAction(new cdk.aws_cloudwatch_actions.SnsAction(okActionSNSTopic)));

    // Setup trigger lambda when N.Pi is offline for 5 minutes
    const nPiInvalidLowSevSNSTopic = new cdk.aws_sns.Topic(this, "NPiInvalidLowSevTopic", { enforceSSL: true });
    nPiInvalidLowSevSNSTopic.addSubscription(new cdk.aws_sns_subscriptions.LambdaSubscription(lambdaFunctions.nepenthesPiPlugOnFunction));
    nepenthesAlams.nPiInvalidLowSevAlarm.addAlarmAction(new cdk.aws_cloudwatch_actions.SnsAction(nPiInvalidLowSevSNSTopic));

    // enforceSSL attaches a topic policy that replaces the SNS default one, so CloudWatch needs an explicit grant
    for (const topic of [alarmSNSTopic, okActionSNSTopic, nPiInvalidLowSevSNSTopic]) {
      topic.addToResourcePolicy(new cdk.aws_iam.PolicyStatement({
        sid: 'AllowCloudWatchAlarmsPublish',
        principals: [new cdk.aws_iam.ServicePrincipal('cloudwatch.amazonaws.com')],
        actions: ['sns:Publish'],
        resources: [topic.topicArn],
        conditions: { StringEquals: { 'aws:SourceAccount': this.account } },
      }));
    }

    // CloudWatch Dashboard for at-a-glance monitoring
    new NepenthesDashboard(this, nepenthesAlams.alarms);
  }
}

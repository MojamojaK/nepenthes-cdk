import * as cdk from 'aws-cdk-lib';
import { Construct } from 'constructs';
import { LambdaFunctions } from './lambda-functions';
import { METRIC_NAME_HEARTBEAT, METRIC_NAME_LOOP_ALIVE, METRIC_NAMESPACE, PARAM_ALARM_EMAIL, QUIET_END_HOUR, ROLE_BOUNDARY_POLICY } from './constants';
import { NepenthesAlarms } from './nepenthes-alarms';

export class NepenthesCDKStack extends cdk.Stack {
  constructor(scope: Construct, id: string, props?: cdk.StackProps) {
    super(scope, id, props);

    // The most any role here can do, whatever its own policy says. The policy is in aws-infra
    // (policies/nepenthes-stack-boundary.json): a role that needs something new needs it added there first.
    cdk.aws_iam.PermissionsBoundary.of(this).apply(
      cdk.aws_iam.ManagedPolicy.fromManagedPolicyName(this, "NStackBoundary", ROLE_BOUNDARY_POLICY));

    // The Lambda functions, all with code from the "lambda" directory
    const lambdaFunctions = new LambdaFunctions(this);

    // The Pi's heartbeat goes straight from its MQTT message to the metric; everything else it measures goes to
    // nepenthes-server on the Mac. The rule can write only this one metric, whatever the message says.
    const heartbeatRuleRole = new cdk.aws_iam.Role(this, "NHeartbeatRuleRole", {
      assumedBy: new cdk.aws_iam.ServicePrincipal("iot.amazonaws.com"),
    });
    heartbeatRuleRole.addToPolicy(new cdk.aws_iam.PolicyStatement({
      actions: ['cloudwatch:PutMetricData'],
      resources: ['*'],
      conditions: {
        StringEquals: { 'cloudwatch:namespace': METRIC_NAMESPACE },
      },
    }));
    cdk.Validations.of(heartbeatRuleRole).acknowledge({
      id: 'AwsSolutions-IAM5[Resource::*]',
      reason: 'PutMetricData does not support resource-level permissions; scoped by cloudwatch:namespace condition',
    });
    const heartbeatRule = new cdk.aws_iot.CfnTopicRule(this, "NHeartbeatRule", {
      topicRulePayload: {
        description: "Heartbeat metric for N.Home",
        actions: [{
          cloudwatchMetric: {
            metricNamespace: METRIC_NAMESPACE,
            metricName: METRIC_NAME_HEARTBEAT,
            metricUnit: "None",
            metricValue: "1",
            roleArn: heartbeatRuleRole.roleArn,
          }
        }],
        ruleDisabled: false,
        // Only a good heartbeat writes anything: the alarms count a period without one as bad, so a 0 isn't needed.
        // A fixed value also avoids IoT's own expressions, which can only be checked by deploying.
        sql: "SELECT should_heartbeat FROM 'log/nepenthes/nhome' WHERE should_heartbeat = true",
        awsIotSqlVersion: "2016-03-23",
      }
    });
    // IoT checks that it can assume the role when the rule is made, so the policy has to be there first.
    heartbeatRule.node.addDependency(heartbeatRuleRole);

    // The second signal: the Pi's loop runs and can switch its plugs, even when a plug or every meter is missing.
    // A Pi that doesn't send loop_alive yet (sb-nepenthes-environment before it was added) counts by its heartbeat,
    // so either side can be deployed first. The name starts with NHeartbeatRule, which the deploy role may manage.
    const loopAliveRule = new cdk.aws_iot.CfnTopicRule(this, "NHeartbeatRuleLoopAlive", {
      topicRulePayload: {
        description: "The Pi's loop is alive and can switch plugs",
        actions: [{
          cloudwatchMetric: {
            metricNamespace: METRIC_NAMESPACE,
            metricName: METRIC_NAME_LOOP_ALIVE,
            metricUnit: "None",
            metricValue: "1",
            roleArn: heartbeatRuleRole.roleArn,
          }
        }],
        ruleDisabled: false,
        sql: "SELECT loop_alive FROM 'log/nepenthes/nhome' WHERE loop_alive = true OR (isUndefined(loop_alive) AND should_heartbeat = true)",
        awsIotSqlVersion: "2016-03-23",
      }
    });
    loopAliveRule.node.addDependency(heartbeatRuleRole);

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
      // Resolved by CloudFormation at deploy, so the address isn't in the repo or the synthesized template
      endpoint: cdk.aws_ssm.StringParameter.valueForStringParameter(this, PARAM_ALARM_EMAIL),
    });
    formattedAlarmSNSTopic.grantPublish(lambdaFunctions.nepenthesAlarmEmailFormatterFunction);
    lambdaFunctions.nepenthesAlarmEmailFormatterFunction.addEnvironment("FORMATTED_TOPIC_ARN", formattedAlarmSNSTopic.topicArn);
    alarmSNSTopic.addSubscription(new cdk.aws_sns_subscriptions.LambdaSubscription(lambdaFunctions.nepenthesAlarmEmailFormatterFunction));

    // A Pi that can't switch its plugs leaves on whatever it last switched on, so AWS switches the heating and cooling
    // off. A Pi that runs but misses a plug or every meter still pages (above), but keeps control of its plugs.
    // The result is mailed straight to the email topic.
    const safeOffFunction = lambdaFunctions.nepenthesSafeOffFunction;
    const safeOffTopic = new cdk.aws_sns.Topic(this, "NSafeOffTopic", { enforceSSL: true });
    safeOffTopic.addSubscription(new cdk.aws_sns_subscriptions.LambdaSubscription(safeOffFunction));
    nepenthesAlams.loopSilentAlarm.addAlarmAction(new cdk.aws_cloudwatch_actions.SnsAction(safeOffTopic));
    formattedAlarmSNSTopic.grantPublish(safeOffFunction);
    safeOffFunction.addEnvironment("FORMATTED_TOPIC_ARN", formattedAlarmSNSTopic.topicArn);
    // It acts on this alarm only, whatever else is published to the topic
    safeOffFunction.addEnvironment("SAFE_OFF_ALARM_NAME", nepenthesAlams.loopSilentAlarm.alarmName);

    // The page says whether the Pi's loop is gone too, so he can tell "Pi down" from "a plug or the meters missing"
    const pageAlarm = nepenthesAlams.alarms[0];
    for (const fn of [pushoverFunction, lambdaFunctions.nepenthesAlarmEmailFormatterFunction]) {
      fn.addEnvironment("PAGE_ALARM_NAME", pageAlarm.alarmName);
      fn.addEnvironment("LOOP_ALARM_NAME", nepenthesAlams.loopSilentAlarm.alarmName);
    }
    lambdaFunctions.nepenthesAlarmEmailFormatterFunction.role!.addToPrincipalPolicy(new cdk.aws_iam.PolicyStatement({
      actions: ['cloudwatch:DescribeAlarms'],
      resources: [nepenthesAlams.loopSilentAlarm.alarmArn],
    }));

    // Security notices from the Pi (sb-nepenthes-environment, helpers/security_alerts.py): logins, sudo, new code.
    // Alerts are mailed straight from the rule, through no function, and also go to the phone. Every notice is kept
    // here, where an intruder on the Pi can't erase it.
    const securityTopic = new cdk.aws_sns.Topic(this, "NSecurityTopic", { enforceSSL: true });
    securityTopic.addSubscription(new cdk.aws_sns_subscriptions.LambdaSubscription(pushoverFunction));
    const securityLog = new cdk.aws_logs.LogGroup(this, "NSecurityLog", {
      retention: cdk.aws_logs.RetentionDays.ONE_YEAR,
      removalPolicy: cdk.RemovalPolicy.RETAIN,
    });
    const securityRuleRole = new cdk.aws_iam.Role(this, "NSecurityRuleRole", {
      assumedBy: new cdk.aws_iam.ServicePrincipal("iot.amazonaws.com"),
    });
    securityRuleRole.addToPolicy(new cdk.aws_iam.PolicyStatement({
      actions: ['sns:Publish'],
      resources: [securityTopic.topicArn, formattedAlarmSNSTopic.topicArn],
    }));
    securityLog.grant(securityRuleRole, 'logs:CreateLogStream', 'logs:DescribeLogStreams', 'logs:PutLogEvents');
    const toSecurityLog = { cloudwatchLogs: { logGroupName: securityLog.logGroupName, roleArn: securityRuleRole.roleArn } };
    const securityRule = (id: string, description: string, where: string, actions: cdk.aws_iot.CfnTopicRule.ActionProperty[]) => {
      const rule = new cdk.aws_iot.CfnTopicRule(this, id, {
        topicRulePayload: {
          description,
          actions,
          errorAction: toSecurityLog,
          ruleDisabled: false,
          sql: `SELECT * FROM 'log/nepenthes/nhome' WHERE ${where}`,
          awsIotSqlVersion: "2016-03-23",
        }
      });
      rule.node.addDependency(securityRuleRole);
    };
    securityRule("NSecurityAlertRule", "Tells the owner about security notices from the Pi", "isUndefined(security_alert) = false",
      [formattedAlarmSNSTopic, securityTopic].map((topic) => ({
        sns: { targetArn: topic.topicArn, roleArn: securityRuleRole.roleArn, messageFormat: 'RAW' },
      })));
    securityRule("NSecurityLogRule", "Keeps every security notice from the Pi",
      "isUndefined(security_alert) = false OR isUndefined(security_log) = false", [toSecurityLog]);

    // Send recovery (OK) notifications via email only (not Pushover)
    const okActionSNSTopic = new cdk.aws_sns.Topic(this, "NOkActionTopic", { enforceSSL: true });
    okActionSNSTopic.addSubscription(new cdk.aws_sns_subscriptions.LambdaSubscription(lambdaFunctions.nepenthesAlarmEmailFormatterFunction));
    nepenthesAlams.alarms.forEach((alarm) => alarm.addOkAction(new cdk.aws_cloudwatch_actions.SnsAction(okActionSNSTopic)));

    // Heartbeat gone: first turn the Pi's plug on, without telling anyone. The page above comes only if that didn't help.
    const powerOnTopic = new cdk.aws_sns.Topic(this, "NPiPowerOnTopic", { enforceSSL: true });
    powerOnTopic.addSubscription(new cdk.aws_sns_subscriptions.LambdaSubscription(lambdaFunctions.nepenthesPiPlugOnFunction));
    nepenthesAlams.powerOnAlarm.addAlarmAction(new cdk.aws_cloudwatch_actions.SnsAction(powerOnTopic));

    // A function that fails is reported by email straight from CloudWatch, through none of the functions
    const errorAlarm = (id: string, fn: cdk.aws_lambda.Function, alarmDescription: string) => {
      const alarm = new cdk.aws_cloudwatch.Alarm(this, id, {
        alarmDescription,
        metric: fn.metricErrors({ period: cdk.Duration.minutes(5) }),
        threshold: 1,
        evaluationPeriods: 1,
        comparisonOperator: cdk.aws_cloudwatch.ComparisonOperator.GREATER_THAN_OR_EQUAL_TO_THRESHOLD,
        treatMissingData: cdk.aws_cloudwatch.TreatMissingData.NOT_BREACHING,
      });
      alarm.addAlarmAction(new cdk.aws_cloudwatch_actions.SnsAction(formattedAlarmSNSTopic));
    };
    errorAlarm("NPushoverErrorAlarm", lambdaFunctions.nepenthesPushoverFunction,
      "A phone alert may not have been sent: the Pushover function failed");
    errorAlarm("NAlarmEmailFormatterErrorAlarm", lambdaFunctions.nepenthesAlarmEmailFormatterFunction,
      "An alarm email may not have been sent: the email formatter function failed");
    errorAlarm("NPiPlugOnErrorAlarm", lambdaFunctions.nepenthesPiPlugOnFunction,
      "The Pi's plug may not have been turned on: the plug function failed");
    errorAlarm("NSafeOffErrorAlarm", safeOffFunction,
      "Heating or cooling may still be on while the Pi is gone: switching them off failed");

    // enforceSSL attaches a topic policy that replaces the SNS default one, so CloudWatch needs an explicit grant
    for (const topic of [alarmSNSTopic, okActionSNSTopic, powerOnTopic, formattedAlarmSNSTopic, safeOffTopic]) {
      topic.addToResourcePolicy(new cdk.aws_iam.PolicyStatement({
        sid: 'AllowCloudWatchAlarmsPublish',
        principals: [new cdk.aws_iam.ServicePrincipal('cloudwatch.amazonaws.com')],
        actions: ['sns:Publish'],
        resources: [topic.topicArn],
        conditions: { StringEquals: { 'aws:SourceAccount': this.account } },
      }));
    }
  }
}

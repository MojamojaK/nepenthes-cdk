import * as cdk from 'aws-cdk-lib';
import { Construct } from 'constructs';
import { METRIC_NAMESPACE, METRIC_NAME_HEARTBEAT } from './constants';

/**
 * Two alarms on the Pi's heartbeat. Each looks at 15-minute periods; one without a good heartbeat (or any) is bad.
 * Everything else (temperature, humidity, batteries, the fan) is watched by nepenthes-server on the Mac.
 */
export class NepenthesAlarms {

    /** Alarms that page the owner. */
    public readonly alarms: cdk.aws_cloudwatch.AlarmBase[];
    /** One bad period: turns the Pi's plug on and tells nobody. */
    public readonly powerOnAlarm: cdk.aws_cloudwatch.AlarmBase;

    constructor(scope: Construct) {
        const heartbeatAlarm = (id: string, periods: number, alarmDescription: string) => new cdk.aws_cloudwatch.Alarm(scope, id, {
            actionsEnabled: true,
            alarmDescription,
            datapointsToAlarm: periods,
            evaluationPeriods: periods,
            treatMissingData: cdk.aws_cloudwatch.TreatMissingData.BREACHING,
            comparisonOperator: cdk.aws_cloudwatch.ComparisonOperator.LESS_THAN_OR_EQUAL_TO_THRESHOLD,
            threshold: 0,
            metric: new cdk.aws_cloudwatch.Metric({
                namespace: METRIC_NAMESPACE,
                metricName: METRIC_NAME_HEARTBEAT,
                period: cdk.Duration.minutes(15),
                statistic: cdk.aws_cloudwatch.Stats.MAXIMUM,
            }),
        });

        this.powerOnAlarm = heartbeatAlarm("NHeartbeatPowerOnAlarm", 1, "No heartbeat for 15 minutes: turn the Pi's plug on");
        // The half hour between the two is the Pi's time to boot and send a heartbeat.
        this.alarms = [heartbeatAlarm("NHomeHeartbeatMissingAlarm", 3, "No heartbeat for 45 minutes, and turning the Pi's plug on didn't help")];
    }
}

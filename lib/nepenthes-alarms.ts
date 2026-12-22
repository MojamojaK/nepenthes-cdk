import * as cdk from 'aws-cdk-lib';
import { Construct } from 'constructs';
import { METRIC_NAMESPACE, METRIC_NAME_HEARTBEAT, METRIC_NAME_LOOP_ALIVE } from './constants';

/**
 * Alarms on the Pi's two signals. Each looks at 15-minute periods; one without the signal is bad.
 * - Heartbeat: every plug and at least one meter seen. Its absence pages the owner.
 * - LoopAlive: the Pi's loop runs and can switch plugs. Its absence turns the Pi's plug on and the heating and
 *   cooling off: only a Pi that can't switch its plugs leaves them as they were.
 * Everything else (temperature, humidity, batteries, the fan) is watched by nepenthes-server on the Mac.
 */
export class NepenthesAlarms {

    /** Alarms that page the owner. */
    public readonly alarms: cdk.aws_cloudwatch.AlarmBase[];
    /** The Pi's loop gone for one period: turns the Pi's plug on and tells nobody. */
    public readonly powerOnAlarm: cdk.aws_cloudwatch.AlarmBase;
    /** The Pi's loop gone for three periods: switches the heating and cooling off. */
    public readonly loopSilentAlarm: cdk.aws_cloudwatch.AlarmBase;

    constructor(scope: Construct) {
        const missingAlarm = (id: string, metricName: string, periods: number, alarmDescription: string) => new cdk.aws_cloudwatch.Alarm(scope, id, {
            actionsEnabled: true,
            alarmDescription,
            datapointsToAlarm: periods,
            evaluationPeriods: periods,
            treatMissingData: cdk.aws_cloudwatch.TreatMissingData.BREACHING,
            comparisonOperator: cdk.aws_cloudwatch.ComparisonOperator.LESS_THAN_OR_EQUAL_TO_THRESHOLD,
            threshold: 0,
            // A missing period must count at once. Without FILL, CloudWatch keeps judging by the last value it
            // has until several empty periods have passed: on 2026-12-22 the Pi was off for 40 minutes and the
            // alarm still said OK.
            metric: new cdk.aws_cloudwatch.MathExpression({
                expression: `FILL(${metricName.toLowerCase()}, 0)`,
                usingMetrics: {
                    [metricName.toLowerCase()]: new cdk.aws_cloudwatch.Metric({
                        namespace: METRIC_NAMESPACE,
                        metricName,
                        period: cdk.Duration.minutes(15),
                        statistic: cdk.aws_cloudwatch.Stats.MAXIMUM,
                    }),
                },
                label: `${metricName}, 0 when missing`,
                period: cdk.Duration.minutes(15),
            }),
        });

        this.powerOnAlarm = missingAlarm("NHeartbeatPowerOnAlarm", METRIC_NAME_LOOP_ALIVE, 1,
            "No sign of the Pi's loop for 15 minutes: turn the Pi's plug on");
        this.loopSilentAlarm = missingAlarm("NLoopSilentAlarm", METRIC_NAME_LOOP_ALIVE, 3,
            "No sign for 45 minutes that the Pi can switch its plugs: switch the heating and cooling off");
        // The half hour between the first two is the Pi's time to boot and send a heartbeat.
        this.alarms = [missingAlarm("NHomeHeartbeatMissingAlarm", METRIC_NAME_HEARTBEAT, 3,
            "No heartbeat for 45 minutes: the Pi is down, or doesn't see a plug or any meter")];
    }
}

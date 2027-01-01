import datetime
import json
import re

from loop_state import loop_line


COMPARISON_SYMBOLS = {
    "GreaterThanOrEqualToThreshold": ">=",
    "GreaterThanThreshold": ">",
    "LessThanOrEqualToThreshold": "<=",
    "LessThanThreshold": "<",
    "GreaterThanUpperThreshold": "> upper",
    "LessThanLowerThreshold": "< lower",
}


def _extract_recent_values(reason):
    """Extract recent datapoint values from the CloudWatch alarm reason string.

    Real reasons put each value's time after it: "[0.0 (22/12/26 10:00:00), 1.0 (22/12/26 09:45:00)]".
    """
    match = re.search(r'\[([-0-9.,\sE]+(?:\([^)]*\)[-0-9.,\sE]*)*)\]', reason)
    if not match:
        return None
    return re.sub(r'\s*\([^)]*\)', '', match.group(1)).strip()


def _metric_math(trigger):
    """Name, statistic and period of a metric-math alarm, whose Trigger has Metrics[] instead of MetricName."""
    metrics = trigger.get("Metrics") or []
    shown = next((m for m in metrics if m.get("ReturnData")), {})
    stats = [m["MetricStat"] for m in metrics if "MetricStat" in m]
    name = shown.get("Label") or shown.get("Expression")
    if not name and stats:
        name = stats[0].get("Metric", {}).get("MetricName")
    return {
        "name": name or "Unknown",
        "dimensions": stats[0].get("Metric", {}).get("Dimensions", []) if stats else [],
        "statistic": stats[0].get("Stat", "") if stats else "",
        "period": shown.get("Period") or (stats[0].get("Period", 0) if stats else 0),
    }


JST = datetime.timezone(datetime.timedelta(hours=9), "JST")


def _japan_time(when):
    """CloudWatch's UTC time ("2026-12-23T01:46:00.000+0000") as the owner reads it: "2026-12-23 10:46 JST"."""
    try:
        parsed = datetime.datetime.fromisoformat(when.replace("Z", "+00:00"))
    except (AttributeError, ValueError):
        return when
    if parsed.tzinfo is None:
        return when
    return f"{parsed.astimezone(JST):%Y-%m-%d %H:%M} JST"


def _format_period(seconds):
    if seconds >= 3600:
        return f"{seconds // 3600}h"
    if seconds >= 60:
        return f"{seconds // 60}m"
    return f"{seconds}s"


def format_alarm(sns_record):
    """Parse an SNS record containing a CloudWatch alarm and return a formatted dict.

    Returns:
        dict with "title" (short summary) and "body" (detailed message).
    """
    sns_message = sns_record.get("Sns", {})
    subject = sns_message.get("Subject", "")

    try:
        alarm = json.loads(sns_message.get("Message", "{}"))
    except (json.JSONDecodeError, TypeError):
        return {"title": subject or "Alarm Notification", "body": str(sns_message)}

    alarm_name = alarm.get("AlarmName", "Unknown")
    new_state = alarm.get("NewStateValue", "Unknown")
    old_state = alarm.get("OldStateValue", "Unknown")
    reason = alarm.get("NewStateReason", "")
    state_change_time = alarm.get("StateChangeTime", "")

    trigger = alarm.get("Trigger", {})
    math = _metric_math(trigger) if "MetricName" not in trigger and trigger.get("Metrics") else {}
    metric_name = trigger.get("MetricName", math.get("name", "Unknown"))
    dimensions = trigger.get("Dimensions", math.get("dimensions", []))
    threshold = trigger.get("Threshold")
    comparison = trigger.get("ComparisonOperator", "")
    statistic = trigger.get("Statistic", math.get("statistic", ""))
    period = trigger.get("Period", math.get("period", 0))
    description = alarm.get("AlarmDescription")
    datapoints_to_alarm = trigger.get("DatapointsToAlarm", "")
    evaluation_periods = trigger.get("EvaluationPeriods", "")
    treat_missing = trigger.get("TreatMissingData", "")

    # Format dimensions as "Value (Name)" pairs
    dims_parts = [
        f"{d.get('value', '?')} ({d.get('name', '?')})"
        for d in dimensions
    ]
    dims_str = ", ".join(dims_parts)

    comp_symbol = COMPARISON_SYMBOLS.get(comparison, comparison)
    period_str = _format_period(period)

    title = f"{new_state}: {alarm_name}"

    recent_values = _extract_recent_values(reason)

    body_lines = [f"{description}", ""] if description else []
    loop = loop_line(alarm)
    if loop:
        body_lines += [loop, ""]
    body_lines += [
        f"State:     {old_state} -> {new_state}",
        f"Time:      {_japan_time(state_change_time)}",
        f"",
        f"Metric:    {metric_name}",
    ]
    if dims_str:
        # The heartbeat alarms have none: "Device: None" would read as a missing device
        body_lines.append(f"Device:    {dims_str}")
    body_lines += [
        f"Condition: {statistic} {comp_symbol} {threshold}",
    ]
    if recent_values:
        body_lines.append(f"Recent:    {recent_values}")
    body_lines += [
        f"Period:    {period_str} ({datapoints_to_alarm}/{evaluation_periods} datapoints)",
        f"Missing:   treated as {treat_missing}",
    ]

    return {"title": title, "body": "\n".join(body_lines), "state": new_state}

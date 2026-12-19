import json
import logging
import os

import boto3
import requests

from alarm_formatter import format_alarm
from quiet_hours import JST, is_quiet, last_quiet_window, now_jst

logger = logging.getLogger(__name__)

PUSHOVER_API_KEY = os.environ["PUSHOVER_API_KEY"]
PAGEE_USER_KEY = os.environ["PAGEE_USER_KEY"]
API_URL = "https://api.pushover.net/1/messages.json"


LOUD = {
    "priority": 2, # Critical Alert
    "retry": 120, # 2min
    "expire": 900, # 15min
    "sound": "Narita",
}
SILENT = {"priority": -1} # Shown without sound or vibration

cloud_watch = boto3.client("cloudwatch")


def lambda_handler(event, _):
    logger.info("Event: %s", event)

    if event.get("quiet_time_ended"):
        return _ring_for_alarms_still_on()

    record = event.get("Records", [{}])[0]
    formatted = format_alarm(record)

    # Skip sending Pushover for OK (recovery) state transitions
    if formatted.get("state") == "OK":
        logger.info("Skipping Pushover for OK state")
        return {"statusCode": 200, "body": "skipped OK state"}

    return _send(formatted["title"], formatted["body"], SILENT if is_quiet(now_jst()) else LOUD)


def _ring_for_alarms_still_on():
    """Ring once for alarms that started silently in the quiet time and haven't cleared.

    CloudWatch notifies only when an alarm changes state, so without this they would never make a sound.
    """
    start, end = last_quiet_window(now_jst())
    pages = cloud_watch.get_paginator("describe_alarms").paginate(StateValue="ALARM", AlarmTypes=["MetricAlarm"])
    still_on = [
        alarm for page in pages for alarm in page["MetricAlarms"]
        if os.environ["ALARM_TOPIC_ARN"] in alarm["AlarmActions"]
        and start <= alarm["StateTransitionedTimestamp"] < end
    ]
    if not still_on:
        return {"statusCode": 200, "body": "no alarms left from the quiet time"}

    still_on.sort(key=lambda alarm: alarm["StateTransitionedTimestamp"])
    lines = [
        f"{alarm['StateTransitionedTimestamp'].astimezone(JST):%H:%M} {alarm['AlarmName']}"
        for alarm in still_on
    ]
    return _send(f"Still on since the night: {len(still_on)} alarm(s)", "\n".join(lines), LOUD)


def _send(title, message, urgency):
    headers = {
        'content-type': 'application/x-www-form-urlencoded',
    }
    data = {
        "token": PUSHOVER_API_KEY,
        "user": PAGEE_USER_KEY,
        "title": title,
        "message": message,
        **urgency,
    }
    response = requests.post(API_URL, headers=headers, data=data, timeout=10)
    try:
        body = json.loads(response.text)
    except json.JSONDecodeError:
        body = {"raw": response.text}
    return {
        'statusCode': response.status_code,
        'body': body
    }

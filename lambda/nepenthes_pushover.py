import json
import logging
import os

import boto3
import requests

from alarm_formatter import format_alarm
from quiet_hours import JST, is_quiet, last_quiet_window, now_jst
from secrets_store import get_secret

logger = logging.getLogger(__name__)
logger.setLevel(logging.INFO)  # Lambda shows only warnings and errors by default

API_URL = "https://api.pushover.net/1/messages.json"


LOUD = {
    "priority": 2, # Critical Alert
    "retry": 120, # 2min
    "expire": 900, # 15min
    "sound": "Narita",
}
NORMAL = {"priority": 0} # Sound once, nothing to acknowledge
SILENT = {"priority": -1} # Shown without sound or vibration

MAX_MESSAGE = 1024 # Pushover refuses longer ones; the email has everything

cloud_watch = boto3.client("cloudwatch")


def lambda_handler(event, _):
    if event.get("quiet_time_ended"):
        return _ring_for_alarms_still_on()

    record = event.get("Records", [{}])[0]
    notices = _security_notices(record)
    if notices == []:
        # A notice message with nothing in it: not an alarm either
        logger.info("Empty security notice, nothing to send")
        return {"statusCode": 200, "body": "empty security notice"}
    if notices:
        lines = [f"{n.get('kind')}: {n.get('detail')}\n{n.get('at')}" for n in notices]
        return _send(f"Pi security: {len(notices)} notice(s)", "\n\n".join(lines)[:MAX_MESSAGE], SILENT if is_quiet(now_jst()) else NORMAL)

    formatted = format_alarm(record)

    # Skip sending Pushover for OK (recovery) state transitions
    if formatted.get("state") == "OK":
        logger.info("Skipping Pushover for OK state")
        return {"statusCode": 200, "body": "skipped OK state"}

    return _send(formatted["title"], formatted["body"], SILENT if is_quiet(now_jst()) else LOUD)


def _security_notices(record):
    """The Pi's own notices, which an IoT rule puts on NSecurityTopic: a list, or None for an alarm."""
    try:
        message = json.loads(record["Sns"]["Message"])
    except (KeyError, ValueError, TypeError):
        return None
    if not isinstance(message, dict) or "security_alert" not in message:
        return None
    return message["security_alert"] or []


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
        "token": get_secret("PUSHOVER_API_KEY_PARAM"),
        "user": get_secret("PAGEE_USER_KEY_PARAM"),
        "title": title,
        "message": message,
        **urgency,
    }
    response = requests.post(API_URL, headers=headers, data=data, timeout=10)
    # Only the status: the request holds the token and the user key
    logger.info("Pushover answered %s", response.status_code)
    if not 200 <= response.status_code < 300:
        # Fails the function, so Lambda tries once more and NPushoverErrorAlarm sends an email
        raise RuntimeError(f"Pushover refused the message: HTTP {response.status_code}")
    try:
        body = json.loads(response.text)
    except json.JSONDecodeError:
        body = {"raw": response.text}
    return {
        'statusCode': response.status_code,
        'body': body
    }

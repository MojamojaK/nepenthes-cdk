"""For the heartbeat page: whether the Pi's loop is gone too, so the owner can tell "Pi down" from "a plug or the
meters missing". Only the page alarm gets a line, and only when it goes off."""
import logging
import os

import boto3

logger = logging.getLogger(__name__)

_cloud_watch = None

SILENT = ("The Pi itself is silent too: it can't switch its plugs, so AWS is switching the heating and cooling off "
          "(an email says which).")
RUNNING = ("The Pi's loop was still running at its last message, so it keeps control of its plugs and nothing is "
           "switched off: a plug or every meter is missing. If the Pi stops too, an email will say the heating and "
           "cooling were switched off.")
UNKNOWN = "Whether the Pi itself still runs couldn't be read."


def loop_line(alarm):
    if alarm.get("NewStateValue") != "ALARM" or alarm.get("AlarmName") != os.environ.get("PAGE_ALARM_NAME"):
        return None
    global _cloud_watch
    try:
        _cloud_watch = _cloud_watch or boto3.client("cloudwatch")
        found = _cloud_watch.describe_alarms(AlarmNames=[os.environ["LOOP_ALARM_NAME"]])["MetricAlarms"]
        state = found[0]["StateValue"]
    except Exception:  # the page must go out anyway
        logger.exception("Couldn't read the loop alarm")
        return UNKNOWN
    return SILENT if state == "ALARM" else RUNNING

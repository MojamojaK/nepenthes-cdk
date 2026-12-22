"""Switches the heating and cooling plugs off when the Pi has sent no good heartbeat for 45 minutes.

Whatever the Pi last switched on stays on while it is gone: on 2026-12-22 a Peltier cooler ran for 45 minutes in an
enclosure that was already too cold. The pump, fans and fogger are left as they are. Each plug is tried on its own,
so one that fails doesn't stop the others. The result always goes out by email, even when time runs out; if any plug
wasn't switched off for sure, the function fails too, so its error alarm says so.

"No good heartbeat" doesn't always mean the Pi is down: a Pi that runs but doesn't see a plug or any meter sends none
either. A running Pi switches the plugs back to what its readings call for.
"""
import json
import logging
import os
import time

import boto3
import requests

from secrets_store import get_secret
from switchbot import build_headers, call_with_retry, DEVICE_SEND_CMD_ENDPOINT_FORMAT, OutOfTime, TIMEOUT

logger = logging.getLogger(__name__)
logger.setLevel(logging.INFO)

sns_client = boto3.client("sns")

# Kept back from the function's time for the email
EMAIL_SECONDS = 10


def _keys():
    return get_secret("SB_TOKEN_PARAM"), get_secret("SB_SECRET_KEY_PARAM")


def _turn_off(keys):
    def operation(device_id):
        response = requests.post(DEVICE_SEND_CMD_ENDPOINT_FORMAT.format(device_id), headers=build_headers(*keys),
                                 timeout=TIMEOUT, json={"command": "turnOff", "parameter": "default", "commandType": "command"}).json()
        if response.get("statusCode", 0) != 100:
            raise RuntimeError("SwitchBot refused turnOff: status {}".format(response.get("statusCode")))
    return operation


def _outcome(error):
    """What a failure means for the plug: whether the command may have reached it."""
    if isinstance(error, OutOfTime):
        return "not tried: out of time"
    if isinstance(error, requests.exceptions.ReadTimeout):
        # The command was sent and no answer came: SwitchBot may have carried it out
        return "no answer in time: it may be off already, check the app"
    return str(error)[:200]


def lambda_handler(event, context):
    alarm = json.loads(event.get("Records", [{}])[0].get("Sns", {}).get("Message") or "{}")
    # Only the one alarm it is for: a test message or another alarm on the same topic must not switch the heating off
    if alarm.get("NewStateValue") != "ALARM" or alarm.get("AlarmName") != os.environ["SAFE_OFF_ALARM_NAME"]:
        logger.info("Not acting on %s in state %s", alarm.get("AlarmName"), alarm.get("NewStateValue"))
        return {"switched_off": [], "failed": {}}

    deadline = time.monotonic() + context.get_remaining_time_in_millis() / 1000 - EMAIL_SECONDS
    plugs = os.environ["SAFE_OFF_PLUGS"].split(",")
    switched_off, failed = [], {}
    try:
        keys = _keys()
        for plug in plugs:
            try:
                call_with_retry(*keys, plug, _turn_off(keys), deadline=deadline)
                switched_off.append(plug)
            except Exception as error:  # one plug failing must not stop the others
                failed[plug] = _outcome(error)
    except Exception as error:  # no keys: nothing was tried
        failed.update({plug: f"not tried: {str(error)[:200]}" for plug in plugs if plug not in switched_off})
    finally:
        _report(plugs, switched_off, failed)
    if failed:
        raise RuntimeError("Not switched off for sure: {}".format(", ".join(failed)))
    return {"switched_off": switched_off, "failed": failed}


def _report(plugs, switched_off, failed):
    logger.info("Switched off: %s. Not for sure: %s", switched_off, failed)
    lines = [
        "The Pi has sent no good heartbeat for 45 minutes: either it is down, or it runs but doesn't see a plug or "
        "any meter. AWS has switched the heating and cooling off.",
        "",
    ]
    lines += [f"Off:    {plug}" for plug in switched_off]
    lines += [f"FAILED: {plug} ({reason})" for plug, reason in failed.items()]
    lines += ["", "The pump, fans and fogger were left as they were. A running Pi switches these plugs back to what "
              "its readings call for."]
    sns_client.publish(
        TopicArn=os.environ["FORMATTED_TOPIC_ARN"],
        Subject=f"No heartbeat: {len(switched_off)} of {len(plugs)} heating/cooling plugs switched off"[:100],
        Message="\n".join(lines),
    )

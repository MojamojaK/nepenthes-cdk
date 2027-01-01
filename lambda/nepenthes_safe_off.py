"""Switches the heating and cooling plugs off when the Pi has shown for 45 minutes no sign that it can switch them.

Whatever the Pi last switched on stays on while it is gone: on 2026-12-22 a Peltier cooler ran for 45 minutes in an
enclosure that was already too cold. The pump, fans and fogger are left as they are. Each plug is tried on its own,
so one that fails doesn't stop the others. The result always goes out by email, even when time runs out; if any plug
wasn't switched off for sure, the function fails too, so its error alarm says so.

The sign is the Pi's loop_alive (the LoopAlive metric): its loop has run for a while and Bluetooth works. A Pi that
only misses a plug or every meter still sends it, so this doesn't fight a Pi that is in control. A Pi that comes back
switches the plugs back to what its readings call for; it doesn't keep this switch-off.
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
    if isinstance(error, (requests.exceptions.ConnectionError, requests.exceptions.ConnectTimeout)):
        # Nothing reached SwitchBot, so the plug is as it was
        return "SwitchBot couldn't be reached: not switched"
    return str(error)[:200]


def _alarm(event):
    """The alarm in the SNS message, or {} for anything else (a test message sent to the topic by hand)."""
    try:
        alarm = json.loads(event.get("Records", [{}])[0].get("Sns", {}).get("Message") or "{}")
    except ValueError:
        return {}
    return alarm if isinstance(alarm, dict) else {}


def lambda_handler(event, context):
    alarm = _alarm(event)
    # Only the one alarm it is for: a test message or another alarm on the same topic must not switch the heating off.
    # And only when it goes off from OK: a new or changed alarm starts without a state, and its first look may find
    # no LoopAlive at all just because the rule that writes it was made a minute ago. Once evaluated, the alarm
    # never goes back to having no state, because FILL gives it a value for every period.
    if (alarm.get("NewStateValue") != "ALARM" or alarm.get("OldStateValue") != "OK"
            or alarm.get("AlarmName") != os.environ["SAFE_OFF_ALARM_NAME"]):
        logger.info("Not acting on %s going from %s to %s",
                    alarm.get("AlarmName"), alarm.get("OldStateValue"), alarm.get("NewStateValue"))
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
    if not failed:
        done = "AWS has switched the heating and cooling off."
    elif switched_off:
        done = ("AWS has switched off what it could. Those marked FAILED may still be on: check them in the "
                "SwitchBot app.")
    else:
        done = ("AWS tried to switch the heating and cooling off, but none is off for sure: check them in the "
                "SwitchBot app.")
    lines = [
        "For 45 minutes the Pi has shown no sign that it can switch its plugs: it is down, stuck, or its Bluetooth "
        f"isn't working. {done}",
        "",
    ]
    lines += [f"Off:    {plug}" for plug in switched_off]
    lines += [f"FAILED: {plug} ({reason})" for plug, reason in failed.items()]
    lines += ["", "The pump, fans and fogger were left as they were. When the Pi runs again, it switches these plugs "
              "back to what its readings call for."]
    sns_client.publish(
        TopicArn=os.environ["FORMATTED_TOPIC_ARN"],
        Subject=f"Pi not in control: {len(switched_off)} of {len(plugs)} heating/cooling plugs switched off"[:100],
        Message="\n".join(lines),
    )

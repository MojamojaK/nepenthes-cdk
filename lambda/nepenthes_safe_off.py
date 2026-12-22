"""Switches the heating and cooling plugs off when the Pi has been silent for 45 minutes.

Whatever the Pi last switched on stays on while it is gone: on 2026-12-22 a Peltier cooler ran for 45 minutes in an
enclosure that was already too cold. The pump, fans and fogger are left as they are. Each plug is tried on its own,
so one that fails doesn't stop the others. The result goes out by email; if any plug failed, the function fails too,
so its error alarm says so.
"""
import json
import logging
import os

import boto3
import requests

from secrets_store import get_secret
from switchbot import build_headers, call_with_retry, DEVICE_SEND_CMD_ENDPOINT_FORMAT

logger = logging.getLogger(__name__)
logger.setLevel(logging.INFO)

sns_client = boto3.client("sns")


def _keys():
    return get_secret("SB_TOKEN_PARAM"), get_secret("SB_SECRET_KEY_PARAM")


def _turn_off(keys):
    def operation(device_id):
        response = requests.post(DEVICE_SEND_CMD_ENDPOINT_FORMAT.format(device_id), headers=build_headers(*keys),
                                 timeout=10, json={"command": "turnOff", "parameter": "default", "commandType": "command"}).json()
        if response.get("statusCode", 0) != 100:
            raise RuntimeError("SwitchBot refused turnOff: status {}".format(response.get("statusCode")))
    return operation


def lambda_handler(event, _):
    alarm = json.loads(event.get("Records", [{}])[0].get("Sns", {}).get("Message") or "{}")
    # Only the one alarm it is for: a test message or another alarm on the same topic must not switch the heating off
    if alarm.get("NewStateValue") != "ALARM" or alarm.get("AlarmName") != os.environ["SAFE_OFF_ALARM_NAME"]:
        logger.info("Not acting on %s in state %s", alarm.get("AlarmName"), alarm.get("NewStateValue"))
        return {"switched_off": [], "failed": {}}

    keys = _keys()
    plugs = os.environ["SAFE_OFF_PLUGS"].split(",")
    switched_off, failed = [], {}
    for plug in plugs:
        try:
            call_with_retry(*keys, plug, _turn_off(keys))
            switched_off.append(plug)
        except Exception as error:  # one plug failing must not stop the others
            failed[plug] = str(error)[:200]
    logger.info("Switched off: %s. Failed: %s", switched_off, failed)

    lines = ["The Pi has sent no good heartbeat for 45 minutes, so AWS switched its heating and cooling off.", ""]
    lines += [f"Off:    {plug}" for plug in switched_off]
    lines += [f"FAILED: {plug} ({reason})" for plug, reason in failed.items()]
    lines += ["", "The pump, fans and fogger were left as they were. The Pi takes over again when it is back."]
    sns_client.publish(
        TopicArn=os.environ["FORMATTED_TOPIC_ARN"],
        Subject=f"Pi gone: {len(switched_off)} of {len(plugs)} heating/cooling plugs switched off"[:100],
        Message="\n".join(lines),
    )
    if failed:
        raise RuntimeError("Could not switch off: {}".format(", ".join(failed)))
    return {"switched_off": switched_off, "failed": failed}

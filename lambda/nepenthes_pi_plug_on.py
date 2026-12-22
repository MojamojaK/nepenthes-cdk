import requests

from secrets_store import get_secret
import time

from switchbot import build_headers, call_with_retry, DEVICE_SEND_CMD_ENDPOINT_FORMAT, TIMEOUT

PI_DEVICE_NAME = "N. Pi"

def _turn_plug_on(device_id):
    device_status_endpoint = DEVICE_SEND_CMD_ENDPOINT_FORMAT.format(device_id)
    headers=build_headers(*_keys())
    response = requests.post(device_status_endpoint, headers=headers, timeout=TIMEOUT, json={
        "command": "turnOn",
        "parameter": "default",
        "commandType": "command",
    }).json()
    if response.get("statusCode", 0) != 100:
        raise RuntimeError("Unable to status of device id: {}, response: {}".format(device_id, response))
    return response.get("body", {})

def _keys():
    return get_secret("SB_TOKEN_PARAM"), get_secret("SB_SECRET_KEY_PARAM")

def lambda_handler(event, context):
    # Stop retrying in time to fail cleanly, rather than be cut off by Lambda's timeout
    deadline = time.monotonic() + context.get_remaining_time_in_millis() / 1000 - 2
    return call_with_retry(*_keys(), PI_DEVICE_NAME, _turn_plug_on, deadline=deadline)

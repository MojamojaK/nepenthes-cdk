import json
import os
from unittest.mock import MagicMock, patch

import pytest

os.environ.setdefault("SAFE_OFF_PLUGS", "N. Peltier Upper,N. Peltier Lower,N. UV,N. Heater")
os.environ.setdefault("FORMATTED_TOPIC_ARN", "arn:topic:formatted")
os.environ.setdefault("SAFE_OFF_ALARM_NAME", "NepenthesCDKStack-NHomeHeartbeatMissingAlarm-X")

import nepenthes_safe_off
from nepenthes_safe_off import lambda_handler

PLUGS = ["N. Peltier Upper", "N. Peltier Lower", "N. UV", "N. Heater"]


def _event(state="ALARM", name="NepenthesCDKStack-NHomeHeartbeatMissingAlarm-X"):
    return {"Records": [{"Sns": {"Message": json.dumps({"AlarmName": name, "NewStateValue": state})}}]}


@pytest.fixture
def sns():
    with patch.object(nepenthes_safe_off, "sns_client") as client:
        yield client


@pytest.fixture
def switchbot():
    """SwitchBot as seen by call_with_retry: each plug gets the ID "id-<name>"; posts answer OK."""
    with patch("nepenthes_safe_off.call_with_retry") as retry, patch("nepenthes_safe_off.requests.post") as post:
        retry.side_effect = lambda token, secret, name, operation: operation(f"id-{name}")
        post.return_value.json.return_value = {"statusCode": 100}
        yield retry, post


def test_switches_every_thermal_plug_off_and_mails_the_result(sns, switchbot):
    retry, post = switchbot
    result = lambda_handler(_event(), None)

    assert result == {"switched_off": PLUGS, "failed": {}}
    assert [c.args[2] for c in retry.call_args_list] == PLUGS
    assert retry.call_args.args[:2] == ("value of /test/switchbot/token", "value of /test/switchbot/secret")
    for call in post.call_args_list:
        assert call.kwargs["json"] == {"command": "turnOff", "parameter": "default", "commandType": "command"}
    assert post.call_args.args[0].endswith("/devices/id-N. Heater/commands")
    mail = sns.publish.call_args.kwargs
    assert mail["TopicArn"] == os.environ["FORMATTED_TOPIC_ARN"]
    assert mail["Subject"] == "Pi gone: 4 of 4 heating/cooling plugs switched off"
    assert "Off:    N. Peltier Upper" in mail["Message"]
    assert "pump, fans and fogger" in mail["Message"]


def test_never_touches_the_pump_fans_or_fogger(sns, switchbot):
    retry, _ = switchbot
    lambda_handler(_event(), None)
    touched = {c.args[2] for c in retry.call_args_list}
    assert not touched & {"N. Pump", "N. Fan", "N. ExtFan", "N. Fogger", "N. Pi"}


def test_one_failure_doesnt_stop_the_others_and_fails_the_function(sns, switchbot):
    retry, post = switchbot
    def answer(url, **_):
        return MagicMock(json=MagicMock(return_value={"statusCode": 161 if "Peltier Lower" in url else 100}))
    post.side_effect = answer

    with pytest.raises(RuntimeError, match="Could not switch off: N. Peltier Lower"):
        lambda_handler(_event(), None)

    assert len(post.call_args_list) == 4
    mail = sns.publish.call_args.kwargs
    assert mail["Subject"] == "Pi gone: 3 of 4 heating/cooling plugs switched off"
    assert "FAILED: N. Peltier Lower (SwitchBot refused turnOff: status 161)" in mail["Message"]


def test_a_plug_that_cant_be_found_counts_as_failed(sns, switchbot):
    retry, _ = switchbot
    def find(token, secret, name, operation):
        if name == "N. UV":
            raise RuntimeError("Unable to fetch Device ID of N. UV")
        return operation(f"id-{name}")
    retry.side_effect = find

    with pytest.raises(RuntimeError, match="N. UV"):
        lambda_handler(_event(), None)
    assert "FAILED: N. UV (Unable to fetch Device ID of N. UV)" in sns.publish.call_args.kwargs["Message"]


@pytest.mark.parametrize("event", [_event("OK"), {}, {"Records": [{"Sns": {"Message": "{}"}}]},
                                   _event(name="Test Alarm"), _event(name="NepenthesCDKStack-NPushoverErrorAlarm-Y")])
def test_does_nothing_unless_the_alarm_went_off(sns, switchbot, event):
    retry, _ = switchbot
    assert lambda_handler(event, None) == {"switched_off": [], "failed": {}}
    retry.assert_not_called()
    sns.publish.assert_not_called()

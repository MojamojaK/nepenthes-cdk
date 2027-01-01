import json
import os
from unittest.mock import MagicMock, patch

import pytest
import requests as requests_lib

os.environ.setdefault("SAFE_OFF_PLUGS", "N. Peltier Upper,N. Peltier Lower,N. UV,N. Heater")
os.environ.setdefault("FORMATTED_TOPIC_ARN", "arn:topic:formatted")
os.environ.setdefault("SAFE_OFF_ALARM_NAME", "NepenthesCDKStack-NLoopSilentAlarm-X")

import nepenthes_safe_off
from nepenthes_safe_off import lambda_handler

CONTEXT = MagicMock(get_remaining_time_in_millis=MagicMock(return_value=180_000))
PLUGS = ["N. Peltier Upper", "N. Peltier Lower", "N. UV", "N. Heater"]


def _event(state="ALARM", name="NepenthesCDKStack-NLoopSilentAlarm-X", old="OK"):
    return {"Records": [{"Sns": {"Message": json.dumps({"AlarmName": name, "NewStateValue": state, "OldStateValue": old})}}]}


@pytest.fixture
def sns():
    with patch.object(nepenthes_safe_off, "sns_client") as client:
        yield client


@pytest.fixture
def switchbot():
    """SwitchBot as seen by call_with_retry: each plug gets the ID "id-<name>"; posts answer OK."""
    with patch("nepenthes_safe_off.call_with_retry") as retry, patch("nepenthes_safe_off.requests.post") as post:
        retry.side_effect = lambda token, secret, name, operation, **_: operation(f"id-{name}")
        post.return_value.json.return_value = {"statusCode": 100}
        yield retry, post


def test_switches_every_thermal_plug_off_and_mails_the_result(sns, switchbot):
    retry, post = switchbot
    result = lambda_handler(_event(), CONTEXT)

    assert result == {"switched_off": PLUGS, "failed": {}}
    assert [c.args[2] for c in retry.call_args_list] == PLUGS
    assert retry.call_args.args[:2] == ("value of /test/switchbot/token", "value of /test/switchbot/secret")
    for call in post.call_args_list:
        assert call.kwargs["json"] == {"command": "turnOff", "parameter": "default", "commandType": "command"}
    assert post.call_args.args[0].endswith("/devices/id-N. Heater/commands")
    mail = sns.publish.call_args.kwargs
    assert mail["TopicArn"] == os.environ["FORMATTED_TOPIC_ARN"]
    assert mail["Subject"] == "Pi not in control: 4 of 4 heating/cooling plugs switched off"
    assert "Off:    N. Peltier Upper" in mail["Message"]
    assert "pump, fans and fogger" in mail["Message"]


@pytest.mark.parametrize("message", ["a test message, not an alarm", "[1, 2]", ""])
def test_a_message_that_is_no_alarm_is_left_alone_without_failing(sns, switchbot, message):
    retry, _ = switchbot
    result = lambda_handler({"Records": [{"Sns": {"Message": message}}]}, CONTEXT)

    assert result == {"switched_off": [], "failed": {}}
    retry.assert_not_called()
    sns.publish.assert_not_called()


def test_the_deployed_list_never_has_the_pump_fans_fogger_or_pi():
    """The list comes from lib/constants.ts at deploy; this reads it there, not the value the tests set above."""
    import pathlib
    import re
    constants = (pathlib.Path(__file__).parents[2] / "lib" / "constants.ts").read_text()
    deployed = json.loads(re.search(r"SAFE_OFF_PLUGS = (\[.*?\]);", constants).group(1))
    assert deployed == PLUGS
    assert not set(deployed) & {"N. Pump", "N. Fan", "N. ExtFan", "N. Fogger", "N. Pi"}


def test_switches_only_the_listed_plugs(sns, switchbot):
    retry, _ = switchbot
    lambda_handler(_event(), CONTEXT)
    assert [c.args[2] for c in retry.call_args_list] == os.environ["SAFE_OFF_PLUGS"].split(",")


def test_one_failure_doesnt_stop_the_others_and_fails_the_function(sns, switchbot):
    retry, post = switchbot
    def answer(url, **_):
        return MagicMock(json=MagicMock(return_value={"statusCode": 161 if "Peltier Lower" in url else 100}))
    post.side_effect = answer

    with pytest.raises(RuntimeError, match="Not switched off for sure: N. Peltier Lower"):
        lambda_handler(_event(), CONTEXT)

    assert len(post.call_args_list) == 4
    mail = sns.publish.call_args.kwargs
    assert mail["Subject"] == "Pi not in control: 3 of 4 heating/cooling plugs switched off"
    assert "FAILED: N. Peltier Lower (SwitchBot refused turnOff: status 161)" in mail["Message"]
    assert "AWS has switched off what it could. Those marked FAILED may still be on" in mail["Message"]
    assert "AWS has switched the heating and cooling off." not in mail["Message"]


def test_a_plug_that_cant_be_found_counts_as_failed(sns, switchbot):
    retry, _ = switchbot
    def find(token, secret, name, operation, **_):
        if name == "N. UV":
            raise RuntimeError("Unable to fetch Device ID of N. UV")
        return operation(f"id-{name}")
    retry.side_effect = find

    with pytest.raises(RuntimeError, match="N. UV"):
        lambda_handler(_event(), CONTEXT)
    assert "FAILED: N. UV (Unable to fetch Device ID of N. UV)" in sns.publish.call_args.kwargs["Message"]


@pytest.mark.parametrize("event", [_event("OK"), {}, {"Records": [{"Sns": {"Message": "{}"}}]},
                                   _event(name="Test Alarm"), _event(name="NepenthesCDKStack-NPushoverErrorAlarm-Y"), _event(name="NepenthesCDKStack-NHomeHeartbeatMissingAlarm-Z"),
                                   # the first look of a new or changed alarm, as at the deploy that makes it
                                   _event(old="INSUFFICIENT_DATA")])
def test_does_nothing_unless_the_alarm_went_off(sns, switchbot, event):
    retry, _ = switchbot
    assert lambda_handler(event, CONTEXT) == {"switched_off": [], "failed": {}}
    retry.assert_not_called()
    sns.publish.assert_not_called()


def test_the_email_says_why_and_what_happens_next(sns, switchbot):
    lambda_handler(_event(), CONTEXT)
    message = sns.publish.call_args.kwargs["Message"]
    assert "no sign that it can switch its plugs: it is down, stuck, or its Bluetooth isn't working" in message
    assert "When the Pi runs again, it switches these plugs back" in message
    assert "AWS has switched the heating and cooling off." in message


@pytest.mark.parametrize("error", [requests_lib.exceptions.ConnectionError("HTTPConnectionPool(host=...): Max retries exceeded"),
                                   requests_lib.exceptions.ConnectTimeout("connect timed out")])
def test_switchbot_unreachable_reads_plainly(sns, switchbot, error):
    retry, _ = switchbot
    retry.side_effect = error
    with pytest.raises(RuntimeError, match="Not switched off for sure"):
        lambda_handler(_event(), CONTEXT)
    message = sns.publish.call_args.kwargs["Message"]
    assert all(f"FAILED: {plug} (SwitchBot couldn't be reached: not switched)" in message for plug in PLUGS)
    assert "HTTPConnectionPool" not in message


def test_without_keys_every_plug_is_listed_as_not_tried(sns, switchbot):
    with patch("nepenthes_safe_off._keys", side_effect=RuntimeError("SSM unreachable")):
        with pytest.raises(RuntimeError, match="Not switched off for sure"):
            lambda_handler(_event(), CONTEXT)
    message = sns.publish.call_args.kwargs["Message"]
    assert all(f"FAILED: {plug} (not tried: SSM unreachable)" in message for plug in PLUGS)
    assert "none is off for sure: check them in the SwitchBot app" in message
    assert "AWS has switched" not in message


class FakeClock:
    def __init__(self):
        self.now = 0.0

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds

    def time(self):  # for the request signature
        return 1_766_000_000 + self.now


@pytest.mark.parametrize("seconds, not_tried", [(180, 0), (60, 3)])
def test_a_hanging_switchbot_still_gets_its_email_in_time(sns, seconds, not_tried):
    """Real retries against a SwitchBot that never answers: every request takes its full timeout.

    With the function's 180 s, every plug gets at least one try; with less time, the rest are listed as not tried.
    """
    import requests
    import switchbot
    clock = FakeClock()

    def hang(*_, **kwargs):
        clock.now += sum(kwargs["timeout"])
        raise requests.exceptions.ReadTimeout("no answer")

    switchbot._device_id_cache.update({plug: f"id-{plug}" for plug in PLUGS})
    with patch("switchbot.time", clock), patch("nepenthes_safe_off.time", clock), \
            patch("switchbot.requests.get", side_effect=hang), patch("nepenthes_safe_off.requests.post", side_effect=hang):
        with pytest.raises(RuntimeError, match="Not switched off for sure"):
            lambda_handler(_event(), MagicMock(get_remaining_time_in_millis=MagicMock(return_value=seconds * 1000)))

    assert clock.now <= seconds - nepenthes_safe_off.EMAIL_SECONDS  # done before Lambda's limit, with room for the email
    message = sns.publish.call_args.kwargs["Message"]
    assert message.count("not tried: out of time") == not_tried
    assert message.count("no answer in time: it may be off already, check the app") == 4 - not_tried
    switchbot._device_id_cache.clear()

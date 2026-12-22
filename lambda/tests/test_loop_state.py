import json
from unittest.mock import MagicMock, patch

import pytest

import loop_state
from alarm_formatter import format_alarm

PAGE = "NepenthesCDKStack-NHomeHeartbeatMissingAlarm-X"
LOOP = "NepenthesCDKStack-NLoopSilentAlarm-X"


@pytest.fixture(autouse=True)
def names(monkeypatch):
    monkeypatch.setenv("PAGE_ALARM_NAME", PAGE)
    monkeypatch.setenv("LOOP_ALARM_NAME", LOOP)
    monkeypatch.setattr(loop_state, "_cloud_watch", None)


def _cloud_watch(state=None, error=None):
    client = MagicMock()
    if error:
        client.describe_alarms.side_effect = error
    else:
        client.describe_alarms.return_value = {"MetricAlarms": [{"AlarmName": LOOP, "StateValue": state}]}
    return patch("loop_state.boto3.client", return_value=client)


def _page(state="ALARM", name=PAGE):
    return format_alarm({"Sns": {"Message": json.dumps({"AlarmName": name, "NewStateValue": state})}})["body"]


def test_pi_silent_too(): 
    with _cloud_watch("ALARM") as client:
        assert loop_state.SILENT in _page()
    client.return_value.describe_alarms.assert_called_once_with(AlarmNames=[LOOP])


@pytest.mark.parametrize("state", ["OK", "INSUFFICIENT_DATA"])
def test_pi_still_running(state):
    with _cloud_watch(state):
        assert loop_state.RUNNING in _page()


def test_the_page_goes_out_when_the_state_cant_be_read():
    with _cloud_watch(error=RuntimeError("throttled")):
        assert loop_state.UNKNOWN in _page()


@pytest.mark.parametrize("state, name", [("OK", PAGE), ("ALARM", "NepenthesCDKStack-NPushoverErrorAlarm-Y")])
def test_only_the_page_going_off_gets_the_line(state, name):
    with _cloud_watch("ALARM") as client:
        body = _page(state, name)
    assert loop_state.SILENT not in body
    client.return_value.describe_alarms.assert_not_called()


def test_the_client_is_made_once():
    with _cloud_watch("ALARM") as make:
        _page()
        _page()
    assert make.call_count == 1

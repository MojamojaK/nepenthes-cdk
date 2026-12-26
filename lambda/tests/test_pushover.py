import datetime
import os
import json
from unittest.mock import patch, MagicMock

import pytest

from nepenthes_pushover import _security_notices, lambda_handler
from quiet_hours import JST


def _jst(hour, minute=0, day=20):
    return datetime.datetime(2026, 12, day, hour, minute, tzinfo=JST)


@pytest.fixture(autouse=True)
def clock():
    with patch("nepenthes_pushover.now_jst", return_value=_jst(15)) as now:
        yield now


def _make_event(state="ALARM"):
    alarm = {"NewStateValue": state, "AlarmName": "TestAlarm", "Trigger": {}}
    return {"Records": [{"Sns": {"Subject": state, "Message": json.dumps(alarm)}}]}


class TestLambdaHandler:
    @patch("nepenthes_pushover.requests.post")
    def test_sends_pushover_request(self, mock_post):
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.text = '{"status": 1}'
        mock_post.return_value = mock_response

        lambda_handler(_make_event("ALARM"), None)

        mock_post.assert_called_once()
        call_args = mock_post.call_args
        assert call_args.args[0] == "https://api.pushover.net/1/messages.json"
        data = call_args.kwargs["data"]
        assert data["token"] == "value of /test/pushover/app-token"
        assert data["user"] == "value of /test/pushover/user-key"
        assert data["priority"] == 2
        assert data["retry"] == 120
        assert data["expire"] == 900

    @patch("nepenthes_pushover.requests.post")
    def test_returns_status_and_body(self, mock_post):
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.text = '{"status": 1}'
        mock_post.return_value = mock_response

        result = lambda_handler(_make_event("ALARM"), None)
        assert result["statusCode"] == 200
        assert result["body"]["status"] == 1

    @patch("nepenthes_pushover.requests.post")
    def test_handles_non_json_response(self, mock_post):
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.text = "OK"
        mock_post.return_value = mock_response

        result = lambda_handler(_make_event("ALARM"), None)
        assert result["statusCode"] == 200
        assert result["body"] == {"raw": "OK"}

    @pytest.mark.parametrize("status", [302, 400, 429, 500])
    @patch("nepenthes_pushover.requests.post")
    def test_fails_when_pushover_refuses(self, mock_post, status, caplog):
        mock_post.return_value = MagicMock(status_code=status, text="answer from Pushover")

        with pytest.raises(RuntimeError, match=f"HTTP {status}") as error:
            lambda_handler(_make_event("ALARM"), None)

        assert f"Pushover answered {status}" in caplog.text
        for secret in ("value of /test/pushover/app-token", "value of /test/pushover/user-key"):
            assert secret not in caplog.text + str(error.value)

    @patch("nepenthes_pushover.requests.post")
    def test_logs_the_status_when_sent(self, mock_post, caplog):
        mock_post.return_value = MagicMock(status_code=200, text='{"status": 1}')

        lambda_handler(_make_event("ALARM"), None)

        assert [r.getMessage() for r in caplog.records] == ["Pushover answered 200"]

    @patch("nepenthes_pushover.requests.post")
    def test_skips_ok_state(self, mock_post):
        result = lambda_handler(_make_event("OK"), None)

        mock_post.assert_not_called()
        assert result["statusCode"] == 200
        assert result["body"] == "skipped OK state"

    @pytest.mark.parametrize("now, priority", [
        (_jst(22, 59), 2), (_jst(23), -1), (_jst(0), -1), (_jst(6, 11), -1), (_jst(10, 59), -1), (_jst(11), 2),
    ])
    @patch("nepenthes_pushover.requests.post")
    def test_silent_in_the_quiet_time(self, mock_post, now, priority, clock):
        clock.return_value = now
        mock_post.return_value = MagicMock(status_code=200, text='{"status": 1}')

        lambda_handler(_make_event("ALARM"), None)

        data = mock_post.call_args.kwargs["data"]
        assert data["priority"] == priority
        assert ("sound" in data) == ("retry" in data) == ("expire" in data) == (priority == 2)


def _alarm(name, since, topic="arn:topic:alarm"):
    # CloudWatch gives times in UTC
    return {"AlarmName": name, "AlarmActions": [topic], "StateTransitionedTimestamp": since.astimezone(datetime.timezone.utc)}


class TestQuietTimeEnded:
    def _run(self, clock, alarms):
        clock.return_value = _jst(11, 0)
        with patch("nepenthes_pushover.cloud_watch") as cloud_watch, patch("nepenthes_pushover.requests.post") as post:
            cloud_watch.get_paginator.return_value.paginate.return_value = [{"MetricAlarms": [a]} for a in alarms]
            post.return_value = MagicMock(status_code=200, text='{"status": 1}')
            result = lambda_handler({"quiet_time_ended": True}, None)
            assert cloud_watch.get_paginator.return_value.paginate.call_args.kwargs["StateValue"] == "ALARM"
        return result, post

    def test_rings_once_for_everything_left_from_the_night(self, clock):
        _, post = self._run(clock, [_alarm("Cold", _jst(6, 11)), _alarm("Pi", _jst(23, 0, day=19))])
        post.assert_called_once()
        data = post.call_args.kwargs["data"]
        assert data["priority"] == 2
        assert data["title"] == "Still on since the night: 2 alarm(s)"
        assert data["message"] == "23:00 Pi\n06:11 Cold"

    def test_leaves_out_alarms_that_already_rang_or_never_page(self, clock):
        result, post = self._run(clock, [
            _alarm("Rang last evening", _jst(22, 59, day=19)),
            _alarm("Rings by itself", _jst(11, 0)),
            _alarm("Another topic", _jst(6), topic="arn:topic:other"),
        ])
        post.assert_not_called()
        assert result["body"] == "no alarms left from the quiet time"


class TestSecurityNotices:
    NOTICE = {"at": "2026-12-22T01:00:00+09:00", "kind": "ssh.new_login", "detail": "me from 10.0.0.2"}

    def _post(self, notices):
        event = {"Records": [{"Sns": {"Message": json.dumps({"security_alert": notices})}}]}
        with patch("nepenthes_pushover.requests.post", return_value=MagicMock(status_code=200, text="{}")) as post:
            lambda_handler(event, None)
        return post.call_args.kwargs["data"]

    def test_rings_once_by_day(self):
        data = self._post([self.NOTICE])
        assert data["priority"] == 0
        assert "ssh.new_login: me from 10.0.0.2" in data["message"]

    def test_is_silent_at_night(self, clock):
        clock.return_value = _jst(3)
        assert self._post([self.NOTICE])["priority"] == -1

    def test_many_notices_fit_pushovers_limit(self):
        assert len(self._post([self.NOTICE] * 50)["message"]) == 1024

    @pytest.mark.parametrize("message", ["[]", "not json", "{}"])
    def test_anything_else_is_not_a_notice(self, message):
        assert _security_notices({"Sns": {"Message": message}}) is None

    @pytest.mark.parametrize("empty", [[], None])
    def test_an_empty_notice_sends_nothing(self, empty):
        """It used to fall through to the alarm formatter and ring as "Unknown: Unknown"."""
        event = {"Records": [{"Sns": {"Message": json.dumps({"security_alert": empty})}}]}
        with patch("nepenthes_pushover.requests.post") as post:
            assert lambda_handler(event, None) == {"statusCode": 200, "body": "empty security notice"}
        post.assert_not_called()

import json

import pytest

from alarm_formatter import format_alarm, _format_period, _extract_recent_values, COMPARISON_SYMBOLS


class TestFormatPeriod:
    def test_seconds(self):
        assert _format_period(30) == "30s"

    def test_minutes(self):
        assert _format_period(120) == "2m"

    def test_hours(self):
        assert _format_period(7200) == "2h"


class TestExtractRecentValues:
    def test_extracts_values_from_reason(self):
        reason = "Threshold Crossed: 30 out of 30 datapoints were greater than the threshold (26.0). The most recent datapoints which crossed the threshold: [27.3, 27.1, 26.8]."
        assert _extract_recent_values(reason) == "27.3, 27.1, 26.8"

    def test_single_value(self):
        reason = "Threshold Crossed: 1 out of 1 datapoints [5.0] was less than the threshold."
        assert _extract_recent_values(reason) == "5.0"

    def test_returns_none_when_no_values(self):
        assert _extract_recent_values("Threshold crossed") is None

    def test_returns_none_for_empty_string(self):
        assert _extract_recent_values("") is None


class TestFormatAlarm:
    def _make_sns_record(self, alarm_dict):
        return {
            "Sns": {
                "Subject": "ALARM: test-alarm",
                "Message": json.dumps(alarm_dict),
            }
        }

    def test_basic_alarm(self):
        alarm = {
            "AlarmName": "HighTemp",
            "NewStateValue": "ALARM",
            "OldStateValue": "OK",
            "NewStateReason": "Threshold crossed",
            "StateChangeTime": "2024-01-15T12:00:00Z",
            "Trigger": {
                "MetricName": "Temperature",
                "Dimensions": [{"name": "Meter", "value": "Meter1"}],
                "Threshold": 35,
                "ComparisonOperator": "GreaterThanThreshold",
                "Statistic": "Maximum",
                "Period": 300,
                "DatapointsToAlarm": 1,
                "EvaluationPeriods": 1,
                "TreatMissingData": "missing",
            },
        }
        result = format_alarm(self._make_sns_record(alarm))
        assert result["title"] == "ALARM: HighTemp"
        assert result["state"] == "ALARM"
        assert "Temperature" in result["body"]
        assert "Meter1 (Meter)" in result["body"]
        assert "> 35" in result["body"]

    def test_state_returned_for_ok(self):
        alarm = {"NewStateValue": "OK", "AlarmName": "Test"}
        result = format_alarm(self._make_sns_record(alarm))
        assert result["state"] == "OK"

    def test_missing_fields_use_defaults(self):
        result = format_alarm(self._make_sns_record({}))
        assert result["title"] == "Unknown: Unknown"
        assert result["state"] == "Unknown"
        assert "Unknown" in result["body"]

    def test_invalid_json_message(self):
        record = {"Sns": {"Subject": "Test", "Message": "not-json"}}
        result = format_alarm(record)
        assert result["title"] == "Test"

    def test_empty_sns_record(self):
        result = format_alarm({})
        assert result["title"] == "Unknown: Unknown"

    def test_no_dimensions_no_device_line(self):
        alarm = {"Trigger": {"Dimensions": []}}
        result = format_alarm(self._make_sns_record(alarm))
        assert "Device:" not in result["body"]

    @pytest.mark.parametrize("when, shown", [
        ("2026-12-23T01:46:00.000+0000", "2026-12-23 10:46 JST"),
        ("2024-01-15T12:00:00Z", "2024-01-15 21:00 JST"),
        ("2026-12-23T15:10:00.000+0000", "2026-12-24 00:10 JST"),
        ("2026-12-23T01:46:00", "2026-12-23T01:46:00"),  # no zone: shown as it came
        ("not a time", "not a time"),
        (None, "None"),
    ])
    def test_time_in_japan(self, when, shown):
        result = format_alarm(self._make_sns_record({"StateChangeTime": when}))
        assert f"Time:      {shown}" in result["body"]

    def test_recent_values_included_when_present(self):
        alarm = {
            "NewStateReason": "Threshold Crossed: datapoints [27.3, 27.1, 26.8].",
            "Trigger": {"Threshold": 26},
        }
        result = format_alarm(self._make_sns_record(alarm))
        assert "Recent:    27.3, 27.1, 26.8" in result["body"]

    def test_recent_values_omitted_when_absent(self):
        alarm = {
            "NewStateReason": "Threshold crossed",
            "Trigger": {"Threshold": 26},
        }
        result = format_alarm(self._make_sns_record(alarm))
        assert "Recent:" not in result["body"]

    def test_all_comparison_symbols(self):
        for operator, symbol in COMPARISON_SYMBOLS.items():
            alarm = {"Trigger": {"ComparisonOperator": operator, "Threshold": 10}}
            result = format_alarm(self._make_sns_record(alarm))
            assert symbol in result["body"]


# As CloudWatch sends it for the heartbeat page alarm, which is metric math since 2026-12-22
REAL_MATH_ALARM = {
    "AlarmName": "NepenthesCDKStack-NHomeHeartbeatMissingAlarm-X",
    "AlarmDescription": "No heartbeat for 45 minutes, and turning the Pi's plug on didn't help",
    "NewStateValue": "ALARM",
    "OldStateValue": "OK",
    "NewStateReason": "Threshold Crossed: 3 out of the last 3 datapoints [0.0 (23/12/26 01:30:00), 0.0 (23/12/26 01:15:00), "
                      "0.0 (23/12/26 01:00:00)] was less than or equal to the threshold (0.0) "
                      "(minimum 3 datapoints for OK -> ALARM transition).",
    "StateChangeTime": "2026-12-23T01:46:00.000+0000",
    "Trigger": {
        "Period": 900, "EvaluationPeriods": 3, "DatapointsToAlarm": 3, "ComparisonOperator": "LessThanOrEqualToThreshold",
        "Threshold": 0.0, "TreatMissingData": "breaching", "EvaluateLowSampleCountPercentile": "",
        "Metrics": [
            {"Id": "expr_1", "Expression": "FILL(heartbeat, 0)", "Label": "Heartbeat, 0 when missing", "ReturnData": True},
            {"Id": "heartbeat", "ReturnData": False, "MetricStat": {
                "Metric": {"Namespace": "NHomeZero", "MetricName": "Heartbeat", "Dimensions": []},
                "Period": 900, "Stat": "Maximum", "Unit": None}},
        ],
    },
}


class TestRealMetricMathAlarm:
    def _body(self, alarm=REAL_MATH_ALARM):
        return format_alarm({"Sns": {"Message": json.dumps(alarm)}})["body"]

    def test_says_what_the_alarm_means(self):
        assert self._body().startswith("No heartbeat for 45 minutes, and turning the Pi's plug on didn't help\n")

    def test_names_the_metric_and_statistic(self):
        body = self._body()
        assert "Metric:    Heartbeat, 0 when missing" in body
        assert "Condition: Maximum <= 0.0" in body
        assert "Period:    15m (3/3 datapoints)" in body

    def test_recent_values_without_their_times(self):
        assert "Recent:    0.0, 0.0, 0.0" in self._body()

    def test_expression_or_metric_name_when_there_is_no_label(self):
        alarm = json.loads(json.dumps(REAL_MATH_ALARM))
        del alarm["Trigger"]["Metrics"][0]["Label"]
        assert "Metric:    FILL(heartbeat, 0)" in self._body(alarm)
        alarm["Trigger"]["Metrics"] = alarm["Trigger"]["Metrics"][1:]
        del alarm["Trigger"]["Period"]
        body = self._body(alarm)
        assert "Metric:    Heartbeat" in body and "Period:    15m" in body

    def test_math_without_any_metric(self):
        alarm = json.loads(json.dumps(REAL_MATH_ALARM))
        alarm["Trigger"]["Metrics"] = [{"Id": "e", "Expression": "", "ReturnData": True}]
        assert "Metric:    Unknown" in self._body(alarm)

    def test_negative_values(self):
        assert _extract_recent_values("datapoints [-1.5 (23/12/26 01:30:00)] was") == "-1.5"

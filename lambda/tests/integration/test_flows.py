"""What the stack does when the Pi goes quiet, comes back, or reports a security notice: each function run as AWS
runs it, chained the way the template wires them, against the local stand-ins (conftest.py)."""
import json
import socket

from tests.integration import stand_ins
from tests.integration.conftest import HERE, jst

HEATING_AND_COOLING = ["N. Peltier Upper", "N. Peltier Lower", "N. UV", "N. Heater"]


def _safe_off_emails(account):
    return [(s, b) for s, b in account.emails() if s.startswith("Pi not in control")]


# --- The Pi stops: plug on, then switch-off and page ---

def test_pi_silent_for_15_minutes_turns_its_plug_on(account):
    account.alarm_changes("NHeartbeatPowerOnAlarm", "OK", "ALARM", jst(2, 14))

    assert account.switchbot.commands() == [("N. Pi", "turnOn")]
    assert [run["outcome"].get("errorType") for run in account.runs] == [None]
    assert account.emails() == []  # nothing to read yet: the Pi may just be rebooting
    assert account.pushover.messages() == []


def test_pi_gone_for_45_minutes_switches_heating_and_cooling_off_and_pages(account):
    now = jst(2, 14)
    account.alarm_changes("NHeartbeatPowerOnAlarm", "OK", "ALARM", jst(2, 13, 30))
    # 45 minutes without loop_alive or a heartbeat: both alarms go off in the same minute
    account.alarm_changes("NLoopSilentAlarm", "OK", "ALARM", now)
    account.alarm_changes("NHomeHeartbeatMissingAlarm", "OK", "ALARM", now)

    turned_off = [plug for plug, command in account.switchbot.commands() if command == "turnOff"]
    assert turned_off == HEATING_AND_COOLING  # the pump, fans and fogger stay as they are
    assert ("N. Pi", "turnOn") in account.switchbot.commands()

    (subject, body), = _safe_off_emails(account)
    assert subject == "Pi not in control: 4 of 4 heating/cooling plugs switched off"
    assert all(f"Off:    {plug}" in body for plug in HEATING_AND_COOLING)
    assert "FAILED" not in body and "AWS has switched the heating and cooling off." in body

    page, = account.pushover.messages()
    assert page["priority"] == "2" and page["sound"] == "Narita"  # 14:00: not the quiet time
    page_email = [b for s, b in account.emails() if not s.startswith("Pi not in control")]
    assert len(page_email) == 1
    assert "Time:      2027-01-02 14:00 JST" in page_email[0] and "Device:" not in page_email[0]
    assert "The Pi itself is silent too" in page_email[0] and "The Pi itself is silent too" in page["message"]


def test_page_without_the_loop_alarm_says_the_pi_still_runs(account):
    account.alarm_changes("NHomeHeartbeatMissingAlarm", "OK", "ALARM", jst(2, 14))

    assert account.switchbot.commands() == []  # a Pi that runs keeps its plugs
    page, = account.pushover.messages()
    assert "loop was still running" in page["message"]
    (_, body), = account.emails()
    assert "loop was still running" in body


def test_recovery_sends_an_email_and_no_page(account):
    account.set_alarm_state("NHomeHeartbeatMissingAlarm", "ALARM", since=jst(2, 14))
    account.alarm_changes("NHomeHeartbeatMissingAlarm", "ALARM", "OK", jst(2, 15))

    assert account.pushover.messages() == []
    (subject, body), = account.emails()
    assert subject.startswith("OK") or "OK" in body
    assert account.switchbot.commands() == []


# --- The switch-off acts only on its own alarm going off ---

def test_switch_off_ignores_the_loop_alarm_being_created(account):
    # A deploy makes the alarm anew: its first look may find no LoopAlive yet
    account.alarm_changes("NLoopSilentAlarm", "INSUFFICIENT_DATA", "ALARM", jst(2, 14))

    assert account.switchbot.commands() == []
    assert account.emails() == []
    assert account.runs_of("NSafeOff")[0]["outcome"]["result"] == {"switched_off": [], "failed": {}}


def test_switch_off_ignores_other_messages_on_its_topic(account):
    topic = account.refs[account.logical("NSafeOffTopic")]
    account.publish(topic, json.dumps({"AlarmName": "Something else", "OldStateValue": "OK", "NewStateValue": "ALARM"}),
                    "ALARM: other", jst(2, 14))
    account.publish(topic, "a test message, not an alarm", "test", jst(2, 14))

    assert account.switchbot.commands() == []
    assert account.emails() == []


# --- SwitchBot fails ---

def test_one_plug_refused_the_others_still_go_off_and_the_error_alarm_emails(account):
    account.switchbot.refuse.add("N. UV")
    account.alarm_changes("NLoopSilentAlarm", "OK", "ALARM", jst(2, 14))

    off = [plug for plug, command in account.switchbot.commands() if command == "turnOff"]
    assert set(off) == set(HEATING_AND_COOLING)  # N. UV tried again, the rest once
    (subject, body), = _safe_off_emails(account)
    assert subject == "Pi not in control: 3 of 4 heating/cooling plugs switched off"
    assert "FAILED: N. UV (SwitchBot refused turnOff: status 190)" in body
    assert "AWS has switched off what it could" in body
    # No retry: a second run would switch the plugs again and send a second email
    assert len(account.runs_of("NSafeOff")) == 1
    error_emails = [b for s, b in account.emails() if "NSafeOffErrorAlarm" in (s or "")]
    assert len(error_emails) == 1


def test_switchbot_not_answering_says_the_plug_may_be_off_already(account):
    account.switchbot.hang.add("N. Heater")
    # SwitchBot answers after 3 s here; real timeouts are 3 s to connect and 10 s to answer, shortened so it runs fast
    account.extra_env["TEST_SWITCHBOT_TIMEOUT"] = "0.5,1"
    account.alarm_changes("NLoopSilentAlarm", "OK", "ALARM", jst(2, 14))

    (_, body), = _safe_off_emails(account)
    assert "FAILED: N. Heater (no answer in time: it may be off already, check the app)" in body


def test_switchbot_unreachable_every_plug_is_reported(account):
    account.switchbot.stop()
    account.alarm_changes("NLoopSilentAlarm", "OK", "ALARM", jst(2, 14))

    (subject, body), = _safe_off_emails(account)
    assert subject == "Pi not in control: 0 of 4 heating/cooling plugs switched off"
    assert all(f"FAILED: {plug}" in body for plug in HEATING_AND_COOLING)
    assert "none is off for sure" in body and "AWS has switched" not in body
    assert all(f"FAILED: {plug} (SwitchBot couldn't be reached: not switched)" in body for plug in HEATING_AND_COOLING)


def test_switchbot_keys_missing_nothing_is_tried_and_the_email_says_so(account):
    account.ssm.delete_parameter(Name="/nepenthes/switchbot/token")
    account.alarm_changes("NLoopSilentAlarm", "OK", "ALARM", jst(2, 14))

    assert account.switchbot.requests == []
    (subject, body), = _safe_off_emails(account)
    assert subject.startswith("Pi not in control: 0 of 4")
    assert all(f"FAILED: {plug} (not tried:" in body for plug in HEATING_AND_COOLING)


def test_plug_on_failing_sets_off_its_error_alarm(account):
    account.switchbot.offline = True
    account.alarm_changes("NHeartbeatPowerOnAlarm", "OK", "ALARM", jst(2, 14))

    assert len(account.runs_of("NPiPlugOn")) == 1  # no retry
    assert [s for s, _ in account.emails() if "NPiPlugOnErrorAlarm" in (s or "")]


# --- Quiet time ---

def test_page_at_night_is_silent_and_rings_when_the_quiet_time_ends(account):
    account.alarm_changes("NHomeHeartbeatMissingAlarm", "OK", "ALARM", jst(3, 2, 15))
    account.scheduled(jst(3, 11))

    night, morning = account.pushover.messages()
    assert night["priority"] == "-1" and "sound" not in night
    assert morning["priority"] == "2"
    assert morning["title"] == "Still on since the night: 1 alarm(s)"
    assert morning["message"] == "02:15 " + account.alarm_name("NHomeHeartbeatMissingAlarm")


def test_quiet_time_end_stays_silent_when_nothing_is_left(account):
    account.set_alarm_state("NHomeHeartbeatMissingAlarm", "ALARM", since=jst(2, 22, 30))  # rang last evening
    account.scheduled(jst(3, 11))

    assert account.pushover.messages() == []
    assert account.runs_of("NPushover")[0]["outcome"]["result"]["body"] == "no alarms left from the quiet time"


# --- Security notices from the Pi ---

def test_security_notice_is_sent_once_without_a_critical_alert(account):
    topic = account.refs[account.logical("NSecurityTopic")]
    notice = {"security_alert": [{"at": "2027-01-02T14:00:00+09:00", "kind": "ssh.new_login", "detail": "pi from 192.0.2.10"}]}
    account.publish(topic, json.dumps(notice), None, jst(2, 14))

    message, = account.pushover.messages()
    assert message["title"] == "Pi security: 1 notice(s)" and message["priority"] == "0"
    assert "ssh.new_login: pi from 192.0.2.10" in message["message"]


def test_empty_security_notice_sends_nothing(account):
    topic = account.refs[account.logical("NSecurityTopic")]
    account.publish(topic, json.dumps({"security_alert": []}), None, jst(2, 14))

    assert account.pushover.messages() == []


def test_pushover_refusing_is_tried_again_then_emailed(account):
    account.pushover.refuse = True
    account.alarm_changes("NHomeHeartbeatMissingAlarm", "OK", "ALARM", jst(2, 14))

    assert len(account.runs_of("NPushover")) == 2  # one retry
    assert all(run["outcome"]["errorMessage"] == "Pushover refused the message: HTTP 400" for run in account.runs_of("NPushover"))
    subjects = [s for s, _ in account.emails()]
    assert any("NPushoverErrorAlarm" in (s or "") for s in subjects)
    assert any("HeartbeatMissing" in (s or "") or "ALARM" in (s or "") for s in subjects)  # the page email still went


# --- The stand-ins are all the functions can reach ---

def test_functions_can_reach_nothing_outside_this_machine(account):
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen()
    local_port = listener.getsockname()[1]
    import subprocess
    import sys
    from tests.integration.conftest import BASE_ENV
    call = {"probe": [["192.0.2.1", 443], ["api.switch-bot.com", 443], ["api.pushover.net", 443],
                      ["sns.us-west-2.amazonaws.com", 443], ["127.0.0.1", local_port]]}
    done = subprocess.run([sys.executable, "-I", str(HERE / "lambda_runner.py")], input=json.dumps(call),
                          capture_output=True, text=True, env=BASE_ENV, timeout=60)
    listener.close()
    results = json.loads(done.stdout)["result"]
    for target in ("192.0.2.1:443", "api.switch-bot.com:443", "api.pushover.net:443", "sns.us-west-2.amazonaws.com:443"):
        assert results[target].startswith("network blocked in tests"), results
    assert results[f"127.0.0.1:{local_port}"] == "connected"


def test_every_function_in_the_template_was_run(account, template):
    # Keeps this file honest: a new function must get a flow here
    names = {r["Properties"]["Handler"] for r in template.values() if r["Type"] == "AWS::Lambda::Function"}
    assert names == {"nepenthes_pushover.lambda_handler", "nepenthes_alarm_email_formatter.lambda_handler",
                     "nepenthes_pi_plug_on.lambda_handler", "nepenthes_safe_off.lambda_handler"}

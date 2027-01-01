"""A made-up AWS account built from the stack's own template, with local stand-ins for AWS (moto), SwitchBot and
Pushover. Each function runs in a process of its own (lambda_runner.py), with the environment and timeout the
template gives it, and the topics pass messages on to the functions and the email inbox the way the template wires
them. Nothing here reaches the real AWS account, SwitchBot or Pushover: the runner blocks every connection that
doesn't stay on this machine.

What each run sent (emails, Pushover messages, SwitchBot commands, function results) is written to
tests/integration/last-run/, which git ignores, so it can be read afterwards.
"""
import datetime
import json
import logging
import os
import pathlib
import re
import subprocess
import sys

import boto3
import pytest
from moto.server import ThreadedMotoServer

from tests.integration import stand_ins

HERE = pathlib.Path(__file__).parent
logging.getLogger("werkzeug").setLevel(logging.WARNING)
LAMBDA_DIR = HERE.parent.parent
REPO = LAMBDA_DIR.parent
LAST_RUN = HERE / "last-run"
REGION = "us-west-2"
ACCOUNT = "123456789012"
JST = datetime.timezone(datetime.timedelta(hours=9))

# Only this test's settings reach the functions: never the AWS profile or keys of whoever runs the tests
BASE_ENV = {
    "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
    "AWS_ACCESS_KEY_ID": "testing", "AWS_SECRET_ACCESS_KEY": "testing", "AWS_SESSION_TOKEN": "testing",
    "AWS_DEFAULT_REGION": REGION, "AWS_REGION": REGION,
    "AWS_CONFIG_FILE": os.devnull, "AWS_SHARED_CREDENTIALS_FILE": os.devnull, "AWS_EC2_METADATA_DISABLED": "true",
    "NO_PROXY": "*", "PYTHONDONTWRITEBYTECODE": "1", "LAMBDA_TASK_ROOT": str(LAMBDA_DIR),
}


@pytest.fixture(scope="session")
def template():
    """The stack's template, from the CDK code as it is now (test/print-template.ts)."""
    output = subprocess.run(["npx", "ts-node", "--prefer-ts-exts", "test/print-template.ts"], cwd=REPO,
                            capture_output=True, text=True, timeout=300, check=True).stdout
    return json.loads(output)["Resources"]


@pytest.fixture(scope="session")
def aws_stand_in():
    server = ThreadedMotoServer(ip_address="127.0.0.1", port=0, verbose=False)
    server.start()
    host, port = server.get_host_and_port()
    yield f"http://{host}:{port}"
    server.stop()


@pytest.fixture(scope="session", autouse=True)
def last_run():
    LAST_RUN.mkdir(exist_ok=True)
    for old in LAST_RUN.glob("*.txt"):
        old.unlink()
    return LAST_RUN


class Account:
    """The stack deployed into the AWS stand-in: topics, alarms, secrets, an email inbox and the functions."""

    def __init__(self, template, endpoint, switchbot, pushover, name):
        self.template, self.endpoint, self.switchbot, self.pushover, self.name = template, endpoint, switchbot, pushover, name
        kwargs = dict(endpoint_url=endpoint, region_name=REGION, aws_access_key_id="testing", aws_secret_access_key="testing")
        self.sns, self.sqs = boto3.client("sns", **kwargs), boto3.client("sqs", **kwargs)
        self.ssm, self.cloudwatch = boto3.client("ssm", **kwargs), boto3.client("cloudwatch", **kwargs)
        self.refs, self.runs, self.log = {}, [], []
        self.extra_env = {}  # test settings for every run, such as TEST_SWITCHBOT_TIMEOUT
        suffix = re.sub(r"[^A-Za-z0-9]", "", name)[-40:]
        for logical_id, resource in template.items():
            if resource["Type"] == "AWS::SNS::Topic":
                self.refs[logical_id] = self.sns.create_topic(Name=f"NepenthesCDKStack-{logical_id}-{suffix}")["TopicArn"]
            elif resource["Type"] == "AWS::CloudWatch::Alarm":
                self.refs[logical_id] = f"NepenthesCDKStack-{logical_id}-{suffix}"
        self.functions = {logical_id: r["Properties"] for logical_id, r in template.items() if r["Type"] == "AWS::Lambda::Function"}
        # Which functions and inboxes each topic delivers to
        self.lambda_subscribers, self.inboxes = {}, {}
        for resource in template.values():
            if resource["Type"] != "AWS::SNS::Subscription":
                continue
            props = resource["Properties"]
            topic = self.refs[props["TopicArn"]["Ref"]]
            if props["Protocol"] == "lambda":
                self.lambda_subscribers.setdefault(topic, []).append(props["Endpoint"]["Fn::GetAtt"][0])
            elif props["Protocol"] == "email":
                # The owner's inbox: a queue that gets what the email would say
                url = self.sqs.create_queue(QueueName=f"inbox-{suffix}-{len(self.inboxes)}")["QueueUrl"]
                queue_arn = self.sqs.get_queue_attributes(QueueUrl=url, AttributeNames=["QueueArn"])["Attributes"]["QueueArn"]
                self.sns.subscribe(TopicArn=topic, Protocol="sqs", Endpoint=queue_arn, Attributes={"RawMessageDelivery": "false"})
                self.inboxes[topic] = url
        self.alarms = {logical_id: r["Properties"] for logical_id, r in template.items() if r["Type"] == "AWS::CloudWatch::Alarm"}
        for logical_id in self.alarms:
            self._put_alarm(logical_id)

    # --- set-up ---

    def logical(self, prefix):
        matches = [k for k in set(self.functions) | set(self.alarms) | set(self.refs) if k.startswith(prefix)]
        assert len(matches) == 1, (prefix, matches)
        return matches[0]

    def alarm_name(self, prefix):
        return self.refs[self.logical(prefix)]

    def _resolve(self, value):
        if isinstance(value, dict) and "Ref" in value:
            return self.refs[value["Ref"]]
        assert isinstance(value, str), f"template value the tests can't resolve: {value}"
        return value

    def _put_alarm(self, logical_id):
        props = self.alarms[logical_id]
        self.cloudwatch.put_metric_alarm(
            AlarmName=self.refs[logical_id], AlarmDescription=props.get("AlarmDescription", ""),
            AlarmActions=[self._resolve(a) for a in props.get("AlarmActions", [])],
            OKActions=[self._resolve(a) for a in props.get("OKActions", [])],
            EvaluationPeriods=props["EvaluationPeriods"], Threshold=props["Threshold"],
            ComparisonOperator=props["ComparisonOperator"],
            MetricName="Heartbeat", Namespace="NHomeZero", Statistic="Maximum", Period=900)

    def store_secrets(self, skip=()):
        for fn in self.functions.values():
            for key, name in fn.get("Environment", {}).get("Variables", {}).items():
                if key.endswith("_PARAM") and name not in skip:
                    value = {"/nepenthes/switchbot/token": stand_ins.TOKEN, "/nepenthes/switchbot/secret": stand_ins.SECRET,
                             "/nepenthes/pushover/app-token": stand_ins.PUSHOVER_TOKEN,
                             "/nepenthes/pushover/user-key": stand_ins.PUSHOVER_USER}[name]
                    self.ssm.put_parameter(Name=name, Value=value, Type="SecureString", Overwrite=True)

    def set_alarm_state(self, prefix, state, since=None):
        """Sets the alarm's state in the stand-in, and when it changed (CloudWatch keeps that in UTC)."""
        name = self.alarm_name(prefix)
        self.cloudwatch.set_alarm_state(AlarmName=name, StateValue=state, StateReason="set by the test")
        if since is not None:
            from moto.cloudwatch.models import cloudwatch_backends
            alarm = cloudwatch_backends[ACCOUNT][REGION].alarms[name]
            alarm.state_updated_timestamp = alarm.state_transitioned_timestamp = since.astimezone(datetime.timezone.utc)

    # --- what AWS does ---

    def alarm_changes(self, prefix, old, new, now, reason=None):
        """CloudWatch's message for an alarm that changes state, sent to its actions' topics and on to their
        subscribers, as CloudWatch and SNS would. The message is the one CloudWatch really sends for the page alarm
        (tests/test_alarm_formatter.py, REAL_MATH_ALARM), with this alarm's name, states and time."""
        from tests.test_alarm_formatter import REAL_MATH_ALARM
        logical_id = self.logical(prefix)
        props = self.alarms[logical_id]
        self.set_alarm_state(prefix, new, since=now)
        message = {
            **REAL_MATH_ALARM, "AlarmName": self.refs[logical_id], "AlarmDescription": props.get("AlarmDescription"),
            "AWSAccountId": ACCOUNT, "Region": "US West (Oregon)", "OldStateValue": old, "NewStateValue": new,
            "NewStateReason": reason or REAL_MATH_ALARM["NewStateReason"],
            "StateChangeTime": now.astimezone(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000+0000"),
            "AlarmArn": f"arn:aws:cloudwatch:{REGION}:{ACCOUNT}:alarm:{self.refs[logical_id]}",
        }
        if props.get("MetricName"):
            # A plain metric alarm (the functions' error alarms), as CloudWatch describes one
            message["Trigger"] = {
                "MetricName": props["MetricName"], "Namespace": props["Namespace"], "StatisticType": "Statistic",
                "Statistic": props["Statistic"].upper(), "Unit": None, "Period": props["Period"],
                "EvaluationPeriods": props["EvaluationPeriods"], "DatapointsToAlarm": props.get("DatapointsToAlarm", 1),
                "ComparisonOperator": props["ComparisonOperator"], "Threshold": float(props["Threshold"]),
                "TreatMissingData": props.get("TreatMissingData", "missing"), "EvaluateLowSampleCountPercentile": "",
                "Dimensions": [{"value": f"NepenthesCDKStack-{d['Value']['Ref']}", "name": d["Name"]} for d in props["Dimensions"]],
            }
        actions = props.get("AlarmActions", []) if new == "ALARM" else props.get("OKActions", []) if new == "OK" else []
        for action in actions:
            self.publish(self._resolve(action), json.dumps(message), f'{new}: "{self.refs[logical_id]}" in US West (Oregon)'[:100], now)

    def publish(self, topic_arn, message, subject, now):
        """SNS: the message goes to the topic's inboxes and to every function subscribed to it."""
        self.sns.publish(TopicArn=topic_arn, Message=message, **({"Subject": subject} if subject else {}))
        record = {"EventSource": "aws:sns", "EventVersion": "1.0",
                  "EventSubscriptionArn": f"{topic_arn}:00000000-0000-4000-8000-000000000000",
                  "Sns": {"Type": "Notification", "MessageId": "00000000-0000-4000-8000-000000000002",
                          "TopicArn": topic_arn, "Subject": subject, "Message": message,
                          "Timestamp": now.astimezone(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z"),
                          "SignatureVersion": "1", "Signature": "TEST", "SigningCertUrl": "https://example.com/cert.pem",
                          "UnsubscribeUrl": "https://example.com/unsubscribe", "MessageAttributes": {}}}
        for function in self.lambda_subscribers.get(topic_arn, []):
            self.deliver(function, {"Records": [record]}, now)

    def scheduled(self, now):
        """EventBridge: each schedule rule's input, sent to its target functions."""
        for resource in self.template.values():
            if resource["Type"] == "AWS::Events::Rule":
                for target in resource["Properties"]["Targets"]:
                    self.deliver(target["Arn"]["Fn::GetAtt"][0], json.loads(target["Input"]), now)

    def deliver(self, logical_id, event, now):
        """Lambda's asynchronous call, as SNS and EventBridge make it: a failed run is tried again as often as the
        function's EventInvokeConfig allows, and a run that still fails sets off the function's error alarm."""
        retries = next((r["Properties"].get("MaximumRetryAttempts", 2) for r in self.template.values()
                        if r["Type"] == "AWS::Lambda::EventInvokeConfig"
                        and r["Properties"]["FunctionName"] == {"Ref": logical_id}), 2)
        for _ in range(1 + retries):
            outcome = self.invoke(logical_id, event, now)
            if "errorType" not in outcome:
                return outcome
        for alarm_id, props in self.alarms.items():
            if props.get("MetricName") == "Errors" and {"Name": "FunctionName", "Value": {"Ref": logical_id}} in props.get("Dimensions", []):
                self.alarm_changes(alarm_id, "OK", "ALARM", now, reason="Threshold Crossed: 1 out of the last 1 datapoints "
                                   "[1.0 (01/01/27 00:00:00)] was greater than or equal to the threshold (1.0) "
                                   "(minimum 1 datapoint for OK -> ALARM transition).")
        return outcome

    def invoke(self, logical_id, event, now, timeout=None, env=None):
        props = self.functions[logical_id]
        variables = {k: self._resolve(v) for k, v in props.get("Environment", {}).get("Variables", {}).items()}
        run_env = {**BASE_ENV, **variables, "AWS_ENDPOINT_URL": self.endpoint, "STAND_IN_SWITCHBOT": self.switchbot.url,
                   "STAND_IN_PUSHOVER": self.pushover.url, "TEST_NOW": now.isoformat(),
                   "AWS_LAMBDA_FUNCTION_NAME": f"NepenthesCDKStack-{logical_id}", **self.extra_env, **(env or {})}
        call = {"handler": props["Handler"], "event": event, "timeout": timeout or props["Timeout"]}
        done = subprocess.run([sys.executable, "-I", str(HERE / "lambda_runner.py")], input=json.dumps(call),
                              capture_output=True, text=True, env=run_env, timeout=300, cwd=LAMBDA_DIR)
        assert done.stdout.strip(), f"{logical_id} printed nothing. Its log:\n{done.stderr}"
        outcome = json.loads(done.stdout.strip().splitlines()[-1])
        run = {"function": logical_id, "handler": props["Handler"], "outcome": outcome, "log": done.stderr}
        self.runs.append(run)
        self.log.append(f"--- {props['Handler']} ({logical_id}) at {now:%Y-%m-%d %H:%M} JST\n"
                        f"{json.dumps(outcome, indent=1, default=str)}\n{done.stderr}")
        return outcome

    # --- what came out ---

    def emails(self):
        """What the owner would get by email: (subject, body), oldest first."""
        mail = []
        for url in self.inboxes.values():
            while True:
                got = self.sqs.receive_message(QueueUrl=url, MaxNumberOfMessages=10).get("Messages", [])
                if not got:
                    break
                for message in got:
                    body = json.loads(message["Body"])
                    mail.append((body.get("Subject"), body["Message"]))
                    self.sqs.delete_message(QueueUrl=url, ReceiptHandle=message["ReceiptHandle"])
        self._emails = getattr(self, "_emails", []) + mail
        return self._emails

    def runs_of(self, prefix):
        return [run for run in self.runs if run["function"].startswith(prefix)]

    def save(self):
        """Writes what the owner would have seen, for reading after the run."""
        lines = [f"# {self.name}", ""]
        for subject, body in self.emails():
            lines += ["## Email", f"Subject: {subject}", "", body, ""]
        for message in self.pushover.messages():
            shown = {k: v for k, v in message.items() if k not in ("token", "user")}
            lines += ["## Pushover", json.dumps(shown, indent=1, ensure_ascii=False), ""]
        lines += ["## SwitchBot commands"] + [f"{plug}: {command}" for plug, command in self.switchbot.commands()] + [""]
        lines += ["## Function runs and their logs", *self.log]
        (LAST_RUN / f"{self.name}.txt").write_text("\n".join(lines))


@pytest.fixture
def account(template, aws_stand_in, request):
    switchbot, pushover = stand_ins.SwitchBot(), stand_ins.Pushover()
    acct = Account(template, aws_stand_in, switchbot, pushover, request.node.name)
    acct.store_secrets()
    for prefix in ("NHeartbeatPowerOnAlarm", "NLoopSilentAlarm", "NHomeHeartbeatMissingAlarm"):
        acct.set_alarm_state(prefix, "OK")
    yield acct
    acct.save()
    # No key may show in anything the owner or the logs see
    seen = "\n".join(acct.log) + json.dumps(acct.emails()) + json.dumps(
        [{k: v for k, v in m.items() if k not in ("token", "user")} for m in pushover.messages()])
    for secret in (stand_ins.TOKEN, stand_ins.SECRET, stand_ins.PUSHOVER_TOKEN, stand_ins.PUSHOVER_USER):
        assert secret not in seen, "a key got into a log, an email or a notification"
    switchbot.stop()
    pushover.stop()


def jst(day, hour, minute=0):
    return datetime.datetime(2027, 1, day, hour, minute, tzinfo=JST)

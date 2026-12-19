import os

os.environ.setdefault("AWS_DEFAULT_REGION", "us-west-2")
os.environ.setdefault("QUIET_START_HOUR", "23")
os.environ.setdefault("QUIET_END_HOUR", "10")
os.environ.setdefault("ALARM_TOPIC_ARN", "arn:topic:alarm")

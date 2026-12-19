"""The stack's secrets, read from SSM Parameter Store when a function runs.

The stack gives each function only the parameters' names (environment variables ending in _PARAM), so the values
are never in the repo, the CloudFormation template or the function's configuration. A value is kept for 10 minutes,
so a changed parameter is used within that time without a deploy.
"""
import os
import time

import boto3

MAX_AGE_SECONDS = 600

_cache = {}
_ssm = None


def get_secret(env_name):
    """Value of the SecureString parameter whose name is in the environment variable env_name."""
    global _ssm
    name = os.environ[env_name]
    cached = _cache.get(name)
    if cached and time.monotonic() - cached[1] < MAX_AGE_SECONDS:
        return cached[0]
    if _ssm is None:
        _ssm = boto3.client("ssm")
    value = _ssm.get_parameter(Name=name, WithDecryption=True)["Parameter"]["Value"]
    _cache[name] = (value, time.monotonic())
    return value

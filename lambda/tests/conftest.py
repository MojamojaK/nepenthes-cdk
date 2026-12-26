import os

os.environ.setdefault("AWS_DEFAULT_REGION", "us-west-2")
os.environ.setdefault("QUIET_START_HOUR", "23")
os.environ.setdefault("QUIET_END_HOUR", "11")
os.environ.setdefault("ALARM_TOPIC_ARN", "arn:topic:alarm")
os.environ.setdefault("SB_TOKEN_PARAM", "/test/switchbot/token")
os.environ.setdefault("SB_SECRET_KEY_PARAM", "/test/switchbot/secret")
os.environ.setdefault("PUSHOVER_API_KEY_PARAM", "/test/pushover/app-token")
os.environ.setdefault("PAGEE_USER_KEY_PARAM", "/test/pushover/user-key")

import pytest


@pytest.fixture(autouse=True)
def fake_secrets(request):
    """Every test sees "value of <parameter name>" instead of reaching SSM, except the tests of secrets_store itself."""
    if request.module.__name__.endswith("test_secrets_store"):
        yield
        return
    from unittest.mock import patch
    fake = lambda env_name: f"value of {os.environ[env_name]}"
    with patch("secrets_store.get_secret", side_effect=fake), \
         patch("nepenthes_pi_plug_on.get_secret", side_effect=fake), \
         patch("nepenthes_pushover.get_secret", side_effect=fake), \
         patch("nepenthes_safe_off.get_secret", side_effect=fake):
        yield

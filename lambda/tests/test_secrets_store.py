import os
from unittest.mock import MagicMock, patch

import pytest

import secrets_store


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    monkeypatch.setattr(secrets_store, "_cache", {})
    monkeypatch.setattr(secrets_store, "_ssm", None)
    monkeypatch.setenv("SOME_KEY_PARAM", "/test/some/key")


def _client(value="secret-value"):
    client = MagicMock()
    client.get_parameter.return_value = {"Parameter": {"Value": value}}
    return client


def test_reads_the_named_parameter_decrypted():
    client = _client()
    with patch("secrets_store.boto3.client", return_value=client) as make:
        assert secrets_store.get_secret("SOME_KEY_PARAM") == "secret-value"
    make.assert_called_once_with("ssm")
    client.get_parameter.assert_called_once_with(Name="/test/some/key", WithDecryption=True)


def test_keeps_the_value_for_ten_minutes():
    client = _client()
    with patch("secrets_store.boto3.client", return_value=client), patch("secrets_store.time.monotonic") as clock:
        clock.return_value = 1000.0
        secrets_store.get_secret("SOME_KEY_PARAM")
        clock.return_value = 1000.0 + secrets_store.MAX_AGE_SECONDS - 1
        secrets_store.get_secret("SOME_KEY_PARAM")
        assert client.get_parameter.call_count == 1


def test_reads_again_after_ten_minutes():
    client = _client()
    with patch("secrets_store.boto3.client", return_value=client), patch("secrets_store.time.monotonic") as clock:
        clock.return_value = 1000.0
        secrets_store.get_secret("SOME_KEY_PARAM")
        client.get_parameter.return_value = {"Parameter": {"Value": "rotated"}}
        clock.return_value = 1000.0 + secrets_store.MAX_AGE_SECONDS
        assert secrets_store.get_secret("SOME_KEY_PARAM") == "rotated"
        assert client.get_parameter.call_count == 2


def test_missing_parameter_name_fails():
    with pytest.raises(KeyError):
        secrets_store.get_secret("NOT_SET_PARAM")

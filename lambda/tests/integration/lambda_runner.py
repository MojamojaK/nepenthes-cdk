"""Runs one Lambda handler the way the Lambda runtime does: in a process of its own, a cold start each time, with the
function's environment from the synthesized template, an event, and a context that counts its time down.

Only for the integration tests. Before the handler is imported, it
- blocks every network connection that doesn't go to this machine (and says so), and
- sends the requests for SwitchBot and Pushover to the local stand-ins instead of the internet.
boto3 goes to the local AWS stand-in through AWS_ENDPOINT_URL. The clock and the SwitchBot timeouts can be set for
a test. None of this is in the functions' code, so none of it can be switched on in AWS.

Input on stdin: {"handler": "module.function", "event": {...}, "timeout": seconds}. Output: one JSON line on stdout,
{"result": ...} or {"errorType": ..., "errorMessage": ...}, as Lambda reports them. Logs go to stderr.
"""
import datetime
import importlib
import ipaddress
import json
import logging
import os
import socket
import sys
import time
import uuid

LOCAL_NAMES = {"localhost", "127.0.0.1", "::1"}


class NetworkBlocked(PermissionError):
    pass


def block_network():
    real_connect, real_connect_ex, real_getaddrinfo = socket.socket.connect, socket.socket.connect_ex, socket.getaddrinfo

    def check(sock, address):
        if sock.family in (socket.AF_INET, socket.AF_INET6):
            host = address[0]
            try:
                local = ipaddress.ip_address(host).is_loopback
            except ValueError:
                local = host in LOCAL_NAMES
            if not local:
                raise NetworkBlocked(f"network blocked in tests: {host}")

    def connect(sock, address):
        check(sock, address)
        return real_connect(sock, address)

    def connect_ex(sock, address):
        check(sock, address)
        return real_connect_ex(sock, address)

    def getaddrinfo(host, *args, **kwargs):
        if host is not None and str(host) not in LOCAL_NAMES:
            raise NetworkBlocked(f"network blocked in tests: {host}")
        return real_getaddrinfo(host, *args, **kwargs)

    socket.socket.connect, socket.socket.connect_ex, socket.getaddrinfo = connect, connect_ex, getaddrinfo


def redirect_outside_apis():
    """Send SwitchBot's and Pushover's requests to the stand-ins, keeping path, headers and body as they are."""
    import requests.adapters

    targets = {"https://api.switch-bot.com": os.environ["STAND_IN_SWITCHBOT"],
               "https://api.pushover.net": os.environ["STAND_IN_PUSHOVER"]}
    real_send = requests.adapters.HTTPAdapter.send

    def send(adapter, request, **kwargs):
        for real, stand_in in targets.items():
            if request.url.startswith(real + "/"):
                request.url = stand_in + request.url[len(real):]
        return real_send(adapter, request, **kwargs)

    requests.adapters.HTTPAdapter.send = send


def set_for_test(module_names):
    """The test's clock (TEST_NOW, ISO time) and SwitchBot timeouts (TEST_SWITCHBOT_TIMEOUT, "connect,read")."""
    modules = [sys.modules[name] for name in module_names if name in sys.modules]
    if os.environ.get("TEST_NOW"):
        now = datetime.datetime.fromisoformat(os.environ["TEST_NOW"])
        for module in modules:
            if hasattr(module, "now_jst"):
                module.now_jst = lambda: now
    if os.environ.get("TEST_SWITCHBOT_TIMEOUT"):
        timeout = tuple(float(x) for x in os.environ["TEST_SWITCHBOT_TIMEOUT"].split(","))
        for module in modules:
            if hasattr(module, "TIMEOUT"):
                module.TIMEOUT = timeout
        sys.modules["switchbot"].ATTEMPT_SECONDS = 2 * sum(timeout)


class Context:
    def __init__(self, name, timeout):
        self.function_name = name
        self.aws_request_id = str(uuid.uuid4())
        self._ends = time.monotonic() + timeout

    def get_remaining_time_in_millis(self):
        return max(0, int((self._ends - time.monotonic()) * 1000))


def main():
    call = json.loads(sys.stdin.read())
    block_network()
    if call.get("probe"):
        # Shows that the guard works: each of these must be refused
        results = {}
        for host, port in call["probe"]:
            try:
                socket.create_connection((host, port), timeout=2).close()
                results[f"{host}:{port}"] = "connected"
            except NetworkBlocked as error:
                results[f"{host}:{port}"] = str(error)
            except OSError as error:
                results[f"{host}:{port}"] = f"other error: {error}"
        print(json.dumps({"result": results}))
        return
    redirect_outside_apis()
    logging.basicConfig(stream=sys.stderr, level=logging.WARNING, format="%(levelname)s %(name)s %(message)s")
    module_name, function_name = call["handler"].rsplit(".", 1)
    sys.path.insert(0, os.environ["LAMBDA_TASK_ROOT"])
    module = importlib.import_module(module_name)
    set_for_test(list(sys.modules))
    handler = getattr(module, function_name)
    context = Context(module_name, call["timeout"])
    try:
        result = handler(call["event"], context)
    except Exception as error:
        logging.getLogger("runner").exception("Function failed")
        print(json.dumps({"errorType": type(error).__name__, "errorMessage": str(error)}))
        return
    print(json.dumps({"result": result}, default=str))


if __name__ == "__main__":
    main()

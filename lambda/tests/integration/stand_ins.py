"""Local stand-ins for SwitchBot's API (v1.1) and Pushover's message API, each an HTTP server on a spare port.

Their replies have the shape of the real ones, as the APIs' documentation gives them and as the functions' unit
tests already expect; they were not recorded from the real services (that would need the live keys). What differs
from the real thing: only the calls the functions make are answered, and the devices are made up.

Each stand-in keeps every request it got, and a test can make a device refuse, hang or disappear.
"""
import base64
import hashlib
import hmac
import json
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

TOKEN = "test-switchbot-token"
SECRET = "test-switchbot-secret"
PUSHOVER_TOKEN = "test-pushover-app-token"
PUSHOVER_USER = "test-pushover-user-key"

# The real account's plugs by name; ids are made up
PLUGS = ["N. Pi", "N. Peltier Upper", "N. Peltier Lower", "N. UV", "N. Heater", "N. Pump", "N. Fan", "N. Fogger"]


class _Server(ThreadingHTTPServer):
    daemon_threads = True


class StandIn:
    def __init__(self):
        self.requests = []
        self._lock = threading.Lock()
        stand_in = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _reply(self, status, body):
                data = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                stand_in._handle(self, "GET")

            def do_POST(self):
                stand_in._handle(self, "POST")

        self._server = _Server(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self._server.server_address[1]}"
        threading.Thread(target=self._server.serve_forever, daemon=True).start()

    def stop(self):
        self._server.shutdown()
        self._server.server_close()

    def _handle(self, request, method):
        length = int(request.headers.get("Content-Length") or 0)
        body = request.rfile.read(length).decode() if length else ""
        entry = {"method": method, "path": request.path, "headers": dict(request.headers), "body": body}
        with self._lock:
            self.requests.append(entry)
        status, reply = self.answer(entry)
        request._reply(status, reply)


class SwitchBot(StandIn):
    def __init__(self):
        self.ids = {name: f"TESTID{i:02d}" for i, name in enumerate(PLUGS)}
        self.refuse = set()   # plug names whose commands get statusCode 190
        self.hang = set()     # plug names whose commands never get an answer in time
        self.offline = False  # the device list fails too
        super().__init__()

    def commands(self):
        """(plug name, command) for every command that reached the stand-in, in order."""
        names = {device_id: name for name, device_id in self.ids.items()}
        sent = []
        for entry in self.requests:
            if entry["path"].endswith("/commands"):
                device_id = entry["path"].split("/")[3]
                sent.append((names.get(device_id, device_id), json.loads(entry["body"])["command"]))
        return sent

    def _signed(self, headers):
        token, t, nonce, sign = (headers.get(k) for k in ("Authorization", "t", "nonce", "sign"))
        if token != TOKEN or not (t and nonce and sign):
            return False
        expected = base64.b64encode(hmac.new(SECRET.encode(), f"{token}{t}{nonce}".encode(), hashlib.sha256).digest())
        return hmac.compare_digest(expected.decode(), sign)

    def answer(self, entry):
        if not self._signed(entry["headers"]):
            return 401, {"message": "Unauthorized"}
        if self.offline:
            return 500, {"statusCode": 500, "message": "Internal server error"}
        if entry["method"] == "GET" and entry["path"] == "/v1.1/devices":
            devices = [{"deviceId": device_id, "deviceName": name, "deviceType": "Plug Mini (JP)",
                        "enableCloudService": True, "hubDeviceId": ""} for name, device_id in self.ids.items()]
            # Other kinds of device in the same account, with fewer fields
            devices.append({"deviceId": "TESTHUB", "deviceName": "Hub 2", "deviceType": "Hub 2", "hubDeviceId": ""})
            devices.append({"deviceId": "TESTMETER", "deviceType": "Meter"})
            return 200, {"statusCode": 100, "body": {"deviceList": devices, "infraredRemoteList": []}, "message": "success"}
        if entry["method"] == "POST" and entry["path"].endswith("/commands"):
            name = next((n for n, i in self.ids.items() if i == entry["path"].split("/")[3]), None)
            if name is None:
                return 200, {"statusCode": 152, "body": {}, "message": "device not found"}
            if name in self.hang:
                time.sleep(3)
            if name in self.refuse:
                return 200, {"statusCode": 190, "body": {}, "message": "Device internal error due to device states not synchronized with server"}
            return 200, {"statusCode": 100, "body": {"items": [{"deviceID": entry["path"].split("/")[3], "code": 100,
                                                                 "status": {"isDelay": False}, "message": "success"}]},
                         "message": "success"}
        return 404, {"message": "Not Found"}


class Pushover(StandIn):
    def __init__(self):
        self.refuse = False
        super().__init__()

    def messages(self):
        return [dict(urllib.parse.parse_qsl(entry["body"])) for entry in self.requests]

    def answer(self, entry):
        form = dict(urllib.parse.parse_qsl(entry["body"]))
        if self.refuse or form.get("user") != PUSHOVER_USER:
            return 400, {"user": "invalid", "errors": ["user identifier is not a valid user, group, or subscribed user key"],
                         "status": 0, "request": "00000000-0000-4000-8000-000000000000"}
        if form.get("token") != PUSHOVER_TOKEN:
            return 400, {"token": "invalid", "errors": ["application token is invalid"], "status": 0,
                         "request": "00000000-0000-4000-8000-000000000000"}
        return 200, {"status": 1, "request": "00000000-0000-4000-8000-000000000001"}

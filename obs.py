"""OBS Studio link: recording / streaming state and scene, over OBS's own WebSocket server (protocol v5)."""
import base64
import hashlib
import json
import os
import time

from PySide6.QtCore import QObject, QTimer, QUrl, Signal
from PySide6.QtWebSockets import QWebSocket

CONFIG = os.path.join(os.environ.get("APPDATA", ""), "obs-studio", "plugin_config", "obs-websocket", "config.json")
SUBSCRIBE = (1 << 2) | (1 << 6)   # Scenes and Outputs events


def obs_installed():
    return os.path.isdir(os.path.join(os.environ.get("APPDATA", ""), "obs-studio"))


def obs_config():
    """(port, password or None) from OBS's WebSocket settings, or None when OBS hasn't saved any."""
    try:
        with open(CONFIG, encoding="utf-8") as f:
            cfg = json.load(f)
    except (OSError, ValueError):
        return None
    return int(cfg.get("server_port", 4455)), (cfg.get("server_password") if cfg.get("auth_required") else None)


def auth_string(password, salt, challenge):
    b64 = lambda raw: base64.b64encode(hashlib.sha256(raw.encode()).digest()).decode()
    return b64(b64(password + salt) + challenge)


class OBSLink(QObject):
    changed = Signal()

    def __init__(self):
        super().__init__()
        self.ws = QWebSocket()
        self.ws.textMessageReceived.connect(self.on_message)
        self.ws.disconnected.connect(self.on_closed)
        self.retry = QTimer(self, singleShot=True, interval=10000, timeout=self.open)
        self.port, self.password, self.wanted = 4455, None, False
        self.reset()

    def reset(self):
        self.connected, self.status = False, "Not connected"
        self.rec_since = self.live_since = None
        self.scene = ""

    def start(self, port, password):
        self.port, self.password, self.wanted = port, password or None, True
        self.ws.abort()
        self.open()

    def stop(self):
        self.wanted = False
        self.retry.stop()
        self.ws.abort()
        self.reset()
        self.changed.emit()

    def open(self):
        if self.wanted:
            self.status = "Connecting…"
            self.ws.open(QUrl(f"ws://127.0.0.1:{self.port}"))

    def on_closed(self):
        if not self.connected and self.wanted and self.status == "Connecting…":
            self.status = "OBS isn't running, or its WebSocket server is off"
        was = self.rec_since or self.live_since
        self.connected, self.rec_since, self.live_since = False, None, None
        if was or self.status == "Connected":
            self.status = "Not connected"
        if self.wanted:
            self.retry.start()
        self.changed.emit()

    def request(self, kind):
        if self.connected:
            self.send(6, {"requestType": kind, "requestId": kind})

    def send(self, op, d):
        self.ws.sendTextMessage(json.dumps({"op": op, "d": d}))

    def on_message(self, text):
        try:
            msg = json.loads(text)
            op, d = msg["op"], msg.get("d", {})
        except (ValueError, KeyError, TypeError):
            return
        if op == 0:   # Hello
            ident = {"rpcVersion": 1, "eventSubscriptions": SUBSCRIBE}
            a = d.get("authentication")
            if a:
                if not self.password:
                    self.status = "OBS needs a password"
                    self.wanted = False
                    self.ws.close()
                    return
                ident["authentication"] = auth_string(self.password, a["salt"], a["challenge"])
            self.send(1, ident)
        elif op == 2:   # Identified
            self.connected, self.status = True, "Connected"
            for n, req in enumerate(("GetRecordStatus", "GetStreamStatus", "GetCurrentProgramScene")):
                self.send(6, {"requestType": req, "requestId": str(n)})
        elif op == 5:   # event
            kind, data = d.get("eventType"), d.get("eventData", {})
            if kind == "RecordStateChanged":
                self.rec_since = (self.rec_since or time.time()) if data.get("outputActive") else None
            elif kind == "StreamStateChanged":
                self.live_since = (self.live_since or time.time()) if data.get("outputActive") else None
            elif kind == "CurrentProgramSceneChanged":
                self.scene = data.get("sceneName", "")
        elif op == 7:   # request response
            kind, data = d.get("requestType"), d.get("responseData") or {}
            since = time.time() - data.get("outputDuration", 0) / 1000 if data.get("outputActive") else None
            if kind == "GetRecordStatus":
                self.rec_since = since
            elif kind == "GetStreamStatus":
                self.live_since = since
            elif kind == "GetCurrentProgramScene":
                self.scene = data.get("sceneName") or data.get("currentProgramSceneName", "")
        self.changed.emit()


if __name__ == "__main__":
    # the four steps of the obs-websocket protocol doc, spelled out, on its Hello example values
    pw, salt, challenge = ("supersecretpassword", "lM1GncleQOaCu9lT1yeUZhFYnqhsLLP1G5lAGo3ixaI=",
                           "+IxH4CnCiqpX1rM9scsNynZzbOe4KhDeYcTNS3PDaeY=")
    secret = base64.b64encode(hashlib.sha256((pw + salt).encode("utf-8")).digest()).decode("ascii")
    want = base64.b64encode(hashlib.sha256((secret + challenge).encode("utf-8")).digest()).decode("ascii")
    assert auth_string(pw, salt, challenge) == want and len(want) == 44
    print("OBS OK")

"""Strictly local fixtures. All model operations end at a synthetic subprocess."""
import http.client
import json
from pathlib import Path
import secrets
import socket
import subprocess
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from bridge import server as s
from bridge.runtime_config import load_config


def until(predicate, seconds=2):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        value = predicate()
        if value:
            return value
        time.sleep(.005)
    raise AssertionError("condition not reached")


class Local(unittest.TestCase):
    def replace(self, obj, name, *args, **kw):
        ctx = patch.object(obj, name, *args, **kw)
        value = ctx.start()
        self.addCleanup(ctx.stop)
        return value

    def setUp(self):
        env = patch.dict("os.environ", {"PATH": "/usr/bin:/bin", "LANG": "C"}, clear=True)
        env.start()
        self.addCleanup(env.stop)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name).resolve()
        self.calls = []
        self.answer = "完成"
        self.replace(s, "find_cli_binary", lambda engine: "fake-" + engine)
        self.replace(s, "codex_models_cache_path", lambda: self.path / "models")
        self.runner = self.replace(subprocess, "run", side_effect=self.fake)
        self.configure()
        self.addCleanup(lambda: self.jobs.close())

    def configure(self, **env):
        if hasattr(self, "jobs"):
            self.jobs.close()
        cfg = load_config(dict({"BRIDGE_SANDBOX_DIR": str(self.path / "sandbox")}, **env))
        self.jobs = s.configure(cfg)
        self.cfg = cfg

    def fake(self, args, **kw):
        if not args[0].startswith("fake-") or kw.get("shell") is not False:
            raise AssertionError("Unexpected execution")
        if args[1] == "--help":
            text = "--input-format text, stream-json\n--output-format text, stream-json\n--print-timeout"
        elif args[1] == "models":
            text = ("grok-4.7-low - Model\nclaude-5 - Other" if args[0] == "fake-grok"
                    else "gemini-test-low\tModel\nsolo\tStandalone")
        else:
            self.calls.append(args)
            text = self.answer() if callable(self.answer) else self.answer
            if args[0] == "fake-gpt":
                Path(args[args.index("-o")+1]).write_text(text)
                text = "untrusted banner"
        return subprocess.CompletedProcess(args, 0, text, "")

    def listen(self):
        try:
            self.http = s.SafeThreadingHTTPServer(("127.0.0.1", 0), s.BridgeHandler)
        except PermissionError:
            # Restricted offline hosts can still exercise HTTP framing end to end.
            self.http = None
        else:
            self.addCleanup(self.http.server_close)
            thread = threading.Thread(target=self.http.serve_forever, args=(.01,), daemon=True)
            thread.start()
            self.addCleanup(thread.join, 2)
            self.addCleanup(self.http.shutdown)
        self.port = self.http.server_port if self.http else self.cfg.port
        self.headers = {"X-Job-Key": secrets.token_urlsafe(32)}
        self.body = {"engine": "gpt", "messages": [{"role": "user", "content": "synthetic"}]}

    def connect(self):
        if self.http:
            return socket.create_connection(self.http.server_address, 3)
        client, peer = socket.socketpair()
        client.settimeout(3)

        def serve():
            with peer:
                s.BridgeHandler(peer, ("127.0.0.1", 0), None)
        thread = threading.Thread(target=serve, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 1)
        return client

    def request(self, method="GET", path="/health", body=None, headers=None):
        conn = http.client.HTTPConnection('127.0.0.1', self.port, timeout=3)
        conn.sock = self.connect()
        try:
            if body is not None and not isinstance(body, bytes):
                body = json.dumps(body).encode()
            headers = dict(headers or {})
            if method == "POST":
                headers.setdefault("Content-Type", "application/json")
            try:
                conn.request(method, path, body, headers)
            except BrokenPipeError:
                # An early header rejection may close before the body write.
                pass
            response = conn.getresponse()
            raw = response.read()
            data = json.loads(raw) if raw and response.getheader("Content-Type", "").startswith("application/json") else raw
            return response.status, data, response.headers
        finally:
            conn.close()

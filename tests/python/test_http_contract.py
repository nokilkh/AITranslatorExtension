import subprocess
import contextlib
import io
import json
from unittest.mock import patch

from support import Local, s

CHAT = "/v1/chat/completions"


class Http(Local):
    def setUp(self):
        super().setUp()
        self.listen()

    def test_empty_environment_reaches_serve_forever_without_live_services(self):
        with (patch.dict(s.os.environ, {}, clear=True),
              patch.object(s, "SafeThreadingHTTPServer") as listener,
              patch.object(s, "management_socket") as management,
              patch.object(s.threading, "Thread") as thread,
              patch.object(s.threading, "excepthook"),
              contextlib.redirect_stdout(io.StringIO())):
            s.main()
            listener.assert_called_once_with(("127.0.0.1", 8787), s.BridgeHandler)
            listener.return_value.serve_forever.assert_called_once_with()
            management.assert_called_once_with(s.CONFIG, None, s.readiness)
            self.assertEqual(s.CONFIG.auth.mode, "compatible")
            self.assertIsNone(s.CONFIG.auth.digest)
            self.assertFalse(s.CONFIG.require_verified_no_tools)
            thread.return_value.start.assert_called()
            self.runner.assert_not_called()

    def test_M05_sync_JSON_SSE_headers(self):
        status, payload, headers = self.request("POST", CHAT, self.body)
        self.assertEqual(status, 200)
        self.assertEqual(payload["choices"][0]["message"]["content"], "完成")
        self.assertEqual(headers["X-Bridge-Cache"], "MISS")
        for key in ["X-Bridge-Engine", "X-Bridge-Effort", "X-Bridge-Fast", "Server-Timing"]:
            self.assertTrue(headers[key])
        status, raw, headers = self.request("POST", "/chat/completions", dict(self.body, stream=True))
        self.assertEqual((status, headers["X-Bridge-Cache"]), (200, "HIT"))
        self.assertTrue(raw.endswith(b"data: [DONE]\n\n"))
        chunks = [json.loads(line[6:]) for line in raw.splitlines() if line and b"[DONE]" not in line]
        self.assertEqual([c["object"] for c in chunks], ["chat.completion.chunk"] * 3)
        self.assertEqual(chunks[1]["choices"][0]["delta"]["content"], "完成")
        self.assertEqual(chunks[2]["choices"][0]["finish_reason"], "stop")
        self.assertEqual(len(self.calls), 1)

    def test_H04_M13_grok_translation_in_a_workspace_requiring_trust(self):
        model = "grok-4.7-low-fast"

        def cursor(args, **kw):
            if args == ["fake-grok", "models"]:
                return subprocess.CompletedProcess(args, 0, model + " - Model", "")
            if "--trust" not in args:
                return subprocess.CompletedProcess(args, 1, "", "Workspace Trust Required")
            return self.fake(args, **kw)

        self.runner.side_effect = cursor
        body = dict(self.body, engine="grok", model=model)
        status, payload, headers = self.request("POST", CHAT, body)
        self.assertEqual((status, payload.get("error", {}).get("code")), (200, None))
        self.assertEqual(headers["X-Bridge-Engine"], "grok")
        self.assertEqual(payload["model"], model)
        self.assertEqual(payload["choices"][0]["message"]["content"], "完成")
        self.assertEqual(len(self.calls), 1)

    def test_H03_H04_M05_health_contract_and_aliases(self):
        status, payload, _ = self.request(path="/health?refresh=1")
        self.assertEqual((status, payload["protocol_version"]), (200, 2))
        self.assertEqual(payload["instance_id"], self.request()[1]["instance_id"])
        self.assertTrue(payload["capabilities"]["jobs_v1"])
        self.assertEqual(payload["limits"]["agy_max_prompt_bytes"], 131072)
        self.assertNotIn("fake-", json.dumps(payload))
        for engine, binary in zip(("gpt", "agy", "grok"), ("codex", "agy", "cursor-agent")):
            info = payload["clis"][engine]
            self.assertTrue(info["available"])
            self.assertEqual(info["bin"], binary)
            self.assertFalse(info["tools_disabled_verified"])
            self.assertIn("no_tools_unverified", info["capability_notes"])
            self.assertEqual("trust_empty_workspace_only" in info["capability_notes"], engine == "grok")
            self.assertEqual(info["read_only_enforced"], engine == "gpt")
        self.assertEqual(payload["clis"]["grok"]["sandbox_mode"], "sandbox-ask")
        self.assertEqual(payload["clis"]["grok"]["input_transport"], "stdin")
        for path in ("/models", "/v1/models"):
            data = self.request(path=path)[1]
            self.assertEqual([m["id"] for m in data["groups"]["grok"]], ["grok-4.7-low"])
        self.configure(BRIDGE_REQUIRE_VERIFIED_NO_TOOLS="1")
        self.runner.reset_mock()
        blocked = self.request()[1]["clis"].values()
        self.assertFalse(any(c["available"] for c in blocked))
        self.assertTrue(all("verification_required" in c["capability_notes"] for c in blocked))
        self.assertFalse(any("trust_empty_workspace_only" in c["capability_notes"] for c in blocked))
        self.assertEqual(self.request("POST", CHAT, self.body)[0], 503)
        self.assertEqual(self.runner.call_count, 0)

    def test_H03_M24_no_external_text_in_errors_or_logs(self):
        marker = "SECRET_SYNTHETIC"
        self.runner.side_effect = RuntimeError("/fake/" + marker)
        output = io.StringIO()
        with contextlib.redirect_stderr(output), contextlib.redirect_stdout(output):
            for method, path, body, expected in [
                ("GET", "/" + marker, None, 404), ("PUT", "/" + marker, None, 400),
                ("POST", CHAT, dict(self.body, model=marker + "!"), 400),
                ("POST", CHAT + "?" + marker, self.body, 502)]:
                status, data, _ = self.request(method, path, body)
                self.assertEqual(status, expected)
                self.assertEqual(set(data["error"]), {"type", "code", "message", "retryable"})
                self.assertNotIn(marker, json.dumps(data))
        self.assertNotIn(marker, output.getvalue())
        self.assertNotIn("Traceback", output.getvalue())

    def test_H03_disconnects_no_second_response(self):
        handler = object.__new__(s.BridgeHandler)
        handler.wfile = io.BytesIO()
        handler.close_connection = False
        with patch.object(handler.wfile, "write", side_effect=BrokenPipeError("synthetic")):
            self.assertFalse(handler.safe_write(b"test"))
            self.assertTrue(handler.close_connection)
        with patch.object(handler.wfile, "flush", side_effect=ConnectionResetError()):
            self.assertFalse(handler.safe_flush())

    def test_M18_M24_invalid_json_and_fields(self):
        for value in [b"\xff", b'{"x":NaN}', b'{"x":1e1000}', b'{"messages":[{"role": "user", "content":"\\ud800"}]}',
                      [], {}, {"messages": [None]}, {"messages": [{"role": "user", "content": ["valid", {"type": "image"}]}]},
                      {"messages": [{"role": "user", "content": [{}]}]}, {"messages": [{"role": "user", "content": 3}]},
                      dict(self.body, fast="flase"), dict(self.body, stream=1), dict(self.body, cli="agy"),
                      dict(self.body, temperature=True), dict(self.body, reasoning_effort="high", effort="low")]:
            with self.subTest(value=value):
                self.assertEqual(self.request("POST", CHAT, value)[0], 400)
        self.assertFalse(self.calls)
        valid = {"engine": "gpt", "messages": [{"role": "user", "content": ["a", {"type": "text", "text": "b"}]}]}
        self.assertEqual(self.request("POST", CHAT, valid)[0], 200)

    def test_M18_request_framing(self):
        for method, header, status in [
                ("POST", "Content-Length: -1", 400), ("POST", "Content-Length: ", 400),
                ("POST", "Content-Length: 2\r\nContent-Length: 2", 400),
                ("POST", "Content-Length: " + "9"*5000, 413), ("POST", "Content-Length: 2097153", 413),
                ("GET", "Content-Length: 1", 400), ("OPTIONS", "Transfer-Encoding:", 400),
                ("POST", "Transfer-Encoding: chunked", 400), ("DELETE", "Content-Length: 2", 400),
                ("GET", "Origin: null\r\nOrigin: null", 403)]:
            with self.subTest(method=method, status=status), self.connect() as client:
                client.sendall(f"{method} {CHAT} HTTP/1.1\r\nHost: localhost:{self.port}\r\n{header}\r\n\r\n".encode())
                response = client.makefile("rb")
                with response:
                    raw = response.read()
                self.assertIn(f" {status} ".encode(), raw)
                self.assertIn(b"Connection: close", raw)


    def test_H03_rotation_and_foreign_files(self):

        import os
        import stat
        import time
        from bridge.safe_log import make_handler, safe_log, LOGGER
        from contextlib import closing
        folder = self.path / "audit"
        with closing(make_handler(folder)) as handler:
            handler.maxBytes = 180
            LOGGER.addHandler(handler)
            try:
                for _ in range(8):
                    self.request(path="/health?synthetic_marker")
                safe_log("synthetic_marker", route="synthetic_marker")
            finally:
                LOGGER.removeHandler(handler)
        self.assertEqual(stat.S_IMODE(folder.stat().st_mode), 0o700)
        files = list(folder.glob("bridge.log*"))
        self.assertTrue(1 < len(files) <= 4)
        for path in files:
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
            self.assertNotIn("synthetic_marker", path.read_text())
        old = folder / "bridge.log.1"
        os.utime(old, (time.time() - 8*86400,)*2)
        with closing(make_handler(folder)):
            self.assertFalse(old.exists())
        other = self.path / "foreign"
        other.write_text("unrelated")
        old.symlink_to(other)
        with self.assertRaises((OSError, ValueError)):
            make_handler(folder)
        self.assertEqual(other.read_text(), "unrelated")

    def test_M13_verified_catalog_fingerprint_and_age(self):
        self.runner.return_value = None
        self.runner.side_effect = lambda *a, **k: subprocess.CompletedProcess([], 0, "grok-8-low - x", "")
        self.assertEqual(s.resolve_route("grok-8", "grok")[1], "grok-8-low")
        self.runner.side_effect = OSError()
        self.assertEqual(s.get_engine_models("grok", True)["source"], "live")
        with patch.object(s, "engine_disk_fingerprint", return_value=("new",)):
            self.assertEqual(s.get_engine_models("grok", True)["source"], "fallback")
            with self.assertRaises(ValueError):
                s.resolve_route("grok-8", "grok")
        self.runner.side_effect = lambda *a, **k: subprocess.CompletedProcess([], 0, "grok-8-low - x", "")
        s.get_engine_models("grok", True)
        self.runner.side_effect = OSError()
        with patch("time.monotonic", return_value=s.time.monotonic() + 86401):
            self.assertEqual(s.get_engine_models("grok", True)["source"], "fallback")

    def test_M18_no_GPT_incompatible_fallback(self):
        (self.path / "models").write_text(json.dumps({"models": [
            {"slug": "gpt-6.2-astra", "supported_reasoning_levels": ["none", "xhigh"]}]}))
        status, data, _ = self.request("POST", CHAT, dict(self.body, model="gpt-6.2-astra"))
        self.assertEqual((status, data["error"]["code"]), (400, "invalid_model"))
        self.assertFalse(self.calls)

    def test_M25_ready_is_lightweight_and_authenticated(self):
        self.runner.reset_mock()
        status, data, _ = self.request(path="/health?ready=1")
        self.assertEqual(status, 200)
        self.assertEqual(data["service"], "ai-translator-cli-bridge")
        self.assertEqual(self.runner.call_count, 0)
        self.configure(BRIDGE_AUTH_MODE="strict", BRIDGE_EXTENSION_IDS="a"*32)
        self.assertEqual(self.request(path="/health?ready=1")[0], 403)

    def test_M29_bind_race_hint_and_no_warmup(self):
        import errno
        with patch.object(s, "SafeThreadingHTTPServer", side_effect=OSError(errno.EADDRINUSE, "synthetic")), \
             patch("bridge.agent_manager.occupied_hint", return_value="safe hint"), \
             patch.object(s, "discover_clis") as discover, \
             patch.dict(s.os.environ, {}, clear=True), self.assertRaises(SystemExit) as error:
            s.main()
        self.assertEqual(str(error.exception), "safe hint")
        discover.assert_not_called()

    def test_H03_private_log_rejects_unrelated_regular_files(self):
        from bridge.safe_log import make_handler
        folder = self.path / "logs"
        folder.mkdir(mode=0o700)
        foreign = folder / "bridge.log"
        foreign.write_text("unrelated")
        foreign.chmod(0o600)
        with self.assertRaises(ValueError):
            make_handler(folder)
        self.assertEqual(foreign.read_text(), "unrelated")

    def test_M15_M24_http_budget_includes_guardrail(self):
        self.configure(BRIDGE_AGY_MAX_PROMPT_BYTES="4096")
        body = {"engine": "agy", "messages": [{"role": "user", "content": "界"*1350}]}
        status, data, _ = self.request("POST", CHAT, body)
        self.assertEqual((status, data["error"]["code"]), (413, "prompt_too_large"))
        self.assertFalse(self.calls)

    def test_M13_M19_M24_legacy_error_status_and_no_SSE_on_failure(self):
        for engine, status, code in (("grok", 400, "invalid_model"), ("gpt", 502, "auth_error")):
            self.runner.side_effect = lambda *a, **kw: subprocess.CompletedProcess([], 1, "quota 429", "Error: not logged in")
            body = dict(self.body, model="gpt-6.3-astra", engine=engine, stream=True)
            actual, data, headers = self.request("POST", CHAT, body)
            self.assertEqual((actual, data["error"]["code"]), (status, code))
            self.assertFalse(data["error"]["retryable"])
            self.assertNotIn("quota", str(data))
            self.assertIn("application/json", headers["Content-Type"])

    def test_H03_M17_bounded_health_requests(self):
        with patch.object(s.HTTP_INFLIGHT_SEM, "acquire", return_value=False):
            self.assertEqual(self.request()[0], 503)
            self.assertEqual(self.request("POST", CHAT, self.body)[0], 503)
        self.assertEqual(self.runner.call_count, 0)

    def test_H03_M05_disconnect_during_stream_or_JSON_does_not_retry(self):
        from unittest.mock import MagicMock
        from bridge.safe_log import LOGGER
        handler = object.__new__(s.BridgeHandler)
        handler.wfile = MagicMock()
        handler.command = "GET"
        handler.request_version = "HTTP/1.1"
        handler.origin = None
        handler.route = "health"
        handler.t0 = s.time.monotonic()
        handler.close_connection = False
        handler.wfile.write.side_effect = [None, ConnectionResetError("private")]
        with self.assertLogs(LOGGER, level="INFO") as logs:
            handler._json(200, {"test": "private"})
        self.assertTrue(handler.close_connection)
        self.assertNotIn("private", str(logs.output))
        self.assertEqual(handler.wfile.write.call_count, 2)
        handler.wfile.write.reset_mock()
        handler.wfile.write.side_effect = [None, None, BrokenPipeError("private")]
        handler.close_connection = False
        handler.route = "chat"
        with self.assertLogs(LOGGER, level="INFO") as logs:
            handler._sse({"id":"x", "created":1, "model":"private",
                          "choices":[{"message":{"content":"private"}}]}, {})
        self.assertTrue(handler.close_connection)
        self.assertNotIn("private", str(logs.output))
        self.assertEqual(handler.wfile.write.call_count, 3)

    def test_catalog_isolation_and_fallback_source(self):
        for value in ([], [{"slug":"gpt-test","supported_reasoning_levels":["ultra","persistent"]}],
                      [{"slug":"gpt-test"}]*513):
            (self.path / "models").write_text(json.dumps(value))
            status, data, _ = self.request(path="/health?refresh=1")
            self.assertEqual(status, 200)
            self.assertTrue(data["auth"]["unpaired_compatible"])
            self.assertFalse(data["tools_disabled_verified"])
            clis = data["clis"]
            self.assertTrue(clis["grok"]["available"] and clis["agy"]["available"])
            self.assertEqual(clis["gpt"]["availability_code"], "invalid_catalog")
            self.assertFalse(clis["gpt"]["available"])
        (self.path / "models").write_bytes(b"x"*(s.MAX_CATALOG+1))
        self.assertFalse(self.request(path="/health?refresh=1")[1]["clis"]["gpt"]["available"])

    def test_messages_limits_and_sensitive_input(self):
        for role in ["developer", "tool", "", "USER", 42, None, []]:
            body = dict(self.body, messages=[dict(role=role, content="input")])
            self.assertEqual(self.request("POST", CHAT, body)[0], 400)
        for messages in ([dict(content="missing")], self.body["messages"] * 65):
            self.assertEqual(self.request("POST", CHAT, dict(self.body, messages=messages))[0], 400)
        marker = "y" * 32
        for text in ("Contact user"+"@example.test today", "Bearer " + marker,
                     "sk-"+marker, "xai-"+marker, "client_secret="+marker, "-----BEGIN "+"PRIVATE KEY-----"):
            status, data, _ = self.request("POST", CHAT, dict(self.body, messages=[dict(role="user", content=text)]))
            self.assertEqual((status, data["error"]["code"]), (400, "sensitive_content"))
            self.assertNotIn(marker, str(data))
        self.assertFalse(self.calls)
        messages = [dict(role=r, content="safe input") for r in ("system", "assistant", "user")]
        self.assertEqual(self.request("POST", CHAT, dict(self.body, messages=messages))[0], 200)

    def test_lru_origin_scope_and_diagnostics(self):
        for origin, scope, expected in [(None, "a", "MISS"), (None, "a", "HIT"), (None, "b", "MISS"),
                                         ("chrome-extension://"+"a"*32, "a", "MISS")]:
            headers = {"Origin":origin} if origin else {}
            status, _, result = self.request("POST", CHAT, dict(self.body,cache_scope=scope*64), headers)
            self.assertEqual((status, result["X-Bridge-Cache"]), (200, expected))
        self.assertEqual(len(self.jobs.cache), 3)
        self.answer = "Bearer " + "z"*32
        self.request("POST", CHAT, self.body)
        self.assertEqual(len(self.jobs.cache), 3)
        self.runner.side_effect = lambda *a, **kw: subprocess.CompletedProcess([], 0, "banner", "Error: not logged in")
        status, body, _ = self.request("POST", CHAT, self.body)
        self.assertEqual((status, body["error"]["code"]), (502, "auth_error"))
        self.assertEqual(len(self.jobs.cache), 3)

    def test_missing_duplicate_headers_and_utf8(self):
        for fields, status in [("", 400), (f"Host: localhost:{self.port}\r\n"*2, 400),
                               (f"Host: localhost:{self.port}\r\n", 415),
                               (f"Host: localhost:{self.port}\r\n"+"Content-Type: application/json\r\n"*2, 415)]:
            with self.connect() as client:
                client.sendall(f"POST {CHAT} HTTP/1.1\r\n{fields}Content-Length: 0\r\n\r\n".encode())
                with client.makefile("rb") as reply:
                    self.assertEqual(int(reply.readline().split()[1]), status)
        self.assertFalse(self.calls)
        self.assertEqual(self.request("POST", CHAT, self.body, {"Content-Type":"Application/JSON; charset=UTF-8"})[0], 200)

from pathlib import Path
import tempfile
import unittest
import secrets

from support import Local
from bridge.runtime_config import load_config

EXT = 'chrome-extension://' + 'a' * 32
STRICT = {"BRIDGE_AUTH_MODE": "strict", "BRIDGE_EXTENSION_IDS": "a" * 32}


class Authentication(unittest.TestCase):
    def test_M14_malformed_settings(self):
        for values in ({"AUTH_MODE": "strict"}, {"ALLOWED_ORIGINS": "*"},
                       {"EXTENSION_IDS": "A" * 32}, {"ALLOW_NO_ORIGIN": "flase"},
                       {"ALLOWED_ORIGINS": "https://example.org/path"}):
            with self.assertRaises(ValueError):
                load_config({"BRIDGE_" + k: v for k, v in values.items()})
        with self.assertRaises(ValueError):
            load_config(dict(STRICT, BRIDGE_ALLOWED_ORIGINS="https://example.org"))

    def test_M14_file_secret_and_permissions(self):
        with tempfile.TemporaryDirectory() as folder:
            file = Path(folder) / "pair"
            secret = secrets.token_urlsafe(32)
            env = dict(STRICT, BRIDGE_TOKEN_FILE=str(file))
            for mode, content in [(0o644, secret), (0o600, "short"), (0o600, "")]:
                file.write_text(content)
                file.chmod(mode)
                with self.assertRaises(ValueError):
                    load_config(env)
            file.write_text(secret + "\n")
            auth = load_config(env).auth
            self.assertNotIn(secret, repr(auth))
            self.assertTrue(auth.accepts("Bearer " + secret))
            self.assertFalse(auth.accepts("Bearer " + secret + "z"))
            link = Path(folder) / "link"
            link.symlink_to(file)
            with self.assertRaises(ValueError):
                load_config(dict(env, BRIDGE_TOKEN_FILE=str(link)))


class Origins(Local):
    def test_M14_compatible_and_CORS(self):
        self.listen()
        self.assertEqual(self.request()[0], 200)
        self.assertEqual(self.request(headers={"Origin": EXT})[0], 200)
        for origin in ("chrome-extension://", EXT + "/", "chrome-extension://zzz", "", "null", "https://example.org"):
            status, _, headers = self.request(headers={"Origin": origin})
            self.assertEqual(status, 403)
            self.assertNotIn("Access-Control-Allow-Origin", headers)
        self.configure(BRIDGE_ALLOWED_ORIGINS="https://example.org")
        self.assertEqual(self.request(headers={"Origin": "https://example.org"})[0], 200)

    def test_M14_strict_bearer_preflight(self):
        self.listen()
        self.configure(**STRICT)
        self.assertEqual(self.request()[0], 403)
        self.assertEqual(self.request(headers={"Origin": EXT})[0], 200)
        self.assertEqual(self.request(headers={"Origin": "chrome-extension://" + "b"*32})[0], 403)
        file = self.path / "pair"
        secret = secrets.token_urlsafe(32)
        file.write_text(secret)
        file.chmod(0o600)
        self.configure(**STRICT, BRIDGE_TOKEN_FILE=str(file), BRIDGE_ALLOW_NO_ORIGIN="1")
        self.assertEqual(self.request(headers={"Origin": EXT})[0], 401)
        self.assertEqual(self.request(headers={"Authorization": "Bearer invalid"})[0], 401)
        status, health, _ = self.request(headers={"Authorization": "Bearer " + secret})
        self.assertEqual(status, 200)
        self.assertNotIn(secret, str(health))
        pre = {"Origin": EXT, "Access-Control-Request-Method": "DELETE",
               "Access-Control-Request-Headers": "Authorization, X-Job-Key"}
        status, _, headers = self.request("OPTIONS", headers=pre)
        self.assertEqual(status, 204)
        self.assertIn("DELETE", headers["Access-Control-Allow-Methods"])
        self.assertEqual(headers["Access-Control-Allow-Private-Network"], "true")
        for name in ("Method", "Headers"):
            pre2 = dict(pre)
            pre2["Access-Control-Request-" + name] = "Invalid"
            self.assertEqual(self.request("OPTIONS", headers=pre2)[0], 400)

    def test_host_media_type_and_failure_budget(self):
        self.listen()
        for host in ("foreign.test", "localhost", "127.0.0.1:0", "localhost.evil:" + str(self.port)):
            self.assertEqual(self.request(headers={"Host": host})[0], 400)
        for host in ("localhost", "[::1]", "127.0.0.1"):
            self.assertEqual(self.request(headers={"Host": f"{host}:{self.port}"})[0], 200)
        for mime in ("", "text/plain", "application/jsonp", "application/json; charset=utf-16"):
            self.assertEqual(self.request("POST", "/chat/completions", self.body, {"Content-Type": mime})[0], 415)
        self.assertFalse(self.calls)
        self.configure(**STRICT)
        for _ in range(10):
            self.assertEqual(self.request()[0], 403)
        status, data, _ = self.request()
        self.assertEqual((status, data["error"]["code"]), (429, "auth_rate_limited"))
        self.assertEqual(set(data["error"]), {"code", "message", "type", "retryable"})
        self.assertEqual(self.request(headers={"Origin": EXT})[0], 200)

    def test_bearer_throttled_before_compare_and_expires(self):
        from unittest.mock import patch
        self.listen()
        file = self.path / "pair"
        secret = secrets.token_urlsafe(32)
        file.write_text(secret)
        file.chmod(0o600)
        self.configure(BRIDGE_TOKEN_FILE=str(file))
        for _ in range(10):
            self.assertEqual(self.request(headers={"Authorization":"Bearer invalid"})[0], 401)
        with patch("bridge.runtime_config.AuthConfig.accepts", side_effect=AssertionError("should not compare")):
            self.assertEqual(self.request(headers={"Authorization":"Bearer "+secret})[0], 429)
        import time
        with patch("time.monotonic", return_value=time.monotonic()+61):
            self.assertEqual(self.request(headers={"Authorization":"Bearer "+secret})[0], 200)

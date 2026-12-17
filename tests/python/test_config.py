import dataclasses

import unittest


class Configuration(unittest.TestCase):
    def test_M28_shared_boundaries(self):
        from bridge.runtime_config import build_health_url, load_config
        cfg = load_config({"BRIDGE_HOST": "localhost", "BRIDGE_PORT": "65535"})
        self.assertEqual((cfg.host, cfg.port), ("127.0.0.1", 65535))
        with self.assertRaises(dataclasses.FrozenInstanceError):
            cfg.host = "example.org"
        self.assertEqual(build_health_url("::1", 1), "http://[::1]:1/health")
        self.assertEqual(load_config({}).port, 8787)
        for bad in ("", "+1", "-2", "65536", "0", "１", "3.1", " 12", "xx"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                load_config({"BRIDGE_PORT": bad})
        for key, bad in (("HOST", "0.0.0.0"), ("MAX_JOBS", "999"),
                         ("TIMEOUT_SEC", "14"), ("AGY_INPUT_MODE", "invalid"),
                         ("MAX_HTTP_INFLIGHT", "1"), ("CACHE_SIZE", "-1")):
            with self.subTest(key=key), self.assertRaises(ValueError):
                load_config({"BRIDGE_" + key: bad})

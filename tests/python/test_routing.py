import unittest
from unittest.mock import patch

from bridge import server as s
from bridge.cli_runtime import _classify_cli_error


def catalog(*ids):
    return s.parse_grok_models_output("\n".join(i + " - Synthetic" for i in ids))


class Routing(unittest.TestCase):
    def route(self, models, model="default", effort=None, fast=None, source="live"):
        with patch.object(s, "get_engine_models", return_value={"base_models": models, "source": source}):
            return s.resolve_route(model, "grok", effort, fast)

    def test_M12_sparse_variants_and_explicit_conflicts(self):
        models = catalog("grok-4.7-low", "grok-4.7-high-fast")
        for model in ("default", "grok-4.7", "xai/grok-4.7"):
            with self.subTest(model=model):
                self.assertEqual(self.route(models, model), ("grok", "grok-4.7-low", "low", False))
                self.assertEqual(self.route(models, model, "high")[1], "grok-4.7-high-fast")
        for args in (("default", "low", True), ("grok-4.7-high-fast", None, False),
                     ("grok-4.7-low", "high", True), ("gpt/grok-4.7", None, None)):
            with self.assertRaises(ValueError):
                self.route(models, *args)

    def test_M12_exact_and_mixed_standalone(self):
        for ids in [("grok-4.7", "grok-4.7-fast"),
                    ("grok-4.7-fast", "grok-4.7-low"),
                    ("grok-4.7", "grok-4.7-high-fast", "grok-4.7-low")]:
            models = catalog(*ids)
            with self.subTest(ids=ids):
                self.assertCountEqual([x["id"] for x in s.list_expanded_models("grok", models)], ids)
                for item in ids:
                    self.assertEqual(self.route(models, item)[1], item)
                if "grok-4.7-low" in ids:
                    self.assertEqual(self.route(models)[1], "grok-4.7-low")
        self.assertEqual(self.route(models, "grok-4.7", "high", True)[1], "grok-4.7-high-fast")
        self.assertEqual(self.route(catalog("cursor-grok-4.6-low-fast"), "grok-4.6")[1],
                         "cursor-grok-4.6-low-fast")

    def test_M13_discovery_and_fallback(self):
        models = catalog("gpt-fake", "claude-a", "grok-5-high", "grok-7-low", "grok-9-xhigh")
        self.assertEqual([m["id"] for m in models], ["grok-7", "grok-5"])
        for unknown in ("grok-fictitious", "gpt-a", "claude-a", "auto-other", "grok-4.7-xhigh"):
            with self.subTest(unknown=unknown), self.assertRaises(ValueError):
                self.route(s.fallback_base_models("grok"), unknown, source="fallback")

    def test_M18_GPT_efforts_AGY_standalone(self):
        self.assertEqual(s._allowed_efforts_from_levels({}), ["low", "medium", "high"])
        for levels in ([], ["none", "xhigh"], ["none"], "low", None):
            self.assertEqual(s._allowed_efforts_from_levels({"supported_reasoning_levels": levels}), [])
        gpt = s.parse_gpt_models_payload([{"slug": "gpt-test", "supported_reasoning_levels": ["high"]}])
        with patch.object(s, "get_engine_models", return_value={"base_models": gpt}):
            self.assertEqual(s.resolve_route("gpt-test", "gpt")[2], "high")
            with self.assertRaises(ValueError):
                s.resolve_route("gpt-test-low", "gpt")
        agy = s.parse_agy_models_output("solo\tStandalone\nother-high\tOther\nother-max\tOther")
        with patch.object(s, "get_engine_models", return_value={"base_models": agy}):
            self.assertEqual(s.resolve_route("solo", "agy", ""), ("agy", "solo", "", False))
            with self.assertRaises(ValueError):
                s.resolve_route("solo-medium", "agy")

    def test_M18_fast(self):
        for val in ("flase", "disabled", 2, -1, 0.0, 1.5, [], {}):
            with self.subTest(value=val), self.assertRaises(ValueError):
                s.parse_bool_optional(val)
        for val in ("false", "0", "no", "standard", "default", "off", 0, False):
            self.assertIs(s.parse_bool_optional(val), False)
        for val in ("true", "1", "yes", "on", "fast", 1, True):
            self.assertIs(s.parse_bool_optional(val), True)

    def test_M19_diagnostic_never_uses_plain_stdout(self):
        for stderr, code in [("network error", "network_error"), ("", "cli_error"),
                             ("random login quota 401", "cli_error"), ("Error: not logged in", "auth_error"),
                             ('{"error":{"code":"rate_limit_exceeded"}}', "rate_limit")]:
            message, actual = _classify_cli_error("synthetic", 1, stderr, "login 429 quota")
            self.assertEqual(actual, code)
            self.assertNotIn("synthetic", message)

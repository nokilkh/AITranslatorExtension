from concurrent.futures import ThreadPoolExecutor
import errno

import json
import os
from pathlib import Path
import stat
import subprocess
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from bridge.runtime_config import load_config


class Sandbox(unittest.TestCase):
    def setUp(self):
        env = patch.dict("os.environ", {"PATH": "/usr/bin:/bin", "LANG": "C"}, clear=True)
        env.start()
        self.addCleanup(env.stop)
        from bridge import cli_runtime as cli
        self.cli = cli
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve() / "isolate"
        self.rt = self.runtime()
        self.process = patch("subprocess.run", side_effect=AssertionError("unplanned CLI"))
        self.run = self.process.start()
        self.addCleanup(self.process.stop)

    def runtime(self, **env):
        return self.cli.CliRuntime(load_config(dict(env, BRIDGE_SANDBOX_DIR=str(self.root))))

    def call(self, engine="agy", prompt="資料", model="test", runtime=None, **kw):
        return (runtime or self.rt).execute(engine, "fake", model, "", False, prompt,
                                          time.monotonic() + 3, **kw)

    def test_H04_six_isolated_calls_and_cleanup(self):
        barrier = threading.Barrier(6)
        seen = set()

        def run(args, **kw):
            path = Path(kw["cwd"])
            self.assertFalse(kw["shell"])
            self.assertEqual((list(path.iterdir()), stat.S_IMODE(path.stat().st_mode)), ([], 0o700))
            self.assertTrue(path.is_relative_to(self.root))
            self.assertEqual(path.stat().st_uid, os.getuid())
            self.assertFalse({'BRIDGE_TOKEN_FILE', 'SESSION_META'} & kw['env'].keys())
            self.assertFalse(path.is_symlink())
            self.assertEqual(args[args.index("-C") + 1], str(path))
            self.assertEqual(args[args.index("-s") + 1], "read-only")
            self.assertTrue({"--ephemeral", "--ignore-user-config", "--ignore-rules"} <= set(args))
            self.assertEqual(kw["input"], "資料")
            output = Path(args[args.index("-o") + 1])
            self.assertEqual(output.parent, path.parent)
            self.assertEqual(stat.S_IMODE(output.stat().st_mode), 0o600)
            output.write_text("result")
            seen.add(path)
            barrier.wait(2)
            return subprocess.CompletedProcess(args, 0, "other", "")
        self.run.side_effect = run
        with patch.dict(os.environ, BRIDGE_TOKEN_FILE="synthetic", SESSION_META="synthetic"), ThreadPoolExecutor(6) as pool:
            self.assertEqual(list(pool.map(self.call, ["gpt"] * 6)), ["result"] * 6)
        self.assertEqual(len(seen), 6)
        self.assertEqual(list(self.root.iterdir()), [])

    def test_H04_symlinks_UID_permissions_project_and_strict(self):
        self.root.symlink_to(self.root.parent)
        self.assertFalse(self.rt.capabilities("gpt", "fake")["available"])
        self.root.unlink()
        self.root.mkdir(mode=0o755)
        self.assertFalse(self.rt.capabilities("agy", "fake")["available"])
        self.root.chmod(0o700)
        with patch("os.getuid", return_value=-1):
            self.assertFalse(self.rt.capabilities("gpt", "fake")["available"])
        cfg = load_config({"BRIDGE_SANDBOX_DIR": str(Path.cwd())})
        self.assertFalse(self.cli.CliRuntime(cfg).capabilities("gpt", "fake")["available"])
        strict = self.runtime(BRIDGE_REQUIRE_VERIFIED_NO_TOOLS="1")
        for engine in ("gpt", "agy", "grok"):
            self.assertFalse(strict.capabilities(engine, "fake")["available"])
            with self.assertRaises(self.cli.BridgeError):
                self.call(engine, runtime=strict)
        self.assertEqual(self.run.call_count, 0)

    def test_M13_H04_cursor_membership_at_execution(self):
        self.run.side_effect = lambda args, **kw: subprocess.CompletedProcess(args, 0, "answer", "")
        for model in ("grok-other", "gpt-other"):
            with self.assertRaises(ValueError):
                self.call("grok", model=model, allowed=frozenset(["grok-5"]))
        self.assertEqual(self.run.call_count, 0)
        self.call("grok", model="grok-5", allowed=frozenset(["grok-5"]))
        args, kw = self.run.call_args
        self.assertEqual(args[0][args[0].index("--sandbox") + 1], "enabled")
        self.assertEqual(args[0][args[0].index("--workspace") + 1], kw["cwd"])
        self.assertEqual(args[0][args[0].index("--mode") + 1], "ask")
        self.assertNotIn("--force", args[0])
        self.assertEqual(kw["input"], "資料")

    def test_M15_argv_E2BIG_and_multibyte_budget(self):
        rt = self.runtime(BRIDGE_AGY_INPUT_MODE="argv")
        full = "界" * 43690 + "ab"
        with self.assertRaises(self.cli.BridgeError) as err:
            self.call(prompt=full + "x", runtime=rt)
        self.assertEqual((err.exception.status, err.exception.code), (413, "prompt_too_large"))
        self.assertEqual(self.run.call_count, 0)
        self.run.side_effect = OSError(errno.E2BIG, "synthetic")
        with self.assertRaises(self.cli.BridgeError) as err:
            self.call(prompt=full, runtime=rt)
        self.assertEqual(err.exception.status, 413)
        args = self.run.call_args.args[0]
        self.assertIn("-p=" + full, args)
        self.assertNotIn("--effort", args)
        self.assertTrue({"--disable-slash-commands", "--sandbox", "--mode", "plan"} <= set(args))
        self.assertEqual(list(self.root.iterdir()), [])

    def test_M15_stream_json_stdin_and_event_validation(self):
        rt = self.runtime(BRIDGE_AGY_INPUT_MODE="stream-json")
        prompt = '資料\n{"event":"user"}'
        init = {"event": "init", "session_id": "synthetic"}
        step = {"event": "step_update", "step": {"type": "text", "content": "other"}}
        result = {"event": "result", "response": "answer", "status": "success"}

        def output(events):
            self.run.side_effect = None
            self.run.return_value = subprocess.CompletedProcess([], 0, "\n".join(map(json.dumps, events)), "")
            return self.call(prompt=prompt, runtime=rt)
        self.assertEqual(output([init, step, result]), "answer")
        args, kw = self.run.call_args
        self.assertNotIn(prompt, " ".join(args[0]))
        self.assertEqual(args[0].count("stream-json"), 2)
        self.assertEqual(len(kw["input"].splitlines()), 1)
        self.assertEqual(json.loads(kw["input"]), {"event": "user", "message": {"content": prompt}})
        for events in ([init], [result, result], [init, {"event": "tool_call"}, result],
                       [init, {"event": "step_update", "step": {"type": "tool_use"}}, result],
                       [init, dict(result, status="failed")], [init, dict(result, response=" ")],
                       [init, "not an event", result], [{"event": "init", "session_id": 9}, result]):
            with self.subTest(events=events), self.assertRaises(self.cli.BridgeError):
                output(events)
        self.assertEqual(list(self.root.iterdir()), [])

    def test_H04_M15_auto_help_stderr_and_timeout_cleanup(self):
        help_text = "--input-format text, stream-json\n--output-format text, stream-json"
        self.run.side_effect = [subprocess.CompletedProcess([], 0, "", help_text),
                                subprocess.TimeoutExpired([], 0.1)]
        self.assertEqual(self.rt.capabilities("agy", "fake")["input_transport"], "stdin-stream-json")
        with self.assertRaises(self.cli.BridgeError) as err:
            self.call()
        self.assertEqual(err.exception.status, 504)
        self.assertEqual(list(self.root.iterdir()), [])

    def test_M15_auto_old_help_argv_budget_and_stream_no_retry(self):
        self.run.side_effect = [subprocess.CompletedProcess([], 0, "--output-format text", ""),
                                subprocess.CompletedProcess([], 0, "answer", "")]
        self.assertEqual(self.call(), "answer")
        self.assertIn("-p=資料", self.run.call_args.args[0])
        rt = self.runtime(BRIDGE_AGY_INPUT_MODE="stream-json")
        self.run.reset_mock()
        self.run.side_effect = [subprocess.CompletedProcess([], 0, "not-json", "")]
        with self.assertRaises(self.cli.BridgeError):
            self.call(runtime=rt)
        self.assertEqual(self.run.call_count, 1)
        with self.assertRaises(self.cli.BridgeError) as err:
            self.call(prompt="界" * 43691, runtime=rt)
        self.assertEqual(err.exception.status, 413)
        self.assertEqual(self.run.call_count, 1)

    def test_M15_M19_stream_structured_auth_or_tool_error(self):
        for event, code in [({"event":"error", "error":{"code":"unauthorized"}}, "auth_error"),
                            ({"event":"result", "error":{"code":"rate_limit_exceeded"}}, "rate_limit"),
                            ({"event":"step_update", "step":{"type":"run_command"}}, "unsafe_cli_capability")]:
            with self.assertRaises(self.cli.BridgeError) as err:
                self.cli.parse_agy_stream(json.dumps(event))
            self.assertEqual(err.exception.code, code)

    def test_M17_discovery_workspace_on_failure(self):
        self.run.side_effect = OSError(errno.ENOENT, "synthetic")
        with self.assertRaises(self.cli.BridgeError):
            self.rt.probe("fake", "models", time.monotonic()+1)
        self.assertFalse(self.run.call_args.kwargs["shell"])
        self.assertFalse(list(self.root.iterdir()))

    def test_H04_M15_tool_detection_is_reported_without_disabling_installed_CLI(self):
        rt = self.runtime(BRIDGE_AGY_INPUT_MODE="stream-json")
        self.run.side_effect = [subprocess.CompletedProcess([], 0, '{"event":"tool_call"}', "")]
        with self.assertRaises(self.cli.BridgeError) as err:
            self.call(runtime=rt)
        self.assertEqual(err.exception.code, "unsafe_cli_capability")
        info = rt.capabilities("agy", "fake")
        self.assertIn("tool_event_rejected", info["capability_notes"])
        self.assertTrue(info["available"])
        self.assertNotIn("tool_event_rejected", rt.capabilities("agy", "new")["capability_notes"])

    def test_H04_M15_bad_auto_root_cannot_probe_or_leak(self):
        self.root.symlink_to(self.root.parent)
        with self.assertRaises(self.cli.BridgeError) as err:
            self.call()
        self.assertEqual((err.exception.status, err.exception.code), (503, "unsafe_cli_capability"))
        self.assertEqual(self.run.call_count, 0)

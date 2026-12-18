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

HELP = "--input-format text, stream-json\n--output-format text, stream-json\n--print-timeout"
CID = "00112233-4455-4677-8899-aabbccddeeff"
INIT = {"event": "init", "conversation_id": CID, "init": {"model": "gemini-4-neon",
        "tools": ["run_command", "read_file"], "permission_mode": "request-review"}}
RESULT = {"event": "result", "result": {"conversation_id": CID, "status": "SUCCESS",
          "response": "answer\n", "num_turns": 1, "duration_seconds": 0.25}}


def step(kind="agent_response", **fields):
    return {"event": "step_update", "step_update": dict(conversation_id=CID, step_index=2,
            state="DONE", step_type=kind) | fields}


def events(*items):
    return "\n".join(map(json.dumps, items))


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
            self.assertNotIn("--trust", args)
            self.assertTrue({"--ephemeral", "--ignore-user-config", "--ignore-rules"} <= set(args))
            self.assertEqual(kw["input"], "資料")
            self.assertNotIn(kw["input"], " ".join(args))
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
        for model in ("grok-other", "gpt-other"):
            with self.assertRaises(self.cli.BridgeError) as err:
                self.call("grok", model=model, allowed={"grok-5", "gpt-other"})
            self.assertEqual(err.exception.code, "invalid_model")
        self.assertEqual(self.run.call_count, 0)

    def test_H04_cursor_trusts_only_a_fresh_empty_private_workspace(self):
        model = "grok-4.7-low-fast"
        prompt = "資料\n--force"
        seen = set()

        def run(args, **kw):
            path = Path(kw["cwd"])
            self.assertEqual(path.resolve(strict=True), path)
            self.assertEqual(path.parent.parent, self.root)
            self.assertTrue(path.parent.name.startswith("run-"))
            self.assertEqual(path.name, "workspace")
            self.assertEqual(list(path.iterdir()), [])
            for folder in (path.parent, path):
                info = folder.lstat()
                self.assertTrue(stat.S_ISDIR(info.st_mode))
                self.assertEqual((info.st_uid, stat.S_IMODE(info.st_mode)), (os.getuid(), 0o700))
            self.assertNotIn(path, seen)
            seen.add(path)
            self.assertFalse(kw["shell"])
            self.assertTrue(0 < kw["timeout"] <= 3)
            self.assertEqual(set(kw["env"]), {"HOME", "PATH", "LANG", "NO_COLOR"})
            self.assertEqual(kw["env"], self.cli.cli_environment("grok"))
            self.assertEqual(kw["input"], prompt)
            self.assertNotIn(prompt, " ".join(args))
            self.assertEqual(args, ["fake", "-p", "--mode", "ask", "--sandbox", "enabled",
                                    "--model", model, "--output-format", "text", "--trust",
                                    "--workspace", kw["cwd"]])
            return subprocess.CompletedProcess(args, 0, "完成\n", "")

        self.run.side_effect = run
        with patch.dict(os.environ, CODEX_HOME="/synthetic", HTTPS_PROXY="untrusted"):
            for _ in range(2):
                self.assertEqual(self.call("grok", prompt, model, allowed={model}), "完成")
                self.assertEqual(list(self.root.iterdir()), [])
        self.assertEqual(len(seen), 2)

    def test_H04_cursor_rejects_nonempty_or_insecure_workspace_before_launch(self):
        mkdir = Path.mkdir

        def create(path, *args, **kw):
            mkdir(path, *args, **kw)
            if path.name == "workspace":
                if unsafe == "nonempty":
                    (path / ".cursor").touch()
                else:
                    path.chmod(0o755)

        for unsafe in ("nonempty", "permissions"):
            with self.subTest(unsafe=unsafe), patch.object(Path, "mkdir", create):
                info = self.rt.capabilities("grok", "fake")
                self.assertFalse(info["available"])
                self.assertIn("workspace_unavailable", info["capability_notes"])
                self.assertNotIn("trust_empty_workspace_only", info["capability_notes"])
                with self.assertRaises(self.cli.BridgeError) as err:
                    self.call("grok", model="grok-5", allowed={"grok-5"})
                self.assertEqual(err.exception.code, "unsafe_cli_capability")
                self.assertEqual(list(self.root.iterdir()), [])
        self.run.assert_not_called()

    def test_M15_stdin_E2BIG_and_multibyte_budget(self):
        with self.assertRaises(ValueError):
            self.runtime(BRIDGE_AGY_INPUT_MODE="argv")
        full = "界" * 43690 + "ab"
        with self.assertRaises(self.cli.BridgeError) as err:
            self.call(prompt=full + "x")
        self.assertEqual((err.exception.status, err.exception.code), (413, "prompt_too_large"))
        self.assertEqual(self.run.call_count, 0)
        self.run.side_effect = [subprocess.CompletedProcess([], 0, HELP, ""), OSError(errno.E2BIG, "synthetic")]
        with self.assertRaises(self.cli.BridgeError) as err:
            self.call(prompt=full)
        self.assertEqual(err.exception.status, 413)
        args = self.run.call_args.args[0]
        self.assertNotIn(full, " ".join(args))
        self.assertNotIn("--effort", args)
        self.assertTrue({"--disable-slash-commands", "--sandbox"} <= set(args))
        self.assertEqual(list(self.root.iterdir()), [])

    def test_M15_stream_json_stdin_and_event_validation(self):
        prompt = '資料\n{"event":"user"}'
        output = events(INIT, step("user_input", step_index=0), step("system_message", step_index=1),
                        step(state="ACTIVE", text_delta="partial"), step(text_delta="other"), RESULT)
        warning = "warning: --mode plan has no effect while slash command expansion is disabled."
        self.run.side_effect = [subprocess.CompletedProcess([], 0, "", HELP),
                                subprocess.CompletedProcess([], 0, output, warning)]
        self.assertEqual(self.call(prompt=prompt), "answer")
        args, kw = self.run.call_args
        self.assertNotIn(prompt, " ".join(args[0]))
        self.assertNotIn("--trust", args[0])
        self.assertEqual(args[0].count("stream-json"), 2)
        self.assertRegex(args[0][args[0].index("--print-timeout")+1], r"^[1-3]s$")
        self.assertTrue(0 < kw["timeout"] <= 3)
        self.assertEqual(len(kw["input"].splitlines()), 1)
        self.assertEqual(json.loads(kw["input"]), {"event": "user", "message": {"content": prompt}})
        self.assertEqual(list(self.root.iterdir()), [])
        for bad in (events(INIT), events(RESULT), events(INIT, RESULT, RESULT), "not-json",
                    events(INIT, step(conversation_id="other"), RESULT),
                    events(INIT, {"event":"step_update","step":{}}, RESULT),
                    events(INIT, dict(RESULT, result=dict(RESULT["result"], status="FAILED"))),
                    events(INIT, dict(RESULT, result=dict(RESULT["result"], response=" "))),
                    events(INIT, dict(RESULT, result=dict(RESULT["result"], conversation_id="other"))),
                    events(INIT, dict(RESULT, result=None)), events(dict(INIT, conversation_id=9), RESULT)):
            with self.assertRaises(self.cli.BridgeError):
                self.cli.parse_agy_stream(bad)

    def test_H04_M15_auto_help_stderr_and_timeout_cleanup(self):
        self.run.side_effect = [subprocess.CompletedProcess([], 0, "", HELP),
                                subprocess.TimeoutExpired([], 0.1)]
        self.assertEqual(self.rt.capabilities("agy", "fake")["input_transport"], "stdin-stream-json")
        with self.assertRaises(self.cli.BridgeError) as err:
            self.call()
        self.assertEqual(err.exception.status, 504)
        self.assertEqual(list(self.root.iterdir()), [])

    def test_M15_unsupported_help_is_closed_and_no_retry(self):
        for mode in ("auto", "stream-json"):
            rt = self.runtime(BRIDGE_AGY_INPUT_MODE=mode)
            self.run.reset_mock()
            self.run.side_effect = [subprocess.CompletedProcess([], 0, "--output-format text", "")]
            with self.assertRaises(self.cli.BridgeError) as err:
                self.call(runtime=rt)
            self.assertEqual(err.exception.code, "agy_stream_unsupported")
            self.assertEqual(self.run.call_count, 1)
            self.assertEqual(self.run.call_args.args[0], ["fake", "--help"])
            self.assertFalse(rt.capabilities("agy", "fake")["available"])
        self.run.reset_mock()
        self.run.side_effect = [subprocess.CompletedProcess([], 0, HELP, ""),
                                subprocess.CompletedProcess([], 0, "not-json", "")]
        with self.assertRaises(self.cli.BridgeError):
            self.call()
        self.assertEqual(self.run.call_count, 2)

    def test_help_checks_each_flag_independently_and_allows_wrapped_descriptions(self):
        for help_text, expected in [
                (HELP.replace("text, ", "text,\n    "), True),
                ("--input-format text --output-format stream-json --print-timeout", False),
                (HELP.replace("--print-timeout", "--print-timeout-disabled"), False),
                (HELP.replace("--input-format", "--unused-input-format"), False)]:
            self.run.side_effect = [subprocess.CompletedProcess([], 0, help_text, "")]
            self.assertEqual(self.runtime().capabilities("agy", "fake")["available"], expected)

    def test_M15_M19_stream_structured_auth_or_tool_error(self):
        for item, code in [({"event":"error", "error":{"code":"unauthorized"}}, "auth_error"),
                           ({"event":"result", "result":{"error":{"code":"rate_limit_exceeded"}}}, "rate_limit")]:
            with self.assertRaises(self.cli.BridgeError) as err:
                self.cli.parse_agy_stream(events(INIT, item))
            self.assertEqual(err.exception.code, code)
        for item in [step(kind) for kind in ("run_command", "tool_call", "file_read", "mcp", "browser")] + [
                step(tool_calls=[{}]), step(nested={"functionCall": {"name": "read"}}),
                step(command="read"), step(nested={"requested_tool_calls": [{"name": "read"}]}),
                step(metadata={"pendingMcpCall": {"name": "read"}}), {"event": "tool_call"}]:
            with self.assertRaises(self.cli.BridgeError) as err:
                self.cli.parse_agy_stream(events(INIT, item, RESULT))
            self.assertEqual(err.exception.code, "unsafe_cli_capability")

    def test_exit_zero_diagnostics_file_and_stream_limits(self):
        for stderr, code in [('{"error":{"code":"unauthorized"}}', "auth_error"),
                             ("Error: not logged in", "auth_error"), ("", "empty_output")]:
            self.run.side_effect = [subprocess.CompletedProcess([], 0, "banner", stderr)]
            with self.assertRaises(self.cli.BridgeError) as err:
                self.call("gpt")
            self.assertEqual(err.exception.code, code)
        for stdout, stderr in [("a" * 4194305, ""), ("text", "x"*262145), ("text", "fatal: tool denied")]:
            self.run.side_effect = [subprocess.CompletedProcess([], 0, stdout, stderr)]
            with self.assertRaises(self.cli.BridgeError):
                self.call("grok", model="grok-5", allowed={"grok-5"})

    def test_exit_zero_known_failure_is_not_a_translation(self):
        for stdout in ('{"is_error":true}', "Error: not logged in", "Fatal: invalid model"):
            self.run.side_effect = [subprocess.CompletedProcess([], 0, stdout, "")]
            with self.assertRaises(self.cli.BridgeError):
                self.call("grok", model="grok-5", allowed={"grok-5"})
        text = "An article about Error: not logged in"
        self.run.side_effect = [subprocess.CompletedProcess([], 0, text, "")]
        self.assertEqual(self.call("grok", model="grok-5", allowed={"grok-5"}), text)

    def test_M17_discovery_workspace_on_failure(self):
        self.run.side_effect = OSError(errno.ENOENT, "synthetic")
        with self.assertRaises(self.cli.BridgeError):
            self.rt.probe("fake", "models", time.monotonic()+1)
        self.assertFalse(self.run.call_args.kwargs["shell"])
        self.assertEqual(self.run.call_args.args[0], ["fake", "models"])
        self.assertEqual(self.run.call_args.kwargs["stdin"], subprocess.DEVNULL)
        self.assertNotIn("input", self.run.call_args.kwargs)
        self.assertFalse(list(self.root.iterdir()))

    def test_H04_M15_tool_detection_is_reported_without_disabling_installed_CLI(self):
        rt = self.runtime(BRIDGE_AGY_INPUT_MODE="stream-json")
        self.run.side_effect = [subprocess.CompletedProcess([], 0, HELP, ""),
                                subprocess.CompletedProcess([], 0, '{"event":"tool_call"}', "")]
        with self.assertRaises(self.cli.BridgeError) as err:
            self.call(runtime=rt)
        self.assertEqual(err.exception.code, "unsafe_cli_capability")
        info = rt.capabilities("agy", "fake")
        self.assertIn("tool_event_rejected", info["capability_notes"])
        self.assertTrue(info["available"])
        self.assertNotIn("tool_event_rejected", rt.capabilities("agy", "new", probe=False)["capability_notes"])

    def test_H04_M15_bad_auto_root_cannot_probe_or_leak(self):
        self.root.symlink_to(self.root.parent)
        with self.assertRaises(self.cli.BridgeError) as err:
            self.call()
        self.assertEqual((err.exception.status, err.exception.code), (503, "unsafe_cli_capability"))
        self.assertEqual(self.run.call_count, 0)

    def test_pipe_capture_is_bounded_during_run(self):
        with self.cli.bounded_output(100000) as (pipes, buffers):
            for _ in range(100):
                pipes[0].write(b"a"*1000)
                pipes[1].write(b"b"*1000)
        self.assertEqual([len(x) for x in buffers], [100000, 100000])
        with self.assertRaises(self.cli.BridgeError) as err:
            with self.cli.bounded_output(16) as (pipes, buffers):
                pipes[0].write(b"x"*128)
        self.assertEqual(len(buffers[0]), 17)
        self.assertEqual(err.exception.code, "cli_output_too_large")

    def test_environment_path_and_cli_flags(self):
        from bridge import server
        with patch.dict(os.environ, PATH=".", HOME="untrusted", HTTPS_PROXY="untrusted",
                        CODEX_HOME="/synthetic", CODEX_BIN="./codex", NODE_OPTIONS="untrusted"):
            self.assertIsNone(server.find_cli_binary("gpt"))
            for engine in ("gpt","grok","agy"):
                env = self.cli.cli_environment(engine)
                self.assertNotIn("untrusted", env.values())
                self.assertNotIn(".", env["PATH"].split(":"))
                self.assertEqual("CODEX_HOME" in env, engine == "gpt")
            temp = self.root.parent / "fake-bin"
            temp.write_text("fixture")
            temp.chmod(0o755)
            self.assertIsNone(self.cli.trusted_binary(temp))
        self.run.side_effect = [subprocess.CompletedProcess([], 0, HELP, ""),
                                subprocess.CompletedProcess([], 0, events(INIT, step(), RESULT), "")]
        self.rt.execute("agy", "fake", "gemini-4-neon-low", "low", False, "synthetic", time.monotonic()+3)
        args = self.run.call_args.args[0]
        self.assertEqual(args[args.index("--model")+1], "gemini-4-neon")
        self.assertEqual(args[args.index("--effort")+1], "low")
        self.assertNotIn("synthetic", " ".join(args))

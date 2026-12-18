"""All management I/O is synthetic or confined to a temporary test home."""

import json
import os
from pathlib import Path
import plistlib
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from bridge.runtime_config import LABEL, load_config, validate_health_payload, validate_label


def payload(config):
    return {"status": "ok", "service": "ai-translator-cli-bridge", "host": config.host,
            "port": config.port, "instance_id": "97c45d12-408c-48e2-9448-cc96d3cee799",
            "clis": {k: {"available": False} for k in ("gpt", "agy", "grok")}}


class FakeSystem:
    def __init__(self):
        self.service = None
        self.listeners = {}
        self.changes = []
        self.fail = []
        self.disabled = False
        self.unhealthy = set()
        self.pid = 50
        self.clock = 100.
        self.slow = False
        self.wrong_pid = False
        self.after = {}
        self.snapshots = []
        self.last_state = None
        self.health_checks = []

    def now(self):
        return self.clock

    def sleep(self, seconds):
        self.clock += seconds

    def remove_service(self):
        self.listeners.pop(self.port, None)
        self.service = None

    def command(self, *args, deadline=None):
        name = Path(args[0]).name
        op = args[1]
        rc, out, err = 0, "", ""
        if name == "plutil":
            plistlib.loads(Path(args[-1]).read_bytes())
        elif name == "lsof":
            port = int(next(x.split(":")[1] for x in args if x.startswith("-iTCP:")))
            pid = self.listeners.get(port)
            if pid:
                out = f"p{pid + int(self.wrong_pid)}\nf3\nn127.0.0.1:{port}\n"
            else:
                rc = 1
        elif name != "launchctl":
            raise AssertionError("Unexpected external command")
        elif op == "print-disabled":
            value = "disabled" if self.disabled else "enabled"
            out = 'disabled services = {\n "' + LABEL + '" => ' + value + '\n}'
        elif op == "print":
            if args[-1].count("/") == 1:
                out = args[-1] + " = {\n}"
            elif self.service is None:
                rc, err = 113, f'Could not find service "{LABEL}" in domain for user gui: {os.getuid()}'
            else:
                path, plist = self.service
                state, pid = self.snapshots.pop(0) if self.snapshots else ("running", self.pid)
                self.last_state = state
                pid_line = "" if pid is None else f"\tpid = {pid}\n"
                py = plist["ProgramArguments"][0]
                arguments = "\n\t\t".join(plist["ProgramArguments"])
                env = "\n".join(f"\t\t{k} => {v}" for k, v in plist["EnvironmentVariables"].items())
                out = (f"{args[-1]} = {{\n\tactive count = 1\n\tpath = {path}\n"
                       f"\ttype = LaunchAgent\n\tstate = {state}\n\n"
                       f"\tprogram = {py}\n\targuments = {{\n\t\t{arguments}\n\t}}\n\n"
                       f"\tworking directory = {plist['WorkingDirectory']}\n"
                       f"\tstdout path = {plist['StandardOutPath']}\n\tstderr path = {plist['StandardErrorPath']}\n"
                       "\tdefault environment = {\n\t\tPATH => /usr/bin:/bin:/usr/sbin:/sbin\n\t}\n"
                       f"\tenvironment = {{\n{env}\n\t\tXPC_SERVICE_NAME => {LABEL}\n\t}}\n"
                       f"{pid_line}}}")
                if state == "removing" and not self.snapshots:
                    self.remove_service()
        else:
            self.changes.append(op)
            if self.fail and self.fail[0] == op:
                self.fail.pop(0)
                return subprocess.CompletedProcess(args, 1, "", "denied")
            if op in ("bootstrap", "kickstart"):
                if op == "bootstrap":
                    path = Path(args[-1])
                    self.service = path, plistlib.loads(path.read_bytes())
                self.pid += 1
                # Even a matching listener must not make an intermediate state ready.
                self.listeners[self.port] = self.pid
                self.snapshots = [(state, self.pid) for state in self.after.get(op, ())]
            elif op == "bootout":
                self.snapshots = [(state, self.pid) for state in self.after.get(op, ())]
                if not self.snapshots:
                    self.remove_service()
            elif op in ("enable", "disable"):
                self.disabled = op == "disable"
            else:
                raise AssertionError("Unexpected mutation")
        return subprocess.CompletedProcess(args, rc, out, err)

    @property
    def port(self):
        return int(self.service[1]["EnvironmentVariables"].get("BRIDGE_PORT", "8787"))

    def health(self, config, deadline, **kw):
        self.health_checks.append((config.port, self.last_state))
        if self.slow:
            self.clock = deadline
            raise TimeoutError
        data = payload(config)
        if config.port in self.unhealthy:
            data["status"] = "error"
        return data


class Management(unittest.TestCase):
    def setUp(self):
        from bridge import agent_manager as m
        self.m = m
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.system = FakeSystem()
        for obj, name, value in [(m, "command", self.system.command),
                                 (m, "fetch_bridge_health", self.system.health),
                                 (m, "now", self.system.now), (m, "sleep", self.system.sleep),
                                 (subprocess, "run", self.no_real_command)]:
            ctx = patch.object(obj, name, value)
            ctx.start()
            self.addCleanup(ctx.stop)
        self.agent = m.Manager(self.home, LABEL, {})
        self.path = self.home / "Library/LaunchAgents" / (LABEL + ".plist")

    @staticmethod
    def no_real_command(*args, **kwargs):
        raise AssertionError("Real subprocess forbidden")

    def update(self, port=8910):
        return self.m.Manager(self.home, LABEL, {"BRIDGE_PORT": str(port)})

    def test_M25_macos_lsof_single_and_multiple_listeners(self):
        single = "p1410\nf3\nn127.0.0.1:8787\n"
        multiple = (single + "f12\nn[::1]:8787\n"
                    "p1500\nf3\nn*:8787\n"
                    "p1600\nf0\nn[::1]:8787\n"
                    "p1700\nf3\nn192.0.2.1:8787\n")
        for output, host, expected in (
            (single, "127.0.0.1", {1410}),
            (single, "::1", set()),
            (multiple, "127.0.0.1", {1410, 1500}),
            (multiple, "::1", {1410, 1500, 1600}),
        ):
            proc = subprocess.CompletedProcess([], 0, output, "")
            with self.subTest(host=host, expected=expected), patch.object(self.m, "command", return_value=proc):
                self.assertEqual(self.m.listeners(load_config({"BRIDGE_HOST": host})), expected)

    def test_M25_lsof_rejects_malformed_or_incomplete_records(self):
        name = "n127.0.0.1:8787\n"
        good = "p1410\nf3\n" + name
        for output in (
            "", "f3\n" + name, "f3\n" + good, name, "p0\nf3\n" + name, "p1\n" + name,
            "p-1\nf3\n" + name, "p2147483648\nf3\n" + name, "p1\nf2147483648\n" + name,
            "p1\np2\nf3\n" + name, "p1\nf3\nf4\n" + name,
            "p1\nf\n" + name, "p1\nf-1\n" + name, "p1\nf3u\n" + name, "p1\nf３\n" + name,
            good + "x3\n", good + name, good + "f3\n" + name, good + "p2\n", good + "f12\n", good + "p2\nf4\n",
            good + "f12\np2\nf3\n" + name, good.rstrip("\n"),
            good + "f4\nn:8787\n", good + "f4\nn[::1:8787\n", good + "f4\nn*:8788\n",
            good + "f4\nnlocalhost:8787\n", good + "f4\nn999.0.0.1:8787\n",
        ):
            proc = subprocess.CompletedProcess([], 0, output, "")
            with self.subTest(output=output), patch.object(self.m, "command", return_value=proc):
                with self.assertRaises(self.m.ManagementError):
                    self.m.listeners(load_config({}))

    def test_H06_label_and_unrelated_service(self):
        for value in ("", "other", LABEL + "/x", LABEL + "..", LABEL + ".X", LABEL + ".a\n"):
            with self.assertRaises(ValueError):
                validate_label(value)
        self.assertEqual(validate_label(LABEL + ".test-1"), LABEL + ".test-1")
        self.agent.install()
        self.system.changes.clear()
        self.system.service[1]["ProgramArguments"][1] = "/foreign/server.py"
        for action in (self.agent.install, self.agent.restart, self.agent.uninstall, self.agent.status):
            with self.assertRaises(self.m.ManagementError):
                action()
        self.assertFalse(self.system.changes)
        self.assertTrue(self.path.exists())

    def test_H06_plist_symlink_UID_permissions_interpreter(self):
        self.agent.install()
        self.system.changes.clear()
        original = self.path.read_bytes()
        self.assertEqual(plistlib.loads(original)["ProgramArguments"], [sys.executable, "-E", "-s", str(self.m.SERVER)])
        self.path.chmod(0o644)
        with self.assertRaises(self.m.ManagementError):
            self.agent.inspect()
        self.path.chmod(0o666)
        with self.assertRaises(self.m.ManagementError):
            self.agent.uninstall()
        self.path.chmod(0o600)
        with patch("os.getuid", return_value=-1), self.assertRaises(self.m.ManagementError):
            self.agent.install()
        for args in [["/bin/sh", str(self.m.SERVER)], [sys.executable, "/foreign"],
                     [sys.executable, str(self.m.SERVER), "extra"]]:
            data = plistlib.loads(original)
            data["ProgramArguments"] = args
            self.path.write_bytes(plistlib.dumps(data))
            with self.assertRaises(self.m.ManagementError):
                self.agent.restart()
        self.path.unlink()
        external = self.home / "other"
        external.write_bytes(original)
        self.path.symlink_to(external)
        with self.assertRaises(self.m.ManagementError):
            self.agent.uninstall()
        self.assertTrue(self.path.is_symlink())
        self.assertFalse(self.system.changes)

    def test_existing_v2_plist_requires_private_mode_and_original_arguments(self):
        self.agent.install()
        saved = plistlib.loads(self.path.read_bytes())
        saved["EnvironmentVariables"]["AI_TRANSLATOR_PLIST_VERSION"] = "2"
        self.path.write_bytes(plistlib.dumps(saved))
        with self.assertRaises(self.m.ManagementError):
            self.agent.inspect()
        saved["ProgramArguments"] = [sys.executable, str(self.m.SERVER)]
        self.path.write_bytes(plistlib.dumps(saved))
        self.assertIsNotNone(self.agent.inspect())
        self.path.chmod(0o644)
        with self.assertRaises(self.m.ManagementError):
            self.agent.inspect()

    def test_H06_M26_concurrent_manager_lock(self):
        self.agent.install()
        with self.agent.lock(), self.assertRaises(self.m.ManagementError):
            self.agent.uninstall()
        self.assertTrue(self.path.exists())

    def test_M25_L01_wrong_identity_PID_and_five_seconds(self):
        self.agent.install()
        self.system.wrong_pid = True
        with self.assertRaises(self.m.ManagementError):
            self.agent.status()
        self.system.wrong_pid = False
        self.system.slow = True
        self.system.after["kickstart"] = ["xpcproxy", "xpcproxy"]
        start = self.system.now()
        with self.assertRaises(self.m.ManagementError):
            self.agent.restart()
        self.assertAlmostEqual(self.system.now() - start, 5)
        cfg = load_config({})
        valid = payload(cfg)
        for fake in ({"status": "ok"}, dict(valid, status="error"), dict(valid, service="other"),
                     dict(valid, port=9000), dict(valid, host="localhost"),
                     dict(valid, clis=dict(valid["clis"], gpt={"available": 1}))):
            with self.assertRaises(ValueError):
                validate_health_payload(fake, cfg)

    def test_M26_bootstrap_and_health_rollback(self):
        self.agent.install()
        original = self.path.read_bytes()
        for failure in ("bootstrap", "health"):
            if failure == "bootstrap":
                self.system.fail = ["bootstrap"]
            else:
                self.system.unhealthy.add(8910)
            with self.assertRaises(self.m.ManagementError) as err:
                self.update().install()
            self.assertEqual(err.exception.exit_code, 1)
            self.assertEqual(self.path.read_bytes(), original)
            self.assertEqual(self.system.port, 8787)
            self.agent.status()

    def test_M26_first_install_failure_disabled_and_rollback_failure(self):
        self.system.disabled = True
        self.system.fail = ["bootstrap"]
        with self.assertRaises(self.m.ManagementError):
            self.agent.install()
        self.assertFalse(self.path.exists())
        self.assertTrue(self.system.disabled)
        self.agent.install()
        self.system.fail = ["bootstrap", "bootstrap"]
        with self.assertRaises(self.m.ManagementError) as err:
            self.update().install()
        self.assertEqual(err.exception.exit_code, 2)
        self.assertTrue(list(self.path.parent.glob("*.backup-*")))

    def test_M27_failed_bootout_preserves_file_and_repeat_uninstall(self):
        self.agent.install()
        before = self.path.read_bytes()
        self.system.fail = ["bootout"]
        with self.assertRaises(self.m.ManagementError):
            self.agent.uninstall()
        self.assertEqual(self.path.read_bytes(), before)
        self.assertIsNotNone(self.system.service)
        self.agent.uninstall()
        self.agent.uninstall()
        self.assertFalse(self.path.exists())
        self.assertIsNone(self.system.service)

    def test_M28_L02_install_repeat_restart_use_plist(self):
        self.agent.install()
        self.agent.install()
        self.update().restart()
        self.update().status()
        data = plistlib.loads(self.path.read_bytes())
        env = data["EnvironmentVariables"]
        self.assertEqual((env["BRIDGE_HOST"], env["BRIDGE_PORT"]), ("127.0.0.1", "8787"))
        self.assertEqual(data["StandardErrorPath"], "/dev/null")
        self.assertEqual(data["StandardOutPath"], "/dev/null")
        self.assertEqual(env["AI_TRANSLATOR_PLIST_VERSION"], "3")
        self.assertEqual(self.system.port, 8787)
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)

    def test_M29_refuse_occupied_port_before_bootout(self):
        self.agent.install()
        self.system.changes.clear()
        self.system.listeners[8910] = 999
        with self.assertRaises(self.m.ManagementError):
            self.update().install()
        self.assertEqual(self.system.port, 8787)
        self.assertFalse(self.system.changes)

    def load_running_v1(self):
        old = {
            "Label": LABEL, "ProgramArguments": [sys.executable, str(self.m.SERVER)],
            "EnvironmentVariables": {"HOME": str(self.home), "PATH": "/usr/bin:/bin",
                                     "LANG": "en_US.UTF-8", "PYTHONUNBUFFERED": "1"},
            "RunAtLoad": True, "KeepAlive": True, "ThrottleInterval": 5,
            "WorkingDirectory": tempfile.gettempdir(),
            "StandardOutPath": str(self.home / "Library/Logs/ai-translator-bridge.log"),
            "StandardErrorPath": str(self.home / "Library/Logs/ai-translator-bridge.err.log"),
        }
        (self.home / "Library").mkdir(mode=0o700)
        self.path.parent.mkdir(mode=0o700)
        self.path.write_bytes(plistlib.dumps(old))
        self.path.chmod(0o644)
        self.system.service = self.path, old
        self.system.listeners[8787] = self.system.pid

    def test_H06_M28_legacy_missing_host_and_port(self):
        self.load_running_v1()
        self.assertEqual(self.update().status()["port"], 8787)
        self.update().install()
        self.assertEqual(self.system.port, 8910)

    def test_H06_M26_running_v1_upgrade_on_same_port(self):
        self.load_running_v1()
        self.assertEqual(self.agent.status()["port"], 8787)
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o644)
        self.agent.install()
        self.assertEqual(self.system.changes, ["bootout", "bootstrap"])
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        upgraded = plistlib.loads(self.path.read_bytes())
        self.assertEqual(upgraded["EnvironmentVariables"]["AI_TRANSLATOR_PLIST_VERSION"], "3")
        self.assertEqual(upgraded["ProgramArguments"], [sys.executable, "-E", "-s", str(self.m.SERVER)])
        self.assertEqual(upgraded["StandardOutPath"], "/dev/null")
        self.assertEqual(upgraded["StandardErrorPath"], "/dev/null")
        self.assertEqual(self.agent.status()["port"], 8787)

    def test_M26_M29_v1_upgrade_stops_before_bootout_on_ambiguous_listeners(self):
        self.load_running_v1()
        original = self.path.read_bytes()

        def extra_listener(*args, **kw):
            proc = self.system.command(*args, **kw)
            if args[0] == "/usr/sbin/lsof":
                proc.stdout += suffix
            return proc

        for suffix in ("f12\n", "p900\nf3\nn*:8787\n"):
            with self.subTest(suffix=suffix), patch.object(self.m, "command", extra_listener):
                with self.assertRaises(self.m.ManagementError):
                    self.agent.install()
                self.assertFalse(self.system.changes)
                self.assertEqual(self.path.read_bytes(), original)
                self.assertEqual(self.path.stat().st_mode & 0o777, 0o644)

    def test_M26_failed_v1_upgrade_restores_running_legacy_service(self):
        self.load_running_v1()
        original = self.path.read_bytes()
        self.system.fail = ["bootstrap"]
        with self.assertRaises(self.m.ManagementError) as err:
            self.agent.install()
        self.assertEqual(err.exception.exit_code, 1)
        self.assertEqual(self.system.changes, ["bootout", "bootstrap", "bootstrap"])
        self.assertEqual(self.path.read_bytes(), original)
        self.assertEqual(self.agent.status()["port"], 8787)

    def test_H06_M26_unloaded_rollback_and_lint_failure(self):
        self.agent.install()
        self.system.listeners.clear()
        self.system.service = None
        original = self.path.read_bytes()
        self.system.fail = ["bootstrap"]
        with self.assertRaises(self.m.ManagementError):
            self.update().install()
        self.assertEqual(original, self.path.read_bytes())
        self.assertIsNone(self.system.service)
        self.agent.restart()
        self.system.changes.clear()
        old = self.system.command
        def fail_lint(*args, **kw):
            if "plutil" in args[0]:
                return subprocess.CompletedProcess(args, 1, "", "invalid")
            return old(*args, **kw)
        with patch.object(self.m, "command", fail_lint), self.assertRaises(self.m.ManagementError):
            self.agent.install()
        self.assertFalse(self.system.changes)

    def test_H06_L02_missing_saved_python_cannot_restart(self):
        self.agent.install()
        data = plistlib.loads(self.path.read_bytes())
        data["ProgramArguments"][0] = str(self.home / "missing/python3")
        self.path.write_bytes(plistlib.dumps(data))
        self.system.service = self.path, data
        self.system.changes.clear()
        with self.assertRaises(self.m.ManagementError):
            self.agent.restart()
        self.assertFalse(self.system.changes)
        self.agent.status()
        self.agent.uninstall()

    def test_M29_verified_and_unknown_hints(self):
        self.agent.install()
        with patch.object(self.m, "Manager", return_value=self.agent), patch.object(sys, "platform", "darwin"):
            self.assertIn("launchagent.sh", self.m.occupied_hint(load_config({})))
            with patch.object(self.m, "fetch_bridge_health", side_effect=OSError):
                hint = self.m.occupied_hint(load_config({"BRIDGE_PORT":"8991"}))
                self.assertIn("BRIDGE_PORT", hint)
                self.assertNotIn("kill", hint)


    def test_H06_M25_nested_launchctl_fields_and_ambiguous_service(self):
        self.agent.install()
        self.system.changes.clear()
        def nested(*args, **kw):
            proc = self.system.command(*args, **kw)
            if args[1] == "print" and args[-1] == self.agent.target:
                proc.stdout = proc.stdout[:-1] + "\tresource coalition = {\n\t\tstate = active\n\t}\n}"
            return proc
        with patch.object(self.m, "command", nested):
            self.agent.status()
        with patch.object(self.m, "command", return_value=subprocess.CompletedProcess([], 1, "", "denied")):
            with self.assertRaises(self.m.ManagementError):
                self.agent.uninstall()
        self.assertFalse(self.system.changes)
        self.assertTrue(self.path.exists())

    def test_M25_M26_v1_upgrade_waits_for_xpcproxy_after_bootstrap(self):
        self.load_running_v1()
        self.system.after["bootstrap"] = ["xpcproxy", "xpcproxy"]
        self.assertEqual(self.agent.install()["port"], 8787)
        self.assertEqual(self.system.changes, ["bootout", "bootstrap"])
        self.assertEqual(self.system.health_checks, [(8787, "running")])
        self.assertEqual(self.agent.inspect().plist["EnvironmentVariables"]["AI_TRANSLATOR_PLIST_VERSION"], "3")

    def test_M25_M26_install_waits_for_scheduled_spawn_before_and_after_bootstrap(self):
        self.load_running_v1()
        self.system.snapshots = [("spawn scheduled", None), ("spawning", None),
                                 ("xpcproxy", self.system.pid)]
        self.system.after["bootstrap"] = ["spawn scheduled", "spawning", "xpcproxy"]
        self.assertEqual(self.agent.install()["port"], 8787)
        self.assertEqual(self.system.changes, ["bootout", "bootstrap"])
        self.assertEqual(self.system.health_checks, [(8787, "running")])

    def test_M26_stuck_scheduled_spawn_times_out_before_any_change(self):
        self.load_running_v1()
        self.system.snapshots = [("spawn scheduled", None)] * 100
        start = self.system.now()
        with self.assertRaises(self.m.ManagementError):
            self.agent.install()
        self.assertAlmostEqual(self.system.now() - start, 5)
        self.assertFalse(self.system.health_checks)
        self.assertFalse(self.system.changes)

    def test_M25_restart_waits_for_xpcproxy_after_kickstart(self):
        self.load_running_v1()
        self.system.after["kickstart"] = ["xpcproxy", "xpcproxy"]
        self.assertEqual(self.agent.restart()["port"], 8787)
        self.assertEqual(self.system.changes, ["kickstart"])
        self.assertEqual(self.system.health_checks, [(8787, "running")])

    def test_M25_status_waits_for_running_even_with_matching_pid(self):
        self.load_running_v1()
        pid = self.system.pid
        self.system.snapshots = [("spawning", None), ("spawning", pid), ("xpcproxy", None),
                                 ("xpcproxy", pid), ("xpcproxy", pid)]
        self.assertEqual(self.agent.status()["port"], 8787)
        self.assertEqual(self.system.health_checks, [(8787, "running")])
        self.assertFalse(self.system.changes)

    def test_M25_L01_stuck_xpcproxy_times_out_without_probing_health(self):
        self.load_running_v1()
        self.system.after["kickstart"] = ["xpcproxy"] * 100
        start = self.system.now()
        with self.assertRaises(self.m.ManagementError) as err:
            self.agent.restart()
        self.assertEqual(err.exception.exit_code, 1)
        self.assertAlmostEqual(self.system.now() - start, 5)
        self.assertFalse(self.system.health_checks)

    def test_H06_M25_unknown_state_or_invalid_pid_fails_immediately(self):
        self.load_running_v1()
        start = self.system.now()
        for state, pid in (("unknown", 50), ("xpcproxy extra", 50), ("running", None),
                           ("spawn scheduled extra", 50), ("spawn scheduled", "0"),
                           ("spawning", 0), ("xpcproxy", -1), ("xpcproxy", ""),
                           ("spawning", "３"), ("xpcproxy", 2147483648),
                           ("removing", "bad"), ("xpcproxy", "50\n\tpid = 50")):
            with self.subTest(state=state, pid=pid):
                self.system.snapshots = [(state, pid), ("running", 50)]
                with self.assertRaises(self.m.ManagementError):
                    self.agent.ready(self.agent.inspect())
                self.assertEqual(self.system.now(), start)
        self.assertFalse(self.system.health_checks)
        self.assertFalse(self.system.changes)

    def test_M27_uninstall_accepts_xpcproxy_to_running_then_waits_for_removal(self):
        self.load_running_v1()
        self.system.snapshots = [("xpcproxy", self.system.pid)]
        self.system.after["bootout"] = ["removing", "removing"]
        self.agent.uninstall()
        self.assertEqual(self.system.changes, ["bootout"])
        self.assertIsNone(self.system.service)
        self.assertFalse(self.path.exists())

    def test_M27_uninstall_during_scheduled_spawn_rechecks_pid(self):
        self.load_running_v1()
        self.system.snapshots = [("spawn scheduled", self.system.pid + 1), ("spawning", self.system.pid)]
        with self.assertRaises(self.m.ManagementError):
            self.agent.uninstall()
        self.assertFalse(self.system.changes)
        self.system.snapshots = [("spawn scheduled", None), ("spawning", self.system.pid)]
        self.agent.uninstall()
        self.assertEqual(self.system.changes, ["bootout"])
        self.assertFalse(self.path.exists())

    def test_H06_M27_uninstall_rejects_pid_change_during_startup(self):
        self.load_running_v1()
        self.system.snapshots = [("xpcproxy", self.system.pid + 1)]
        with self.assertRaises(self.m.ManagementError):
            self.agent.uninstall()
        self.assertFalse(self.system.changes)
        self.assertTrue(self.path.exists())

    def test_M25_restart_during_removal_bootstraps_after_disappearance(self):
        self.load_running_v1()
        self.system.snapshots = [("removing", self.system.pid), ("removing", None)]
        self.system.after["bootstrap"] = ["spawning", "xpcproxy"]
        self.assertEqual(self.agent.restart()["port"], 8787)
        self.assertEqual(self.system.changes, ["bootstrap"])

    def test_M26_upgrade_during_spawn_checks_ownership_before_switch(self):
        self.load_running_v1()
        self.system.snapshots = [("spawning", None), ("xpcproxy", self.system.pid)]
        self.assertEqual(self.agent.install()["port"], 8787)
        self.assertEqual(self.system.changes, ["bootout", "bootstrap"])

    def test_M26_M29_inactive_service_cannot_claim_a_listener_by_pid(self):
        self.load_running_v1()
        self.system.snapshots = [("waiting", self.system.pid)] * 2
        with self.assertRaises(self.m.ManagementError) as err:
            self.agent.install()
        self.assertEqual(err.exception.exit_code, 1)
        self.assertFalse(self.system.changes)

    def test_M26_failed_upgrade_waits_for_xpcproxy_on_v1_rollback(self):
        self.load_running_v1()
        original = self.path.read_bytes()
        self.system.after["bootstrap"] = ["xpcproxy", "xpcproxy"]
        self.system.after["bootout"] = ["removing"]
        self.system.unhealthy.add(8910)
        with self.assertRaises(self.m.ManagementError) as err:
            self.update().install()
        self.assertEqual(err.exception.exit_code, 1)
        self.assertEqual(self.system.changes, ["bootout", "bootstrap", "bootout", "bootstrap"])
        self.assertEqual(self.path.read_bytes(), original)
        self.assertEqual(self.system.health_checks[-1], (8787, "running"))
        self.assertFalse(list(self.path.parent.glob("*.backup-*")))
        self.assertEqual(self.agent.status()["port"], 8787)

    def test_M26_disabled_state_restored_even_if_rollback_cannot_restart(self):
        self.agent.install()
        self.system.disabled = True
        self.system.fail = ["bootstrap", "bootstrap"]
        with self.assertRaises(self.m.ManagementError):
            self.update().install()
        self.assertTrue(self.system.disabled)

    def test_H06_M27_changed_file_during_stop_never_removed(self):
        self.agent.install()
        def changed(*args, **kw):
            proc = self.system.command(*args, **kw)
            if args[1] == "bootout":
                self.path.write_bytes(b"unrelated")
            return proc
        with patch.object(self.m, "command", changed), self.assertRaises(self.m.ManagementError):
            self.agent.uninstall()
        self.assertEqual(self.path.read_bytes(), b"unrelated")


    def test_H06_foreign_parent_symlink_never_written(self):
        self.agent.home.joinpath("Library").symlink_to(self.home)
        with self.assertRaises(self.m.ManagementError):
            self.agent.install()
        self.assertFalse((self.home / "LaunchAgents").exists())
        self.assertFalse(self.system.changes)

    def test_M25_failed_listener_on_restart_is_not_success(self):
        self.agent.install()
        self.system.wrong_pid = True
        with self.assertRaises(self.m.ManagementError):
            self.agent.restart()

    def test_M28_invalid_config_does_not_replace_or_stop(self):
        self.agent.install()
        self.system.changes.clear()
        with self.assertRaises(self.m.ManagementError):
            self.update(port=0).install()
        self.assertFalse(self.system.changes)


class Shell(unittest.TestCase):
    def test_L02_bash_resolver_with_custom_and_old_python(self):
        script = Path("bridge/python.sh").resolve()
        with tempfile.TemporaryDirectory() as tmp:
            fake = Path(tmp) / "python"
            for code in (0, 1):
                fake.write_text("#!/bin/sh\nexit " + str(code) + "\n")
                fake.chmod(0o700)
                result = subprocess.run(["/bin/bash", "-c", 'source "$1"; resolve_bridge_python',
                                         "test", str(script)], capture_output=True, text=True, shell=False,
                                        env={"BRIDGE_PYTHON": str(fake), "PATH": ""})
                self.assertEqual(result.returncode == 0, code == 0)
                if not code:
                    self.assertEqual(result.stdout.strip(), str(fake))


class HealthTransport(unittest.TestCase):
    def test_M25_M14_L01_no_redirect_no_proxy_and_private_ready_check(self):
        from bridge import management_health as h
        import time
        cfg = load_config({})
        data = dict(payload(cfg), pid=33)
        body = json.dumps(data).encode()
        response = b"HTTP/1.1 200 OK\r\nContent-Length: %d\r\n\r\n" % len(body) + body
        with patch.object(h.socket, "socket") as make:
            client = make.return_value.__enter__.return_value
            client.recv.side_effect = [response[:37], response[37:]]
            self.assertEqual(h.fetch_bridge_health(cfg, time.monotonic()+1)["status"], "ok")
            client.connect.assert_called_with(("127.0.0.1", 8787))
            client.recv.side_effect = [b"HTTP/1.1 301 Moved\r\nLocation: https://example.org/\r\nContent-Length: 0\r\n\r\n"]
            with self.assertRaises(ValueError):
                h.fetch_bridge_health(cfg, time.monotonic()+1)
            strict = load_config({"BRIDGE_AUTH_MODE":"strict", "BRIDGE_EXTENSION_IDS":"a"*32})
            client.recv.side_effect = [b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n", body, b""]
            with patch.object(h, "checked_socket", return_value="/synthetic"):
                self.assertEqual(h.fetch_bridge_health(strict, time.monotonic()+1, label=LABEL, pid=33), data)
                client.recv.side_effect = [b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n", body, b""]
                with self.assertRaises(ValueError):
                    h.fetch_bridge_health(strict, time.monotonic()+1, label=LABEL, pid=34)
            with patch.object(h.time, "monotonic", side_effect=[0, .1, .3, .4, .6, .7, 1.1]):
                client.recv.side_effect = [b"x"] * 10
                with self.assertRaises(TimeoutError):
                    h.fetch_bridge_health(cfg, 1)

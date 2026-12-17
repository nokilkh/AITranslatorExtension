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

    def now(self):
        return self.clock

    def sleep(self, seconds):
        self.clock += seconds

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
                out = f"p{pid + int(self.wrong_pid)}\nn127.0.0.1:{port}\n"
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
                py, server = plist["ProgramArguments"]
                env = "\n".join(f"\t\t{k} => {v}" for k, v in plist["EnvironmentVariables"].items())
                out = (args[-1] + " = {\n\tpath = " + str(path) + "\n\tstate = running\n"
                       f"\tprogram = {py}\n\targuments = {{\n\t\t{py}\n\t\t{server}\n\t}}\n"
                       f"\tworking directory = {plist['WorkingDirectory']}\n"
                       f"\tenvironment = {{\n{env}\n\t}}\n\tpid = {self.pid}\n}}")
        else:
            self.changes.append(op)
            if self.fail and self.fail[0] == op:
                self.fail.pop(0)
                return subprocess.CompletedProcess(args, 1, "", "denied")
            if op == "bootstrap":
                path = Path(args[-1])
                self.service = path, plistlib.loads(path.read_bytes())
                self.pid += 1
                self.listeners[self.port] = self.pid
            elif op == "bootout":
                self.listeners.pop(self.port, None)
                self.service = None
            elif op == "kickstart":
                self.pid += 1
                self.listeners[self.port] = self.pid
            elif op in ("enable", "disable"):
                self.disabled = op == "disable"
            else:
                raise AssertionError("Unexpected mutation")
        return subprocess.CompletedProcess(args, rc, out, err)

    @property
    def port(self):
        return int(self.service[1]["EnvironmentVariables"].get("BRIDGE_PORT", "8787"))

    def health(self, config, deadline, **kw):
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
        self.assertEqual(env["AI_TRANSLATOR_PLIST_VERSION"], "2")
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


    def test_H06_M28_legacy_missing_host_and_port(self):
        self.agent.install()
        old = plistlib.loads(self.path.read_bytes())
        env = old["EnvironmentVariables"]
        for key in self.m.VERSION_KEYS | {"BRIDGE_PORT", "BRIDGE_HOST"}:
            env.pop(key)
        old["StandardOutPath"] = str(self.home / "Library/Logs/ai-translator-bridge.log")
        old["StandardErrorPath"] = str(self.home / "Library/Logs/ai-translator-bridge.err.log")
        self.path.write_bytes(plistlib.dumps(old))
        self.system.service = self.path, old
        self.update().status()
        self.update().install()
        self.assertEqual(self.system.port, 8910)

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

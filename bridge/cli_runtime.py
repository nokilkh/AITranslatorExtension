"""All subprocesses pass through the same slot budget and per-call workspace."""
from contextlib import contextmanager, ExitStack
import errno
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import threading
import time

if __package__:
    from .runtime_config import BridgeError, PROJECT, check_private_directory, read_private_file
else:
    from runtime_config import BridgeError, PROJECT, check_private_directory, read_private_file

GROK_MODEL_PATTERN = re.compile(r"(?:cursor-)?grok-[a-zA-Z0-9][a-zA-Z0-9._-]*")
NAMES = {"gpt": "codex", "agy": "agy", "grok": "cursor-agent"}
MODES = {"gpt": "read-only", "agy": "sandbox-plan", "grok": "sandbox-ask"}
ANSI = re.compile(r"\x1B(?:[@-Z\\-_]|\[[0-?]*[ -/]*[@-~])")


def remaining(deadline):
    budget = deadline - time.monotonic()
    if budget <= 0:
        raise BridgeError("timeout")
    return budget


def validate_sandbox_root(raw):
    temp = Path(tempfile.gettempdir()).resolve(strict=True)
    root = Path(raw) if raw is not None else temp / f"ai-translator-cli-sandbox-v2-{os.getuid()}"
    # macOS /var and /tmp may themselves be aliases of the system temp prefix.
    if not root.is_absolute() or ".." in root.parts:
        raise ValueError
    original = Path(tempfile.gettempdir())
    if root.is_relative_to(original):
        root = temp / root.relative_to(original)
    if (root == temp or not root.is_relative_to(temp) or root.is_relative_to(PROJECT)
            or root.is_relative_to(Path.home().resolve()) or root.resolve() != root):
        raise ValueError
    for parent in root.parents:
        if parent == temp:
            break
        check_private_directory(parent)
    root.mkdir(mode=0o700, exist_ok=True)
    check_private_directory(root)
    return root


def fingerprint(binary):
    if not binary:
        return (None,)
    try:
        st = os.stat(binary)
        return (os.path.realpath(binary), st.st_dev, st.st_ino, st.st_mtime_ns, st.st_size)
    except OSError:
        return (binary,)


@contextmanager
def cli_workspace(raw):
    with ExitStack() as cleanup:
        try:
            folder = tempfile.TemporaryDirectory(prefix="run-", dir=validate_sandbox_root(raw))
            outer = Path(cleanup.enter_context(folder))
            check_private_directory(outer)
            path = outer / "workspace"
            path.mkdir(mode=0o700)
            check_private_directory(path)
            if path.resolve() != path or any(path.iterdir()):
                raise ValueError
        except (OSError, RuntimeError, ValueError):
            raise BridgeError("unsafe_cli_capability") from None
        yield path


def cli_environment():
    # Only essentials for account lookup, locale, certificates and system paths.
    keys = ("HOME", "PATH", "TMPDIR", "LANG", "LC_ALL", "LC_CTYPE", "USER", "LOGNAME",
            "SHELL", "TERM", "NO_COLOR", "CODEX_HOME", "SSL_CERT_FILE", "SSL_CERT_DIR",
            "HTTPS_PROXY", "HTTP_PROXY", "NO_PROXY", "https_proxy", "http_proxy", "no_proxy")
    return {key: os.environ[key] for key in keys if key in os.environ}


def diagnostic_code(code):
    return {"authentication_error": "auth_error", "unauthorized": "auth_error",
            "invalid_api_key": "auth_error", "auth_error": "auth_error", "401": "auth_error",
            "403": "auth_error", "rate_limit_exceeded": "rate_limit", "429": "rate_limit",
            "rate_limit": "rate_limit", "invalid_model": "invalid_model",
            "model_not_found": "invalid_model", "network_error": "network_error",
            "econnrefused": "network_error", "etimedout": "network_error"}.get(
                str(code).lower(), "cli_error")


def _classify_cli_error(label, returncode, stderr_text, stdout_text):
    text = ANSI.sub("", stderr_text or "").strip()
    try:
        obj = json.loads(text)
    except (ValueError, RecursionError):
        obj = None
    code = "cli_error"
    if isinstance(obj, dict) and isinstance(obj.get("error"), dict):
        code = diagnostic_code(obj["error"].get("code"))
    else:
        text = re.sub(r"^(?:error|fatal):\s*", "", text.lower())
        for kind, pattern in (
            ("network_error", r"network error|econnrefused|etimedout|connection reset"),
            ("auth_error", r"not logged in|authentication required|unauthorized|invalid api key|(?:http )?40[13]"),
            ("rate_limit", r"(?:http )?429|rate limit exceeded|usage limit reached|too many requests"),
            ("invalid_model", r"unknown model|unsupported model|model not found|invalid model"),
        ):
            if re.fullmatch(pattern + r"\.?", text):
                code = kind
                break
    return str(BridgeError(code)), code


def _tool_event(obj):
    if isinstance(obj, list):
        return any(_tool_event(x) for x in obj)
    if not isinstance(obj, dict):
        return False
    for key, value in obj.items():
        if "tool" in key.lower() and value:
            return True
        if key in ("type", "event", "kind", "step_type") and isinstance(value, str):
            if re.search("tool|command|file_|mcp|search|browser|terminal", value, re.I):
                return True
        if _tool_event(value):
            return True
    return False


def parse_agy_stream(stdout):
    result = None
    seen = False
    try:
        for line in stdout.splitlines():
            if not line.strip():
                continue
            item = json.loads(line)
            if not isinstance(item, dict) or result is not None:
                raise BridgeError("cli_error")
            if _tool_event(item):
                raise BridgeError("unsafe_cli_capability")
            event = item.get("event")
            if event == "error" or item.get("error") or item.get("is_error"):
                info = item.get("error")
                code = diagnostic_code((info if isinstance(info, dict) else item).get("code"))
                raise BridgeError(code, 502)
            if event == "init":
                if seen or not isinstance(item.get("session_id"), str) or not item["session_id"]:
                    raise BridgeError("cli_error")
            elif event == "step_update":
                if not isinstance(item.get("step"), dict):
                    raise BridgeError("cli_error")
            elif event == "result":
                if item.get("status", "success") not in ("success", "ok") or item.get("success", True) is not True:
                    raise BridgeError("cli_error")
                result = item.get("response")
                if not isinstance(result, str) or not result.strip():
                    raise BridgeError("empty_output")
                result.encode("utf-8")
            else:
                raise BridgeError("cli_error")
            seen = True
    except (json.JSONDecodeError, UnicodeError, RecursionError):
        raise BridgeError("cli_error") from None
    if result is None:
        raise BridgeError("empty_output")
    return result.strip()


class CliRuntime:
    def __init__(self, config):
        self.config = config
        self.slots = threading.BoundedSemaphore(config.max_concurrency)
        self.probes = threading.BoundedSemaphore(2)
        self._agy_help = None
        self._tool_alert = None
        self._probe_lock = threading.Lock()

    @contextmanager
    def _slot(self, semaphore, deadline, check):
        end = min(deadline, time.monotonic() + self.config.queue_wait_sec)
        while True:
            check()
            remaining(deadline)
            wait = end - time.monotonic()
            if wait <= 0:
                raise BridgeError("overloaded")
            if semaphore.acquire(timeout=min(0.05, wait)):
                break
        try:
            check()
            remaining(deadline)
            if time.monotonic() >= end:
                raise BridgeError("overloaded")
            yield
        finally:
            semaphore.release()

    def _run(self, cmd, path, deadline, data=None, start=lambda: None):
        options = {"stdin": subprocess.DEVNULL} if data is None else {"input": data}
        env = cli_environment()
        start()
        try:
            proc = subprocess.run(cmd, shell=False, cwd=str(path), env=env, encoding="utf-8",
                                  capture_output=True, timeout=remaining(deadline), **options)
        except subprocess.TimeoutExpired:
            raise BridgeError("timeout") from None
        except OSError as exc:
            if exc.errno == errno.E2BIG:
                raise BridgeError("prompt_too_large") from None
            if exc.errno == errno.ENOENT:
                raise BridgeError("cli_not_found") from None
            raise BridgeError("cli_error") from None
        remaining(deadline)
        return proc

    def probe(self, binary, arg, deadline, check=lambda: None):
        if self.config.require_verified_no_tools:
            raise BridgeError("unsafe_cli_capability")
        deadline = min(deadline, time.monotonic() + self.config.discovery_timeout_sec)
        with self._slot(self.probes, deadline, check), self._slot(self.slots, deadline, check):
            with cli_workspace(self.config.sandbox_dir) as path:
                proc = self._run([binary, arg], path, deadline, start=check)
                if proc.returncode:
                    raise BridgeError("cli_error")
                return proc.stdout + ("\n" + proc.stderr if arg == "--help" else "")

    def _transport(self, engine, binary, deadline, check):
        if engine != "agy":
            return "stdin"
        mode = self.config.agy_input_mode
        if mode == "stream-json":
            return "stdin-stream-json"
        if mode == "argv":
            return "argv"
        key = fingerprint(binary)
        # Do not switch transport after a prompt has been submitted.
        with self._probe_lock:
            if self._agy_help is not None and self._agy_help[0] == key:
                return self._agy_help[1]
        help_text = self.probe(binary, "--help", deadline, check)
        supported = all(re.search(flag + r"[^\n]*\bstream-json\b", help_text)
                        for flag in ("--input-format", "--output-format"))
        transport = "stdin-stream-json" if supported else "argv"
        with self._probe_lock:
            self._agy_help = (key, transport)
        return transport

    def capabilities(self, engine, binary, *, probe=True):
        reason = None
        notes = ["no_tools_unverified"]
        transport = "stdin" if engine != "agy" else "unknown"
        if not binary:
            reason = "cli_not_found"
        elif self.config.require_verified_no_tools:
            reason = "unsafe_cli_capability"
        else:
            try:
                with cli_workspace(self.config.sandbox_dir):
                    pass
                try:
                    if probe:
                        transport = self._transport(engine, binary, time.monotonic() + 2, lambda: None)
                except BridgeError:
                    notes.append("transport_probe_pending")
            except (OSError, ValueError, RuntimeError):
                reason = "unsafe_cli_capability"
                notes.append("workspace_unavailable")
        if engine == "agy" and self._tool_alert == fingerprint(binary):
            notes.append("tool_event_rejected")
        if transport == "argv":
            notes.append("prompt_visible_in_process_arguments")
        if transport == "stdin-stream-json":
            notes.append("stream_protocol_not_live_verified")
        return {"available": reason is None, "availability_code": reason,
                "bin": NAMES[engine] if binary else None, "sandbox_mode": MODES[engine],
                "read_only_enforced": engine == "gpt" and reason is None,
                "tools_disabled_verified": False, "input_transport": transport,
                "capability_notes": notes}

    def _parse_stream(self, binary, stdout):
        try:
            return parse_agy_stream(stdout)
        except BridgeError as exc:
            if exc.code == "unsafe_cli_capability":
                self._tool_alert = fingerprint(binary)
            raise

    def execute(self, engine, binary, model, effort, fast, prompt, deadline, *,
                allowed=frozenset(), check=lambda: None, start=lambda: None, timings=None):
        if self.config.require_verified_no_tools:
            raise BridgeError("unsafe_cli_capability")
        if not binary:
            raise BridgeError("cli_not_found")
        if engine == "grok" and (not GROK_MODEL_PATTERN.fullmatch(model) or model not in allowed):
            raise BridgeError("invalid_model")
        if engine == "agy" and len(prompt.encode("utf-8")) > self.config.agy_max_prompt_bytes:
            raise BridgeError("prompt_too_large")
        check()
        transport = self._transport(engine, binary, deadline, check)
        wait = time.monotonic()
        with self._slot(self.slots, deadline, check):
            now = time.monotonic()
            if timings is not None:
                timings["queue"] += (now - wait) * 1000
            with cli_workspace(self.config.sandbox_dir) as cwd:
                data = prompt
                if engine == "gpt":
                    output = cwd.parent / "reply"
                    output.touch(mode=0o600, exist_ok=False)
                    tier = "fast" if fast else "default"
                    cmd = [binary, "exec", "--ephemeral", "--skip-git-repo-check",
                           "--ignore-user-config", "--ignore-rules", "-s", "read-only",
                           "-C", str(cwd), "-m", model, "-c", f'service_tier="{tier}"']
                    if effort:
                        cmd.extend(["-c", f'model_reasoning_effort="{effort}"'])
                    cmd.extend(["-o", str(output), "-"])
                elif engine == "agy":
                    cmd = [binary, "--disable-slash-commands", "--sandbox", "--mode", "plan",
                           "--model", model]
                    if effort:
                        cmd.extend(["--effort", effort])
                    if transport == "stdin-stream-json":
                        cmd.extend(["--input-format", "stream-json", "--output-format", "stream-json"])
                        data = json.dumps({"event": "user", "message": {"content": prompt}},
                                          ensure_ascii=False) + "\n"
                    else:
                        cmd.extend(["--output-format", "text", "-p=" + prompt])
                        data = None
                elif engine == "grok":
                    cmd = [binary, "-p", "--mode", "ask", "--sandbox", "enabled", "--model",
                           model, "--output-format", "text", "--workspace", str(cwd)]
                else:
                    raise BridgeError("invalid_model")
                proc = self._run(cmd, cwd, deadline, data, start)
                if timings is not None:
                    timings["cli"] = (time.monotonic() - now) * 1000
                if proc.returncode:
                    if transport == "stdin-stream-json" and proc.stdout:
                        self._parse_stream(binary, proc.stdout)
                    _, code = _classify_cli_error(engine, proc.returncode, proc.stderr, proc.stdout)
                    raise BridgeError(code, 502)
                if transport == "stdin-stream-json":
                    return self._parse_stream(binary, proc.stdout)
                text = proc.stdout
                if engine == "gpt":
                    raw, _ = read_private_file(output, max_bytes=16 * 1024 * 1024)
                    text = raw.decode("utf-8").strip() or text
                text = ANSI.sub("", text).strip()
                if not text:
                    raise BridgeError("empty_output")
                return text

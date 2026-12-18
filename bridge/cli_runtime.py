"""All subprocesses pass through the same slot budget and per-call workspace."""
from contextlib import contextmanager, ExitStack
import errno
import json
import os
import pwd
from pathlib import Path
import re
import selectors
import stat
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
MODES = {"gpt": "read-only", "agy": "sandbox", "grok": "sandbox-ask"}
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


MAX_STDOUT = 4 * 1024 * 1024
MAX_STDERR = 256 * 1024
MAX_CATALOG = 2 * 1024 * 1024
SYSTEM_PATH = "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"


def trusted_binary(candidate):
    path = Path(candidate)
    if not path.is_absolute() or ".." in path.parts:
        return None
    try:
        real = path.resolve(strict=True)
        info = real.stat()
        if (not stat.S_ISREG(info.st_mode) or info.st_uid not in (0, os.getuid())
                or info.st_mode & 0o6022 or not os.access(real, os.X_OK)):
            return None
        temp = Path(tempfile.gettempdir()).resolve()
        for parent in {real.parent, path.parent.resolve(strict=True)}:
            if parent.is_relative_to(PROJECT) or parent.is_relative_to(temp):
                return None
            directory = parent.stat()
            if directory.st_uid not in (0, os.getuid()) or directory.st_mode & 0o002:
                return None
        # Preserve the invoked basename for multi-call launchers.
        return str(path)
    except (OSError, RuntimeError, ValueError):
        return None


def cli_environment(engine):
    env = {"HOME": pwd.getpwuid(os.getuid()).pw_dir, "PATH": SYSTEM_PATH, "NO_COLOR": "1", "LANG": "en_US.UTF-8"}
    if engine == "gpt" and os.path.isabs(os.environ.get("CODEX_HOME", "")):
        env["CODEX_HOME"] = os.environ["CODEX_HOME"]
    return env


@contextmanager
def bounded_output(stdout_limit):
    # Drain both pipes concurrently even while subprocess.run writes stdin.
    # Close a full pipe immediately. A writer that ignores it still has a deadline.
    buffers = [bytearray(), bytearray()]
    limits = (stdout_limit, MAX_STDERR)
    done = threading.Event()
    failed = threading.Event()
    with ExitStack() as stack:
        selector = stack.enter_context(selectors.DefaultSelector())
        writers = []
        for index in range(2):
            r, w = os.pipe()
            reader = stack.enter_context(os.fdopen(r, "rb", buffering=0))
            writers.append(stack.enter_context(os.fdopen(w, "wb", buffering=0)))
            selector.register(reader, selectors.EVENT_READ, index)

        def drain():
            try:
                while selector.get_map():
                    ready = selector.select(.05)
                    if not ready and done.is_set():
                        # A descendant kept a descriptor open. Do not wait for it.
                        if not selector.select(0):
                            failed.set()
                            break
                    for key, _ in ready:
                        i = key.data
                        chunk = key.fileobj.read(min(65536, limits[i] + 1 - len(buffers[i])))
                        buffers[i].extend(chunk)
                        if not chunk or len(buffers[i]) > limits[i]:
                            selector.unregister(key.fileobj)
                            key.fileobj.close()
            except (OSError, ValueError):
                failed.set()

        worker = threading.Thread(target=drain, daemon=True)
        worker.start()
        try:
            yield writers, buffers
        finally:
            for writer in writers:
                writer.close()
            done.set()
            worker.join()
        if failed.is_set():
            raise BridgeError("cli_error")
        if any(len(buf) > limit for buf, limit in zip(buffers, limits)):
            raise BridgeError("cli_output_too_large")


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


def check_diagnostics(stderr):
    # Only standalone diagnostics count. Normal warnings, banners, and text
    # echoed inside a Codex transcript must not become model errors.
    text = ANSI.sub("", stderr).strip()
    if text.startswith("{"):
        try:
            event = json.loads(text)
        except (ValueError, RecursionError):
            pass
        else:
            if isinstance(event, dict) and event.get("error"):
                _, code = _classify_cli_error("", 0, text, "")
                raise BridgeError(code, 502)
    for line in text.split("\n"):
        line = line.strip()
        if line in ("user", "assistant", "codex"):
            break
        if not line or line.lower().startswith("warning:"):
            continue
        _, code = _classify_cli_error("", 0, line, "")
        if code != "cli_error" or re.match(r"^(?:error|fatal):", line, re.I):
            raise BridgeError(code, 502)
        if line.startswith("{"):
            try:
                obj = json.loads(line)
            except (ValueError, RecursionError):
                continue
            if isinstance(obj, dict) and (obj.get("error") or obj.get("is_error") or
                                          obj.get("event") == "error" or obj.get("status") == "FAILED"):
                raise BridgeError(diagnostic_code(obj.get("code")), 502)


def _tool_event(obj):
    if isinstance(obj, list):
        return any(_tool_event(x) for x in obj)
    if not isinstance(obj, dict):
        return False
    for key, value in obj.items():
        field = re.sub("[_-]", "", key.lower())
        if value not in (None, False, [], "") and (
                field.startswith(("tool", "mcp", "browser", "terminal", "command", "shell", "file", "execute"))
                or re.search(r"toolcall|tooluse|toolrequest|functioncall|mcp|runcommand|readfile|writefile", field)):
            return True
        if field in ("type", "event", "kind", "steptype") and isinstance(value, str):
            if re.search("tool|command|file|mcp|search|browser|terminal|shell|function", value, re.I):
                return True
        if _tool_event(value):
            return True
    return False


def parse_agy_stream(stdout):
    result = conversation = None
    try:
        for line in stdout.split("\n"):
            if not line.strip():
                continue
            item = json.loads(line)
            if not isinstance(item, dict) or result is not None:
                raise BridgeError("cli_error")
            event = item.get("event")
            if event not in ("init", "step_update", "result", "error"):
                raise BridgeError("unsafe_cli_capability" if _tool_event(item) else "cli_error")
            payload = item.get(event)
            if event == "error" or item.get("error") or item.get("is_error"):
                info = item.get("error")
                raise BridgeError(diagnostic_code((info if isinstance(info, dict) else item).get("code")), 502)
            if not isinstance(payload, dict):
                raise BridgeError("cli_error")
            if payload.get("error") or payload.get("is_error"):
                info = payload.get("error")
                raise BridgeError(diagnostic_code((info if isinstance(info, dict) else payload).get("code")), 502)
            if event == "init":
                cid = item.get("conversation_id")
                tools = payload.get("tools", [])
                if (conversation is not None or not isinstance(cid, str) or not cid.strip() or len(cid) > 128
                        or payload.get("conversation_id", cid) != cid or not isinstance(tools, list)
                        or not all(isinstance(name, str) for name in tools)):
                    raise BridgeError("cli_error")
                conversation = cid
                # Only this one field declares capabilities rather than actions.
                payload.pop("tools", None)
            if _tool_event(item):
                raise BridgeError("unsafe_cli_capability")
            if (not conversation or item.get("conversation_id", conversation) != conversation
                    or event != "init" and payload.get("conversation_id") != conversation):
                raise BridgeError("cli_error")
            if event == "step_update":
                if payload.get("step_type") not in ("user_input", "system_message", "agent_response"):
                    raise BridgeError("unsafe_cli_capability")
                if payload.get("state") not in ("ACTIVE", "DONE"):
                    raise BridgeError("cli_error")
            if event == "result":
                if payload.get("status") != "SUCCESS" or payload.get("num_turns", 1) != 1:
                    raise BridgeError(diagnostic_code(payload.get("code")), 502)
                result = payload.get("response")
                if not isinstance(result, str) or not result.strip():
                    raise BridgeError("empty_output")
                result.encode("utf-8")
    except BridgeError:
        raise
    except (ValueError, RecursionError):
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

    def _run(self, cmd, path, deadline, data=None, start=lambda: None, engine=None):
        options = {"stdin": subprocess.DEVNULL} if data is None else {"input": data}
        env = cli_environment(engine)
        limit = MAX_STDOUT if data is not None else MAX_CATALOG
        start()
        try:
            with bounded_output(limit) as (pipes, buffers):
                proc = subprocess.run(cmd, shell=False, cwd=str(path), env=env, encoding="utf-8",
                                      stdout=pipes[0], stderr=pipes[1], timeout=remaining(deadline), **options)
            for field, buf, cap in zip(("stdout", "stderr"), buffers, (limit, MAX_STDERR)):
                data = getattr(proc, field)
                if data is None:
                    setattr(proc, field, buf.decode("utf-8"))
                elif len(data.encode("utf-8")) > cap:
                    raise BridgeError("cli_output_too_large")
        except UnicodeError:
            raise BridgeError("cli_error") from None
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
                check_diagnostics(proc.stderr if arg != "--help" else "")
                return proc.stdout + ("\n" + proc.stderr if arg == "--help" else "")

    def _transport(self, engine, binary, deadline, check):
        if engine != "agy":
            return "stdin"
        key = fingerprint(binary)
        with self._probe_lock:
            cached = self._agy_help
        if cached is None or cached[0] != key:
            help_text = ANSI.sub("", self.probe(binary, "--help", deadline, check))
            # Descriptions can wrap. Never borrow stream support from the next flag.
            options = re.split(r"(?<!\S)(?=--[a-z])", help_text)
            supported = all(any(re.match(flag + r"(?![\w-])", option) and
                                re.search(r"\bstream-json\b", option) for option in options)
                            for flag in ("--input-format", "--output-format"))
            timeout_flag = any(re.match(r"--print-timeout(?![\w-])", option) for option in options)
            cached = (key, supported and timeout_flag)
            with self._probe_lock:
                self._agy_help = cached
        if not cached[1]:
            raise BridgeError("agy_stream_unsupported")
        return "stdin-stream-json"

    def capabilities(self, engine, binary, *, probe=True):
        reason = None
        notes = ["no_tools_unverified"]
        transport = "stdin" if engine != "agy" else "unknown"
        if not binary:
            reason = "cli_not_found"
        elif self.config.require_verified_no_tools:
            reason = "unsafe_cli_capability"
            notes.append("verification_required")
        else:
            try:
                with cli_workspace(self.config.sandbox_dir):
                    if engine == "grok":
                        notes.append("trust_empty_workspace_only")
                try:
                    if probe:
                        transport = self._transport(engine, binary, time.monotonic() + 2, lambda: None)
                except BridgeError as exc:
                    reason = exc.code
                    notes.append("transport_probe_failed")
            except (OSError, ValueError, RuntimeError):
                reason = "unsafe_cli_capability"
                notes.append("workspace_unavailable")
        if engine == "agy" and self._tool_alert == fingerprint(binary):
            notes.append("tool_event_rejected")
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
                           "-C", str(cwd), "-m", model, "-c", f'service_tier="{tier}"',
                           "-c", 'web_search="disabled"', "-c", "mcp_servers={}",
                           "-c", 'approval_policy="never"']
                    if effort:
                        cmd.extend(["-c", f'model_reasoning_effort="{effort}"'])
                    cmd.extend(["-o", str(output), "-"])
                elif engine == "agy":
                    base = model.removesuffix("-" + effort) if effort else model
                    cmd = [binary, "--disable-slash-commands", "--sandbox", "--model", base,
                           "--print-timeout", f"{max(1, int(remaining(deadline)))}s",
                           "--input-format", "stream-json", "--output-format", "stream-json"]
                    if effort:
                        cmd.extend(["--effort", effort])
                    data = json.dumps({"event": "user", "message": {"content": prompt}},
                                      ensure_ascii=False) + "\n"
                elif engine == "grok":
                    cmd = [binary, "-p", "--mode", "ask", "--sandbox", "enabled", "--model",
                           model, "--output-format", "text", "--trust", "--workspace", str(cwd)]
                else:
                    raise BridgeError("invalid_model")
                proc = self._run(cmd, cwd, deadline, data, start, engine)
                if timings is not None:
                    timings["cli"] = (time.monotonic() - now) * 1000
                check_diagnostics(proc.stderr)
                if proc.returncode:
                    if transport == "stdin-stream-json" and proc.stdout:
                        self._parse_stream(binary, proc.stdout)
                    _, code = _classify_cli_error(engine, proc.returncode, proc.stderr, proc.stdout)
                    raise BridgeError(code, 502)
                if transport == "stdin-stream-json":
                    return self._parse_stream(binary, proc.stdout)
                text = proc.stdout
                if engine == "gpt":
                    try:
                        raw, _ = read_private_file(output, max_bytes=MAX_STDOUT)
                        text = raw.decode("utf-8")
                    except (OSError, ValueError):
                        raise BridgeError("cli_error") from None
                text = ANSI.sub("", text).strip()
                if not text:
                    raise BridgeError("empty_output")
                if text.startswith("{"):
                    check_diagnostics(text)
                elif re.match(r"^(?:error|fatal):", text, re.I):
                    _, code = _classify_cli_error(engine, 0, text, "")
                    if code != "cli_error":
                        raise BridgeError(code, 502)
                return text

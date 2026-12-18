"""macOS user LaunchAgent control. All decisions precede launchctl mutations."""
from contextlib import contextmanager
from dataclasses import dataclass
import fcntl
import ipaddress
import os
from pathlib import Path
import plistlib
import re
import stat
import subprocess
import sys
import tempfile
from time import monotonic as now, sleep

if __package__:
    from .runtime_config import (LABEL, SETTINGS, load_config, read_private_file, validate_health_payload,
                                 validate_label, check_private_directory)
    from .management_health import fetch_bridge_health
    from .safe_log import log_dir
else:
    from runtime_config import (LABEL, SETTINGS, load_config, read_private_file, validate_health_payload,
                                validate_label, check_private_directory)
    from management_health import fetch_bridge_health
    from safe_log import log_dir

SERVER = Path(__file__).resolve().with_name("server.py")
LAUNCHCTL = "/bin/launchctl"
# A scheduled spawn can advance to spawning or xpcproxy between two reads.
STARTING_STATES = {"spawn scheduled", "spawning", "xpcproxy"}
TRANSIENT_STATES = STARTING_STATES | {"removing"}
SERVICE_STATES = TRANSIENT_STATES | {"running", "not running", "waiting", "exited"}
SETTINGS_KEYS = {"BRIDGE_" + key.upper() for key in SETTINGS} | {
    "BRIDGE_HOST", "BRIDGE_PORT", "BRIDGE_ALLOWED_ORIGINS", "BRIDGE_DEFAULT_ENGINE",
    "BRIDGE_SANDBOX_DIR", "BRIDGE_GPT_DEFAULT_MODEL", "BRIDGE_AGY_DEFAULT_MODEL",
    "BRIDGE_GROK_DEFAULT_MODEL", "BRIDGE_EXTENSION_IDS", "BRIDGE_AUTH_MODE",
    "BRIDGE_ALLOW_NO_ORIGIN", "BRIDGE_TOKEN_FILE", "BRIDGE_REQUIRE_VERIFIED_NO_TOOLS",
    "BRIDGE_AGY_INPUT_MODE", "CODEX_BIN", "AGY_BIN", "CURSOR_AGENT_BIN", "CODEX_HOME"}
BASE_KEYS = {"HOME", "PATH", "LANG", "PYTHONUNBUFFERED"}
VERSION_KEYS = {"AI_TRANSLATOR_MANAGED", "AI_TRANSLATOR_PLIST_VERSION", "AI_TRANSLATOR_LABEL"}
OCCUPIED = "監聽埠已被佔用，請先確認服務來源或更改 BRIDGE_PORT。"


class ManagementError(RuntimeError):
    def __init__(self, message="無法驗證服務或設定檔，已停止操作。", exit_code=1):
        super().__init__(message)
        self.exit_code = exit_code


def require(condition):
    if not condition:
        raise ManagementError()


def command(*args, deadline=None):
    budget = 5 if deadline is None else deadline - now()
    if budget <= 0:
        raise TimeoutError
    try:
        return subprocess.run(args, shell=False, timeout=budget, capture_output=True,
                              stdin=subprocess.DEVNULL, encoding="utf-8", errors="replace")
    except subprocess.TimeoutExpired:
        raise TimeoutError from None


def successful(*args, deadline=None):
    proc = command(*args, deadline=deadline)
    require(proc.returncode == 0)
    return proc.stdout


def verify_python(path, allow_missing=False):
    # A plist alone cannot authorize executing an arbitrary file.
    candidate = Path(path)
    require(candidate.is_absolute() and ".." not in candidate.parts)
    if not candidate.exists():
        require(allow_missing and re.fullmatch(r"python(?:3(?:\.[0-9]+)?)?", candidate.name))
        return
    require(candidate.is_file() and os.access(candidate, os.X_OK))
    if candidate.samefile(sys.executable):
        return
    real = candidate.resolve()
    require(real.stat().st_uid == 0 and not real.stat().st_mode & 0o022)
    require(re.fullmatch(r"/(?:usr/bin/python3|Library/Frameworks/Python\.framework/Versions/"
                         r"3\.[0-9]+/bin/python3(?:\.[0-9]+)?)", str(real)))
    successful(str(real), "-I", "-S", "-c", "import sys;sys.exit(sys.version_info<(3,10))")


def _lsof_number(field, tag):
    require(field.startswith(tag) and re.fullmatch(r"0|[1-9][0-9]{0,9}", field[1:]))
    value = int(field[1:])
    require(value <= 0x7fffffff)  # macOS PIDs and file descriptors are signed 32-bit integers.
    return value


def _listener_host(field, port):
    host, _, number = field[1:].rpartition(":")
    require(field.startswith("n") and number == str(port))
    if host == "*":
        return host
    try:
        if host.startswith("[") and host.endswith("]"):
            return str(ipaddress.IPv6Address(host[1:-1]))
        return str(ipaddress.IPv4Address(host))
    except ValueError:
        raise ManagementError() from None


def listeners(config, deadline=None):
    # Request f explicitly even on lsof versions that include it by default.
    proc = command("/usr/sbin/lsof", "-nP", "-a", f"-iTCP:{config.port}", "-sTCP:LISTEN",
                   "-Fpfn", deadline=deadline)
    if proc.returncode == 1 and not proc.stdout and not proc.stderr:
        return set()
    require(proc.returncode == 0 and not proc.stderr and proc.stdout.endswith("\n"))
    # Each process has one or more complete (descriptor, name) pairs.
    fields = iter(proc.stdout[:-1].split("\n"))
    pid = None
    seen = set()
    found = set()
    for field in fields:
        if field.startswith("p"):
            pid = _lsof_number(field, "p")
            field = next(fields, "")
        require(pid is not None and pid > 0)
        fd = _lsof_number(field, "f")
        require((pid, fd) not in seen)
        seen.add((pid, fd))
        host = _listener_host(next(fields, ""), config.port)
        if host in (config.host, "*", "0.0.0.0", "::"):
            found.add(pid)
    return found


@dataclass(frozen=True)
class Installed:
    raw: bytes
    identity: tuple
    plist: dict
    config: object


@dataclass(frozen=True)
class Service:
    state: str
    pid: int | None


def write_temp(folder, name, data):
    with tempfile.NamedTemporaryFile(dir=folder, prefix=name, delete=False) as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())
        return Path(handle.name)


class Manager:
    def __init__(self, home, label, env):
        self.home = Path(home).resolve()
        self.label = validate_label(label)
        self.env = env
        self.folder = self.home / "Library" / "LaunchAgents"
        self.path = self.folder / (label + ".plist")
        self.domain = f"gui/{os.getuid()}"
        self.target = f"{self.domain}/{label}"

    @contextmanager
    def lock(self):
        try:
            for folder in (self.home / "Library", self.folder):
                folder.mkdir(mode=0o700, exist_ok=True)
                info = folder.lstat()
                require(stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid() and not info.st_mode & 0o022)
            lockfile = self.folder / ("." + self.label + ".lock")
            fd = os.open(lockfile, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
            with os.fdopen(fd, "rb+") as handle:
                st = os.fstat(handle.fileno())
                require(stat.S_ISREG(st.st_mode) and st.st_uid == os.getuid() and st.st_nlink == 1
                        and stat.S_IMODE(st.st_mode) == 0o600)
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                successful(LAUNCHCTL, "print", self.domain)
                yield
        except (OSError, ValueError, TypeError, plistlib.InvalidFileException):
            raise ManagementError() from None

    def candidate(self):
        require(SERVER.is_file() and not SERVER.is_symlink())
        cfg = load_config(self.env)
        py = sys.executable
        verify_python(py)
        paths = [str(Path(py).parent), str(self.home / ".local/bin"),
                 str(self.home / "Library/Application Support/Antigravity/bin"),
                 "/opt/homebrew/bin", "/opt/homebrew/sbin", "/usr/local/bin",
                 "/usr/bin", "/bin", "/usr/sbin", "/sbin"]
        env = {key: self.env[key] for key in SETTINGS_KEYS if key in self.env}
        env.update(HOME=str(self.home), LANG=self.env.get("LANG") or "en_US.UTF-8",
                   PYTHONUNBUFFERED="1", PATH=":".join(dict.fromkeys(x for x in paths if x.startswith("/"))),
                   BRIDGE_HOST=cfg.host, BRIDGE_PORT=str(cfg.port), AI_TRANSLATOR_MANAGED="1",
                   AI_TRANSLATOR_PLIST_VERSION="3", AI_TRANSLATOR_LABEL=self.label)
        return plistlib.dumps(dict(Label=self.label, ProgramArguments=[py, "-E", "-s", str(SERVER)],
                                   EnvironmentVariables=env, WorkingDirectory=tempfile.gettempdir(),
                                   RunAtLoad=True, KeepAlive=True, ThrottleInterval=5,
                                   StandardOutPath="/dev/null", StandardErrorPath="/dev/null"))

    def inspect(self, path=None, allow_missing=False):
        path = path or self.path
        if not os.path.lexists(path):
            return None
        try:
            require(path.parent == self.folder and path.parent.resolve() == self.folder)
            raw, st = read_private_file(path, max_bytes=262144, mode=None)
            data = plistlib.loads(raw)
            require(isinstance(data, dict) and set(data) == {
                "Label", "ProgramArguments", "EnvironmentVariables", "WorkingDirectory",
                "RunAtLoad", "KeepAlive", "ThrottleInterval", "StandardOutPath", "StandardErrorPath"})
            require(data["Label"] == self.label and data["RunAtLoad"] is True
                    and data["KeepAlive"] is True and data["ThrottleInterval"] == 5)
            require(Path(data["WorkingDirectory"]).resolve(strict=True) == Path(tempfile.gettempdir()).resolve())
            args = data["ProgramArguments"]
            require(isinstance(args, list) and len(args) >= 2 and all(isinstance(v, str) for v in args))
            require(args[-1] == str(SERVER))
            env = data["EnvironmentVariables"]
            require(isinstance(env, dict) and all(isinstance(v, str) for v in env.values()))
            require(BASE_KEYS <= env.keys() and env["HOME"] == str(self.home) and
                    env["PYTHONUNBUFFERED"] == "1" and all(p.startswith("/") for p in env["PATH"].split(":")))
            if env.keys() & VERSION_KEYS:
                require(env.keys() <= BASE_KEYS | SETTINGS_KEYS | VERSION_KEYS)
                version = env.get("AI_TRANSLATOR_PLIST_VERSION")
                require(stat.S_IMODE(st.st_mode) == 0o600 and version in ("2", "3"))
                require(args[1:-1] == (["-E", "-s"] if version == "3" else []))
                require(env.get("AI_TRANSLATOR_MANAGED") == "1"
                        and env.get("AI_TRANSLATOR_LABEL") == self.label and "BRIDGE_HOST" in env
                        and "BRIDGE_PORT" in env and data["StandardOutPath"] == data["StandardErrorPath"] == "/dev/null")
            else:
                require(len(args) == 2 and env.keys() <= BASE_KEYS | SETTINGS_KEYS)
                logs = self.home / "Library/Logs"
                require(data["StandardOutPath"] == str(logs / "ai-translator-bridge.log")
                        and data["StandardErrorPath"] == str(logs / "ai-translator-bridge.err.log"))
            config = load_config(env)
            verify_python(args[0], allow_missing)
            return Installed(raw, (st.st_dev, st.st_ino, st.st_ctime_ns), data, config)
        except (OSError, ValueError, TypeError, plistlib.InvalidFileException):
            raise ManagementError() from None

    def unchanged(self, expected, allow_missing=False):
        current = self.inspect(allow_missing=allow_missing)
        require(current == expected)

    def service(self, installed, deadline=None):
        proc = command(LAUNCHCTL, "print", self.target, deadline=deadline)
        if proc.returncode == 113 and f'Could not find service "{self.label}"' in proc.stderr:
            return None
        require(proc.returncode == 0 and installed is not None)
        raw = proc.stdout
        require(raw.startswith(self.target + " = {"))
        data = installed.plist

        # launchctl also prints nested coalitions with their own state fields.
        indent = re.search(r"(?m)^([ \t]+)path = ", raw)
        require(indent)

        def field(name, *, optional=False):
            matches = re.findall(r"(?m)^" + re.escape(indent[1] + name) + r" =(.*)$", raw)
            if optional and not matches:
                return None
            require(len(matches) == 1 and matches[0].startswith(" "))
            return matches[0].strip()

        require(field("path") == str(self.path) and field("program") == data["ProgramArguments"][0])
        args = re.search(r"(?m)^[ \t]+arguments = \{\n([^{}]+)^[ \t]+\}", raw)
        require(args and [line.strip() for line in args[1].splitlines() if line.strip()] == data["ProgramArguments"])
        require(field("working directory") == data["WorkingDirectory"])
        env = data["EnvironmentVariables"]
        for key in (SETTINGS_KEYS | VERSION_KEYS):
            matches = re.findall(r"(?m)^[ \t]+" + key + r" => (.*)$", raw)
            require(matches == ([env[key]] if key in env else []))
        state = field("state")
        require(state in SERVICE_STATES)
        pid = field("pid", optional=state != "running")
        if pid is not None:
            require(re.fullmatch(r"[1-9][0-9]{0,9}", pid))
            pid = int(pid)
            require(pid <= 0x7fffffff)
        return Service(state, pid)

    def _settled_service(self, installed):
        # A PID may still appear or disappear before we can decide who owns the port.
        deadline = now() + 5
        while now() < deadline:
            live = self.service(installed, deadline)
            if not live or live.state not in TRANSIENT_STATES:
                return live
            sleep(max(0, min(.1, deadline - now())))
        raise ManagementError("等候 5 秒後仍未能確認服務狀態。")

    def disabled(self):
        raw = successful(LAUNCHCTL, "print-disabled", self.domain)
        require("disabled services = {" in raw)
        for line in raw.splitlines():
            if f'"{self.label}"' in line:
                match = re.fullmatch(r'\s*"' + re.escape(self.label) + r'"\s*=>\s*(enabled|disabled|true|false)\s*', line)
                require(match)
                return match[1] in ("disabled", "true")
        return False

    def ready(self, installed, previous_pid=None):
        start = now()
        deadline = start + 5
        while now() < deadline:
            try:
                current = self.service(installed, deadline)
                if (current and current.state == "running" and current.pid and current.pid != previous_pid
                        and listeners(installed.config, deadline) == {current.pid}):
                    info = fetch_bridge_health(installed.config, min(deadline, now() + .75),
                                               label=self.label, pid=current.pid)
                    validate_health_payload(info, installed.config)
                    if now() < deadline and self.service(installed, deadline) == current and now() < deadline:
                        return info
            except (OSError, ValueError):
                pass
            sleep(max(0, min(.2, deadline - now())))
        raise ManagementError(f"等候 {now()-start:.1f} 秒後仍未能確認 Bridge 就緒。")

    def stop(self, old, service, allow_missing=False):
        self.unchanged(old, allow_missing)
        require(service is not None)
        live = self.service(old)
        failed = False
        if live and live.state != "removing":
            # Startup may advance between reads, including while rolling back a failed launch.
            if live != service:
                require(service.state in STARTING_STATES and
                        (live.state in STARTING_STATES or live.state == "running"))
                require(service.pid is None or live.pid is None or service.pid == live.pid)
            failed = command(LAUNCHCTL, "bootout", self.target).returncode != 0
        deadline = now() + 5
        while now() < deadline:
            live = self.service(old, deadline)
            if not live and not listeners(old.config, deadline):
                return
            if failed and live and live.state not in TRANSIENT_STATES:
                raise ManagementError("未能卸載服務，已保留設定檔。")
            sleep(max(0, min(.1, deadline - now())))
        raise ManagementError("未能確認服務已停止，已保留設定檔。")

    def bootstrap(self, candidate):
        self.unchanged(candidate)
        require(self.service(candidate) is None)
        successful(LAUNCHCTL, "bootstrap", self.domain, str(self.path))

    def status(self):
        with self.lock():
            old = self.inspect(allow_missing=True)
            require(old and self.service(old))
            return self.ready(old)

    def restart(self):
        with self.lock():
            old = self.inspect()
            require(old)
            live = self._settled_service(old)
            self.unchanged(old)
            if live:
                successful(LAUNCHCTL, "kickstart", "-k", self.target)
            else:
                require(not listeners(old.config))
                self.bootstrap(old)
            return self.ready(old, live.pid if live else None)

    def uninstall(self):
        with self.lock():
            old = self.inspect(allow_missing=True)
            live = self.service(old)
            if not old:
                return
            if live:
                self.stop(old, live, allow_missing=True)
            require(self.service(old) is None and not listeners(old.config))
            self.unchanged(old, allow_missing=True)
            self.path.unlink()

    def install(self):
        with self.lock():
            old = self.inspect()
            service = self._settled_service(old)
            disabled = self.disabled()
            candidate = write_temp(self.folder, "." + self.label + ".candidate-", self.candidate())
            try:
                successful("/usr/bin/plutil", "-lint", str(candidate))
                new = self.inspect(candidate)
                require(new)
                occupied = listeners(new.config)
                if occupied and not (service and service.state == "running" and occupied == {service.pid}
                                     and old.config.host == new.config.host and old.config.port == new.config.port):
                    raise ManagementError(OCCUPIED)
                self.unchanged(old)
                backup = write_temp(self.folder, "." + self.label + ".backup-", old.raw) if old else None
                try:
                    result = self._switch(old, service, disabled, new, candidate)
                except ManagementError as exc:
                    if backup and exc.exit_code != 2:
                        backup.unlink()
                    raise
                if backup:
                    backup.unlink()
                return result
            finally:
                candidate.unlink(missing_ok=True)

    def _switch(self, old, service, disabled, new, candidate):
        replaced = enabled = False
        try:
            if service:
                self.stop(old, service)
            self.unchanged(old)
            require(self.service(old) is None and not listeners(new.config))
            require(self.inspect(candidate) == new)
            os.replace(candidate, self.path)
            replaced = True
            current = self.inspect()
            require(current and current.raw == new.raw)
            if disabled:
                successful(LAUNCHCTL, "enable", self.target)
                enabled = True
            self.bootstrap(current)
            return self.ready(current)
        except Exception as cause:
            try:
                if replaced:
                    current = self.inspect()
                    require(current and current.raw == new.raw)
                    live = self.service(current)
                    if live:
                        self.stop(current, live)
                    self.unchanged(current)
                    if old:
                        restore = write_temp(self.folder, "." + self.label + ".restore-", old.raw)
                        os.replace(restore, self.path)
                    else:
                        self.path.unlink()
                restored = self.inspect()
                require((old is None and restored is None) or old and restored and restored.raw == old.raw)
                live = self._settled_service(restored)
                if service and not live:
                    self.bootstrap(restored)
                if service and service.state == "running":
                    self.ready(restored)
                elif service:
                    require(self._settled_service(restored) == service)
                else:
                    require(live is None)
                recovered = True
            except Exception:
                recovered = False
            try:
                if enabled:
                    # Do not change a replacement service whose identity is unknown.
                    restored = self.inspect()
                    require((old is None and restored is None) or old and restored and restored.raw == old.raw)
                    self.service(restored)
                    successful(LAUNCHCTL, "disable", self.target)
                require(self.disabled() == disabled)
            except Exception:
                recovered = False
            if not recovered:
                raise ManagementError("安裝及回復均失敗，請檢查受保護嘅備份及服務狀態。", 2) from None
            message = str(cause) if isinstance(cause, ManagementError) else "安裝失敗。"
            raise ManagementError(message + " 已回復原有設定。") from None


def occupied_hint(config):
    try:
        if sys.platform == "darwin":
            agent = Manager(Path.home(), os.environ.get("BRIDGE_LAUNCHAGENT_LABEL", LABEL), {})
            installed = agent.inspect(allow_missing=True)
            if installed and (installed.config.host, installed.config.port) == (config.host, config.port):
                live = agent.service(installed)
                if live and live.state == "running" and listeners(config) == {live.pid}:
                    return "已有受管理 Bridge，請用 bridge/launchagent.sh status 或 restart。"
        fetch_bridge_health(config, now() + .75)
        return "已有本機 Bridge 正在運行，請檢查啟動方式。"
    except Exception:
        return OCCUPIED


def show_logs(label, follow):
    folder = log_dir(label)
    check_private_directory(folder)
    path = folder / "bridge.log"
    offset = None
    while True:
        data, st = read_private_file(path, max_bytes=2 * 1024 * 1024)
        if offset is None:
            print("\n".join(data.decode().splitlines()[-50:]), flush=True)
        else:
            inode, start = offset
            if st.st_ino != inode or start > len(data):
                start = 0
            print(data[start:].decode(), end="", flush=True)
        if not follow:
            return
        offset = st.st_ino, len(data)
        sleep(.5)


def main(argv):
    usage = "用法：bridge/launchagent.sh install | uninstall | restart | status | logs [-f]"
    if argv in (["help"], ["-h"], ["--help"]):
        print(usage)
        return 0
    if sys.platform != "darwin":
        raise ManagementError("只支援 macOS。")
    label = validate_label(os.environ.get("BRIDGE_LAUNCHAGENT_LABEL", LABEL))
    if argv in (["logs"], ["logs", "-f"], ["logs", "--follow"]):
        show_logs(label, len(argv) == 2)
        return 0
    if len(argv) != 1 or argv[0] not in ("install", "uninstall", "restart", "status"):
        raise ManagementError(usage)
    agent = Manager(Path.home(), label, os.environ)
    health = getattr(agent, argv[0])()
    if health:
        statuses = " / ".join(k.upper() + ("=OK" if health["clis"][k]["available"] else "=Unavailable")
                              for k in ("gpt", "agy", "grok"))
        print(f"Bridge 已就緒，監聽埠 {health['port']}，{statuses}")
    else:
        print("已確認卸載。")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except ManagementError as exc:
        print(str(exc), file=sys.stderr)
        sys.exit(exc.exit_code)
    except KeyboardInterrupt:
        sys.exit(130)
    except Exception:
        sys.exit("管理操作失敗，請檢查服務身份、權限及設定。")

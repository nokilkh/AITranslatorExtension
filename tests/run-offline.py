"""Isolated Python and Node regressions, plus offline source/asset checks."""
import ast
import json
import re
import shutil
import subprocess
import time
import tempfile
from unittest.mock import patch
import os
from pathlib import Path
import signal
import stat
import sys
import unittest

root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root))

GROUPS = {"H": 6, "M": 29, "L": 15}
REQUIRED = {f"{level}{i:02}" for level, size in GROUPS.items() for i in range(1, size + 1)}
# Preserve coverage on both sides of the HTTP boundary. An extension test
# cannot replace a missing server regression for an ID shared by both suites.
BRIDGE_IDS = set("""
    H03 H04 H06 M01 M03 M05 M11 M12 M13 M14 M15 M16 M17 M18 M19 M21
    M24 M25 M26 M27 M28 M29 L01 L02
""".split())
SHARED_IDS = set("M01 M03 M05 M11 M12 M14 M15 M21 M24 M29".split())
EXTENSION_IDS = (REQUIRED - BRIDGE_IDS) | SHARED_IDS


def finding_ids(name):
    return set(re.findall(r"\b[HML]\d{2}\b", name.replace("_", " ")))


def offline_only(event, args):
    if event == "subprocess.Popen":
        executable, argv, _, env = args
        if not (executable == "/bin/bash" and argv[-1] == str(root / "bridge/python.sh")
                and env and env.get("PATH") == ""):
            raise AssertionError("External command forbidden")
    if event in ("socket.connect", "socket.bind", "socket.getaddrinfo"):
        address = args[0] if event == "socket.getaddrinfo" else args[1]
        host = address[0] if isinstance(address, tuple) else address
        if host not in ("127.0.0.1", "::1"):
            raise AssertionError("External network forbidden")


class OfflineResult(unittest.TextTestResult):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.passed_ids = set()
        self.passed = 0
        self.http_transports = set()

    def addSuccess(self, test):
        super().addSuccess(test)
        self.passed += 1
        self.passed_ids.update(finding_ids(test._testMethodName))
        if hasattr(test, "http"):
            self.http_transports.add("socketpair" if test.http is None else "loopback TCP")

    def _exc_info_to_string(self, err, test):
        # Exception values and tracebacks may contain env, prompts or absolute paths.
        return err[0].__name__ + " in " + test.id() + "\n"


def timed_out(*_):
    os.write(2, b"Offline suite timed out.\n")
    os._exit(124)


def run_checked(args):
    # Do not inherit shell preload hooks, CLI settings, credentials or logging.
    # Keep TAP diagnostics private, including assertion payloads and local paths.
    return subprocess.run(args, cwd=root, shell=False, env={}, stdin=subprocess.DEVNULL,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30)


# Scan bytes so a binary prefix or a non-UTF-8 character cannot hide a match.
# Report only rule names and counts. Even a filename can contain a credential.
PRIVACY = {
    "home-path": rb"(?i)(?:/(?:Users|home)/|[a-z]:[\\/]+Users[\\/]+)[\w.\x80-\xff-]+",
    "private-key": rb"-----BEGIN (?:[A-Z0-9 ]+ )?PRIVATE KEY-----",
    "provider-key": (rb"\b(?:sk-[\w-]{16,}|gh[pousr]_[\w]{20,}|github_pat_[\w]{20,}|"
                     rb"AIza[\w-]{30,}|(?:AKIA|ASIA)[A-Z0-9]{16}|xox[baprs]-[\w-]{16,})"),
    "jwt": rb"\beyJ[\w-]{6,}\.eyJ[\w-]{6,}\.[\w-]{8,}",
    "authorization": rb"(?i)\b(?:Bearer|Basic)[ \t]+[a-z0-9._~+/=-]{12,}",
    "credential-url": rb"(?i)\b[a-z][a-z0-9+.-]*://[^/\s:@]+:[^/\s@]+@",
    "secret-literal": (rb"""(?i)\b(?!invalid_api_key["']\s*:\s*["']auth_error["'])"""
                       rb"(?:[\w-]{0,64}?(?:api[_-]?key|token|password|secret|access[_-]?key|"
                       rb"job[_-]?key)|cookie|authorization)[\"']?\s*[:=]\s*[\"'`]"
                       rb"[a-z0-9._~+/=:-]{8,}[\"'`]"),
    "secret-setting": (rb"(?im)^[ \t]*(?:export[ \t]+)?[\w-]*(?:api[_-]?key|token|secret|password)"
                       rb"[ \t]*[:=][ \t]*[a-z0-9._~+/-]{8,}={0,2}[ \t]*(?:$|#)"),
    "cookie": rb"(?i)\b(?:set-cookie|cookie)[\"']?\s*:\s*[\"']?[\w.-]+=[^;\s\"']{6,}",
}


def privacy_check():
    rules = {name: re.compile(pattern) for name, pattern in PRIVACY.items()}
    # Synthetic probes are assembled in memory only.
    sample = b"x" * 36
    probes = [b"/" + b"Users/" + sample, b"-----BEGIN " + b"PRIVATE KEY-----", b"sk-" + sample,
              b"eyJ" + sample + b".eyJ" + sample + b"." + sample, b"Bearer " + sample,
              b"https://" + sample + b":" + sample + b"@", b'{"api_key":"' + sample + b'"}',
              b"ACCESS_TOKEN=" + sample, b"Cookie: sid=" + sample]
    for rule, probe in zip(rules.values(), probes, strict=True):
        if not rule.search(probe):
            raise ValueError("Invalid privacy check")
    hits = {}
    scanned = 0
    bytecode = 0
    embedded_paths = 0

    def scan(data, *, ignored_bytecode=False):
        nonlocal scanned, bytecode, embedded_paths
        scanned += 1
        bytecode += int(ignored_bytecode)
        for name, rule in rules.items():
            matches = sum(1 for _ in rule.finditer(data))
            # CPython records the compiler's source path. Report this separately
            # only for untracked, Git-ignored bytecode. Never exempt credentials.
            if ignored_bytecode and name == "home-path":
                embedded_paths += int(matches > 0)
                continue
            if matches:
                hits[name] = hits.get(name, 0) + matches

    def unreadable(error):
        raise error

    # Include hidden and ignored handoff files and new, untracked sources.
    ignored = run_checked(["git", "ls-files", "--others", "--ignored", "--exclude-standard", "-z"])
    ignored.check_returncode()
    ignored_files = set(ignored.stdout.split(b"\0"))
    for folder, dirs, files in os.walk(root, onerror=unreadable):
        dirs[:] = [name for name in dirs if name != ".git"]
        for name in files + [d for d in dirs if Path(folder, d).is_symlink()]:
            path = Path(folder, name)
            if name == ".git":
                continue
            mode = path.lstat().st_mode
            if stat.S_ISREG(mode):
                cache = (path.parent.name == "__pycache__" and path.suffix == ".pyc"
                         and os.fsencode(path.relative_to(root)) in ignored_files)
                scan(path.read_bytes(), ignored_bytecode=cache)
            elif stat.S_ISLNK(mode):
                scan(os.fsencode(os.readlink(path)))
    # Also check staged blobs when a subsequent edit has hidden their contents.
    staged = run_checked(["git", "diff", "--cached", "--name-only", "--diff-filter=ACMRT", "-z"])
    staged.check_returncode()
    for name in filter(None, staged.stdout.split(b"\0")):
        blob = run_checked(["git", "cat-file", "blob", ":" + os.fsdecode(name)])
        blob.check_returncode()
        scan(blob.stdout)
    print(f"Privacy: {scanned} files/blobs, {len(rules)} rules, {sum(hits.values())} violations", flush=True)
    print(f"Ignored bytecode: {bytecode} files, {embedded_paths} with local paths", flush=True)
    for rule, count in hits.items():
        print("Privacy violation:", rule, count, flush=True)
    return not hits and scanned > 0


def frontend(passed_ids):
    node = shutil.which("node")
    if not node:
        print("Node is required.", flush=True)
        return False
    scripts = sorted(root.glob("*.js")) + sorted((root / "tests/node").glob("*.mjs"))
    python = sorted((root / "bridge").glob("*.py")) + sorted((root / "tests").rglob("*.py"))
    shell = sorted((root / "bridge").glob("*.sh"))
    for path in python:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for expr in ast.walk(tree):
            if isinstance(expr, ast.keyword) and expr.arg == "shell" and not (
                    isinstance(expr.value, ast.Constant) and expr.value.value is False):
                print("Unsafe subprocess option", path.name)
                return False
    for path in (root / "manifest.json", root / "_locales/en/messages.json"):
        json.loads(path.read_text(encoding="utf-8"))
    for path in scripts + shell:
        args = [node, "--check"] if path.suffix != ".sh" else ["/bin/bash", "-n"]
        if run_checked([*args, str(path)]).returncode:
            print("Syntax check failed", path.name)
            return False
    print(f"Static PASS: JS {len(scripts)}, Python AST {len(python)}, Bash {len(shell)}, JSON 2", flush=True)
    files = sorted((root / "tests/node").glob("*.test.mjs"))
    if not files:
        return False
    proc = run_checked([node, "--test", "--test-reporter=tap", *map(str, files)])
    output = proc.stdout.decode("utf-8", "replace")
    counts = {k: int(v) for k, v in re.findall(r"^# (tests|pass|fail|cancelled|skipped|todo) (\d+)$", output, re.M)}
    failures = re.findall(r"^not ok (\d+)", output, re.M)
    if failures:
        print("Failed Node test numbers:", ", ".join(failures))
    for title in re.findall(r"^ok \d+ - (.+)$", output, re.M):
        if not re.search(r"# (?:SKIP|TODO)\b", title, re.I):
            passed_ids.update(finding_ids(title))
    print("Node (including DOM/CSS/manifest):", counts, flush=True)
    return (proc.returncode == 0 and counts.get("tests", 0) > 0
            and counts.get("pass") == counts["tests"]
            and all(counts.get(k) == 0 for k in ("fail", "cancelled", "skipped", "todo")))


def main():
    started = time.monotonic()
    node_ids = set()
    privacy_ok = False
    try:
        privacy_ok = privacy_check()
        frontend_ok = frontend(node_ids)
    except Exception as exc:
        print("Offline preflight failed:", type(exc).__name__, flush=True)
        frontend_ok = False
    # Keep the original process/network guard in force throughout Python tests.
    sys.addaudithook(offline_only)
    signal.signal(signal.SIGALRM, timed_out)
    signal.alarm(60)
    # Only synthetic CLI/account paths exist in the test filesystem. Keep all
    # fixtures inside the checkout, with distinct temp, project and home roots.
    from bridge import cli_runtime, runtime_config
    with tempfile.TemporaryDirectory(dir=root, prefix=".offline-") as folder:
        tree = Path(folder)
        (tree / "tmp").mkdir(mode=0o700)
        with patch.object(tempfile, "tempdir", str(tree / "tmp")), \
             patch.object(Path, "home", return_value=tree / "home"), \
             patch.object(runtime_config, "PROJECT", tree / "project"), \
             patch.object(cli_runtime, "PROJECT", tree / "project"):
            suite = unittest.defaultTestLoader.discover(str(root / "tests/python"))
            result = unittest.TextTestRunner(verbosity=1, resultclass=OfflineResult).run(suite)
    signal.alarm(0)
    print(f"Python: {result.passed}/{result.testsRun} passed, {len(result.skipped)} skipped")
    print("Offline HTTP transports:", ", ".join(sorted(result.http_transports)))
    covered = result.passed_ids | node_ids
    totals = [f"{level} {sum(i.startswith(level) for i in covered & REQUIRED)}/{size}"
              for level, size in GROUPS.items()]
    print(f"Passing IDs: {len(covered & REQUIRED)}/{len(REQUIRED)} ({', '.join(totals)})")
    for label, expected, passed in (("Python", BRIDGE_IDS, result.passed_ids),
                                    ("Node", EXTENSION_IDS, node_ids)):
        print(f"{label} mapped IDs: {len(expected & passed)}/{len(expected)}")
        if expected - passed:
            print(label, "missing IDs:", " ".join(sorted(expected - passed)))
    if REQUIRED - covered:
        print("Missing passing tests:", " ".join(sorted(REQUIRED - covered)))
    if covered - REQUIRED:
        print("Unexpected IDs:", " ".join(sorted(covered - REQUIRED)))
    print(f"Offline elapsed: {time.monotonic()-started:.2f}s")
    raise SystemExit(not (privacy_ok and frontend_ok and covered == REQUIRED and result.testsRun
                          and BRIDGE_IDS <= result.passed_ids and EXTENSION_IDS <= node_ids
                          and result.wasSuccessful() and result.passed == result.testsRun))


if __name__ == "__main__":
    main()

"""Fixed events only. The managed service never persists raw stdout or stderr."""
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import stat
import time

if __package__:
    from .runtime_config import check_private_directory, validate_label
else:
    from runtime_config import check_private_directory, validate_label

MARKER = b"AI Translator Bridge v2 "
RETENTION = 7 * 86400
LOGGER = logging.getLogger("translator.audit")
LOGGER.propagate = False
LOGGER.setLevel(logging.INFO)
EVENTS = {"request", "request_error", "client_disconnected", "internal_error", "ready", "stopping"}
ROUTES = {"health", "models", "chat", "jobs", "job_status", "job_cancel", "unknown"}


def safe_log(event, *, route=None, status=None, elapsed_ms=None):
    if event not in EVENTS:
        return
    fields = ["event=" + event]
    if route in ROUTES:
        fields.append("route=" + route)
    if type(status) is int and 100 <= status <= 599:
        fields.append("status=" + str(status))
    if type(elapsed_ms) is int and elapsed_ms >= 0:
        fields.append("elapsed_ms=" + str(elapsed_ms))
    LOGGER.info(" ".join(fields))


def log_dir(label):
    return Path.home() / "Library" / "Logs" / (validate_label(label) + ".v2")


def _validate(path):
    st = path.lstat()
    if (not stat.S_ISREG(st.st_mode) or st.st_nlink != 1 or st.st_uid != os.getuid()
            or stat.S_IMODE(st.st_mode) != 0o600):
        raise ValueError("Unsafe log")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as handle:
        header = handle.readline(80).rstrip(b"\n")
    if not header.startswith(MARKER) or not header[len(MARKER):].isdigit():
        raise ValueError("Unrecognized log")
    return min(st.st_mtime, int(header[len(MARKER):]))


class PrivateLog(RotatingFileHandler):
    def _open(self):
        fd = os.open(self.baseFilename, os.O_CREAT | os.O_APPEND | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
        if not os.fstat(fd).st_size:
            os.write(fd, MARKER + str(int(time.time())).encode() + b"\n")
        return os.fdopen(fd, "a", encoding="utf-8")

    def handleError(self, record):
        # Never let logging print the active exception or a traceback.
        pass

    def _check(self):
        path = Path(self.baseFilename)
        check_private_directory(path.parent)
        for i in range(self.backupCount + 1):
            item = path if not i else Path(f"{path}.{i}")
            if os.path.lexists(item):
                created = _validate(item)
                if time.time() - created >= RETENTION:
                    if not i and self.stream:
                        self.stream.close()
                        self.stream = None
                    item.unlink()

    def maintain(self):
        if time.monotonic() < self.next_check:
            return
        self.acquire()
        try:
            self._check()
            self.next_check = time.monotonic() + 60
        finally:
            self.release()

    def shouldRollover(self, record):
        return (time.time() - self.opened >= RETENTION or super().shouldRollover(record))

    def doRollover(self):
        self._check()
        super().doRollover()
        self.opened = time.time()
        self._check()


def make_handler(folder):
    if folder.resolve() != folder:
        raise ValueError("Unsafe log directory")
    folder.mkdir(mode=0o700, exist_ok=True)
    check_private_directory(folder)
    log = folder / "bridge.log"
    handler = PrivateLog(log, maxBytes=1024*1024, backupCount=3, delay=True)
    handler._check()
    handler.next_check = time.monotonic() + 60
    handler.opened = _validate(log) if log.exists() else time.time()
    handler.setFormatter(logging.Formatter("%(asctime)s %(message)s"))
    return handler

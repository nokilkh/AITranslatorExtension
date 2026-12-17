"""Deadline-bounded local readiness probes. No redirects, proxies or credentials."""
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import socket
import socketserver
import stat
import threading
import time
import uuid

if __package__:
    from .runtime_config import check_private_directory, validate_health_payload, validate_label
else:
    from runtime_config import check_private_directory, validate_health_payload, validate_label


def socket_path(label):
    name = hashlib.sha256(validate_label(label).encode()).hexdigest()[:24]
    return Path("/tmp").resolve() / f"translator-{os.getuid()}" / (name + ".sock")


def checked_socket(label):
    path = socket_path(label)
    check_private_directory(path.parent)
    st = path.lstat()
    if (not stat.S_ISSOCK(st.st_mode) or st.st_uid != os.getuid()
            or stat.S_IMODE(st.st_mode) != 0o600):
        raise ValueError("Invalid management socket")
    return str(path)


def private_check(config):
    return config.auth.digest is not None or not config.auth.allow_no_origin


@contextmanager
def management_socket(config, label, snapshot):
    if not label or not private_check(config):
        yield
        return

    class ReadOnly(socketserver.BaseRequestHandler):
        def handle(self):
            self.request.settimeout(.2)
            self.request.sendall(json.dumps(dict(snapshot(), pid=os.getpid())).encode())

    class Local(socketserver.UnixStreamServer):
        def handle_error(self, request, client_address):
            pass

    path = socket_path(label)
    path.parent.mkdir(mode=0o700, exist_ok=True)
    check_private_directory(path.parent)
    if os.path.lexists(path):
        checked_socket(label)
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as previous:
            previous.settimeout(.2)
            try:
                previous.connect(str(path))
            except ConnectionRefusedError:
                path.unlink()
            else:
                raise ValueError("Management endpoint busy")
    with Local(str(path), ReadOnly) as server:
        path.chmod(0o600)
        inode = path.lstat().st_ino
        thread = threading.Thread(target=server.serve_forever, args=(.1,), daemon=True)
        thread.start()
        try:
            yield
        finally:
            server.shutdown()
            if path.lstat().st_ino == inode:
                path.unlink()


def _budget(deadline):
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError
    return min(.75, remaining)


def _http(config, deadline):
    family = socket.AF_INET6 if config.host == "::1" else socket.AF_INET
    host = "[::1]" if family == socket.AF_INET6 else config.host
    with socket.socket(family, socket.SOCK_STREAM) as client:
        client.settimeout(_budget(deadline))
        client.connect((config.host, config.port))
        client.settimeout(_budget(deadline))
        client.sendall((f"GET /health?ready=1 HTTP/1.1\r\nHost: {host}:{config.port}\r\n"
                        "Connection: close\r\n\r\n").encode())
        raw = bytearray()
        while b"\r\n\r\n" not in raw:
            client.settimeout(_budget(deadline))
            chunk = client.recv(8192)
            if not chunk or len(raw) > 16384:
                raise ValueError("Invalid health response")
            raw.extend(chunk)
        head, _, body = bytes(raw).partition(b"\r\n\r\n")
        match = re.match(rb"HTTP/1\.[01] ([0-9]{3}) ", head)
        sizes = re.findall(rb"(?im)^content-length:\s*([0-9]{1,8})\r?$", head)
        if not match or len(sizes) != 1 or b"transfer-encoding:" in head.lower():
            raise ValueError("Invalid health headers")
        size = int(sizes[0])
        if size > 1048576:
            raise ValueError("Oversized response")
        while len(body) < size:
            client.settimeout(_budget(deadline))
            chunk = client.recv(min(65536, size - len(body)))
            if not chunk:
                raise ValueError("Truncated response")
            body += chunk
        if len(body) != size:
            raise ValueError("Invalid response length")
        _budget(deadline)
        return int(match[1]), body


def fetch_bridge_health(config, deadline, *, label=None, pid=None):
    status, body = _http(config, deadline)
    if private_check(config):
        if not label or not pid or status != (401 if config.auth.allow_no_origin else 403):
            raise ValueError("Unexpected authorization policy")
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            client.settimeout(_budget(deadline))
            client.connect(checked_socket(label))
            body = bytearray()
            while len(body) <= 16384:
                client.settimeout(_budget(deadline))
                data = client.recv(4096)
                if not data:
                    break
                body.extend(data)
        info = json.loads(body)
        if (not isinstance(info, dict) or info.get("pid") != pid
                or uuid.UUID(info.get("instance_id") or "").version != 4):
            raise ValueError("Mismatched service instance")
    else:
        if status != 200:
            raise ValueError("Bridge unavailable")
        info = json.loads(body)
    _budget(deadline)
    return validate_health_payload(info, config)

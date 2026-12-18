"""Shared validated settings and local identity. No startup I/O at import."""
from dataclasses import dataclass, field
import hashlib
import hmac
import os
from pathlib import Path
import re
import stat
from urllib.parse import urlsplit

PROJECT = Path(__file__).resolve().parent.parent
SERVICE = "ai-translator-cli-bridge"
LABEL = "com.ai-translator.bridge"
EXTENSION = re.compile(r"chrome-extension://([a-p]{32})")
SECRET = re.compile(rb"[A-Za-z0-9._~-]{32,256}")
SETTINGS = {
    "max_concurrency": (6, 1, 32), "timeout_sec": (120, 15, 600),
    "queue_wait_sec": (15, 1, 120), "socket_timeout_sec": (15, 5, 120),
    "max_http_inflight": (24, 1, 256), "cache_size": (500, 0, 10000),
    "model_cache_ttl_sec": (300, 0, 86400), "discovery_timeout_sec": (10, 1, 60),
    "max_body_bytes": (2097152, 1024, 8388608), "max_jobs": (64, 1, 256),
    "job_result_ttl_sec": (60, 15, 300), "agy_max_prompt_bytes": (131072, 4096, 1048576),
}


def normalize_host(raw):
    if raw == "localhost":
        return "127.0.0.1"
    if raw not in ("127.0.0.1", "::1"):
        raise ValueError("BRIDGE_HOST")
    return raw


def parse_integer_setting(name, raw, default, minimum, maximum):
    if raw is None:
        return default
    if not re.fullmatch(r"[0-9]{1,12}", raw) or not minimum <= int(raw) <= maximum:
        raise ValueError(name)
    return int(raw)


def parse_port(raw):
    return parse_integer_setting("BRIDGE_PORT", raw, 8787, 1, 65535)


def build_health_url(host, port):
    host = normalize_host(host)
    return f"http://{'[::1]' if host == '::1' else host}:{parse_port(str(port))}/health"


def validate_label(label):
    if not re.fullmatch(r"com\.ai-translator\.bridge(?:\.[a-z0-9][a-z0-9-]{0,31})?", label):
        raise ValueError("Invalid service label")
    return label


def check_private_directory(path):
    info = path.lstat()
    if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid()
            or stat.S_IMODE(info.st_mode) != 0o700):
        raise ValueError("Unsafe directory")


def read_private_file(path, *, max_bytes, mode=0o600):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as handle:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or info.st_nlink != 1 or info.st_mode & 0o022
                or (mode is not None and stat.S_IMODE(info.st_mode) != mode)):
            raise ValueError("Unsafe file")
        data = handle.read(max_bytes + 1)
        if len(data) > max_bytes:
            raise ValueError("Oversized file")
        return data, info


def _secret_digest(raw):
    try:
        path = Path(raw)
        if not path.is_absolute() or path.resolve().is_relative_to(PROJECT):
            raise ValueError
        data, _ = read_private_file(path, max_bytes=258)
        secret = data.removesuffix(b"\n").removesuffix(b"\r")
        if SECRET.fullmatch(secret):
            return hashlib.sha256(secret).digest()
    except (OSError, ValueError, RuntimeError):
        pass
    raise ValueError("BRIDGE_TOKEN_FILE")


@dataclass(frozen=True)
class AuthConfig:
    mode: str
    extension_ids: frozenset
    origins: frozenset
    allow_no_origin: bool
    digest: bytes | None = field(repr=False)

    def accepts(self, header):
        if self.digest is None:
            return True
        if not header or not header.startswith("Bearer ") or not header.isascii():
            return False
        return hmac.compare_digest(self.digest, hashlib.sha256(header[7:].encode()).digest())

    def permits(self, origin):
        if origin is None:
            return self.allow_no_origin
        match = EXTENSION.fullmatch(origin)
        if match:
            return not self.extension_ids or match[1] in self.extension_ids
        return origin in self.origins


@dataclass(frozen=True)
class BridgeConfig:
    host: str
    port: int
    max_concurrency: int
    timeout_sec: int
    queue_wait_sec: int
    socket_timeout_sec: int
    max_http_inflight: int
    cache_size: int
    model_cache_ttl_sec: int
    discovery_timeout_sec: int
    max_body_bytes: int
    max_jobs: int
    job_result_ttl_sec: int
    agy_max_prompt_bytes: int
    agy_input_mode: str
    require_verified_no_tools: bool
    sandbox_dir: str | None
    auth: AuthConfig


def load_config(environ):
    def option(name, allowed):
        value = environ.get("BRIDGE_" + name, allowed[0])
        if value not in allowed:
            raise ValueError(name)
        return value

    def boolean(name, default):
        value = environ.get("BRIDGE_" + name, str(default)).lower()
        if value not in ("true", "false", "1", "0"):
            raise ValueError(name)
        return value in ("true", "1")

    def entries(name):
        raw = environ.get("BRIDGE_" + name, "")
        return frozenset(x.strip() for x in raw.split(",")) if raw else frozenset()

    values = {}
    for field_name, bounds in SETTINGS.items():
        name = "BRIDGE_" + field_name.upper()
        values[field_name] = parse_integer_setting(name, environ.get(name), *bounds)
    if "BRIDGE_MAX_HTTP_INFLIGHT" not in environ:
        values["max_http_inflight"] = max(values["max_http_inflight"], values["max_concurrency"])
    if values["max_http_inflight"] < values["max_concurrency"]:
        raise ValueError("BRIDGE_MAX_HTTP_INFLIGHT")
    values["agy_max_prompt_bytes"] = min(values["agy_max_prompt_bytes"], values["max_body_bytes"])
    mode = option("AUTH_MODE", ("compatible", "strict"))
    ids = entries("EXTENSION_IDS")
    origins = entries("ALLOWED_ORIGINS")
    if any(not re.fullmatch("[a-p]{32}", x) for x in ids):
        raise ValueError("BRIDGE_EXTENSION_IDS")
    if mode == "strict" and (not ids or origins):
        raise ValueError("BRIDGE_AUTH_MODE")
    for origin in origins:
        url = urlsplit(origin)
        if (not re.fullmatch(r"https?://(?:[A-Za-z0-9.-]+|\[[A-Fa-f0-9:]+\])(?::[0-9]+)?", origin)
                or not url.hostname or url.port == 0):
            raise ValueError("BRIDGE_ALLOWED_ORIGINS")
    digest = _secret_digest(environ["BRIDGE_TOKEN_FILE"]) if "BRIDGE_TOKEN_FILE" in environ else None
    auth = AuthConfig(mode, ids, origins, boolean("ALLOW_NO_ORIGIN", mode == "compatible"), digest)
    return BridgeConfig(normalize_host(environ.get("BRIDGE_HOST", "127.0.0.1")),
                        parse_port(environ.get("BRIDGE_PORT")), **values,
                        agy_input_mode=option("AGY_INPUT_MODE", ("auto", "stream-json")),
                        require_verified_no_tools=boolean("REQUIRE_VERIFIED_NO_TOOLS", False),
                        sandbox_dir=environ.get("BRIDGE_SANDBOX_DIR"), auth=auth)


def validate_health_payload(payload, expected):
    if (not isinstance(payload, dict) or payload.get("status") != "ok"
            or payload.get("service") != SERVICE or payload.get("host") != expected.host
            or type(payload.get("port")) is not int or payload["port"] != expected.port
            or not isinstance(payload.get("clis"), dict)):
        raise ValueError("Invalid health response")
    for key in ("gpt", "agy", "grok"):
        info = payload["clis"].get(key)
        if not isinstance(info, dict) or type(info.get("available")) is not bool:
            raise ValueError("Invalid engine status")
    return payload

# Only these literal values may cross the HTTP or logging boundary.
ERRORS = {
    "invalid_request": (400, "Invalid request."),
    "invalid_model": (400, "Selected model is unavailable."),
    "invalid_effort": (400, "Unsupported reasoning effort."),
    "invalid_fast": (400, "Unsupported Fast setting."),
    "authentication_required": (401, "Pairing required."),
    "origin_denied": (403, "Origin denied."),
    "origin_required": (403, "Origin required."),
    "not_found": (404, "Resource not found."),
    "job_not_found": (404, "Job not found."),
    "request_timeout": (408, "Request timed out."),
    "request_id_conflict": (409, "Request ID already used."),
    "job_expired": (410, "Job expired."),
    "body_too_large": (413, "Request body too large."),
    "prompt_too_large": (413, "Prompt too large."),
    "unsupported_media_type": (415, "Expected application/json."),
    "auth_rate_limited": (429, "Too many authentication failures. Retry later."),
    "sensitive_content": (400, "Sensitive text excluded."),
    "cli_output_too_large": (502, "CLI output too large."),
    "agy_stream_unsupported": (503, "AGY requires stream-json input, output and print timeout."),
    "invalid_catalog": (503, "No usable models available."),
    "auth_error": (502, "CLI authentication required."),
    "rate_limit": (502, "CLI rate limit reached."),
    "network_error": (502, "CLI connection failed."),
    "empty_output": (502, "CLI returned no text."),
    "cli_error": (502, "CLI failed."),
    "internal_error": (502, "Internal bridge error."),
    "cli_not_found": (503, "CLI unavailable."),
    "unsafe_cli_capability": (503, "CLI isolation unavailable."),
    "overloaded": (503, "Bridge busy."),
    "timeout": (504, "Translation deadline exceeded."),
}


class BridgeError(ValueError):
    def __init__(self, code="invalid_request", status=None):
        self.code = code if code in ERRORS else "internal_error"
        default, message = ERRORS[self.code]
        self.status = status or default
        super().__init__(message)

    def public(self):
        return {"code": self.code, "message": ERRORS[self.code][1],
                "type": "invalid_request_error" if self.status < 500 else "server_error",
                "retryable": self.code in {"request_timeout", "network_error", "empty_output",
                                           "cli_error", "overloaded", "timeout"}}


def normalize_error(exc):
    if isinstance(exc, BridgeError):
        return exc
    if isinstance(exc, TimeoutError):
        return BridgeError("timeout")
    return BridgeError("internal_error")

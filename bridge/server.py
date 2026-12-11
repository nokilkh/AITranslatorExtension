#!/usr/bin/env python3
"""
Unified Local OpenAI-compatible HTTP Bridge for three local CLI agents:
  1. GPT CLI  (Codex CLI: ~/.local/bin/codex)
     - Supports base model + reasoning_effort (low/medium/high) + fast (service_tier="fast"|"default")
  2. AGY CLI  (Antigravity CLI: ~/.local/bin/agy)
     - Supports base model + reasoning_effort (low/medium/high)
  3. Grok CLI (Cursor CLI: ~/.local/bin/cursor-agent, xAI Grok models only)
     - Supports base model + reasoning_effort (low/medium/high) + fast (-fast suffix)

Zero third-party dependencies (Python 3 standard library only).
Binds strictly to loopback (default 127.0.0.1:8787) for local security.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from collections import OrderedDict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

ALLOWED_LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}
RAW_HOST = os.environ.get("BRIDGE_HOST", "127.0.0.1").strip()
HOST = RAW_HOST if RAW_HOST in ALLOWED_LOOPBACK_HOSTS else "127.0.0.1"
PORT = int(os.environ.get("BRIDGE_PORT", "8787"))
MAX_CONCURRENCY = max(1, int(os.environ.get("BRIDGE_MAX_CONCURRENCY", "6")))
CLI_TIMEOUT_SEC = max(15, int(os.environ.get("BRIDGE_TIMEOUT_SEC", "120")))
CACHE_SIZE = max(0, int(os.environ.get("BRIDGE_CACHE_SIZE", "500")))

DEFAULT_ENGINE = os.environ.get("BRIDGE_DEFAULT_ENGINE", "grok").strip().lower()
if DEFAULT_ENGINE not in ("gpt", "agy", "grok"):
    DEFAULT_ENGINE = "grok"

# Strictly place the read-only empty sandbox OUTSIDE the project tree and user home
# so local CLIs cannot walk upwards and ingest project AGENTS.md / CLAUDE.md (~27KB).
_DEFAULT_SANDBOX = Path(tempfile.gettempdir()) / "ai-translator-cli-sandbox"
SANDBOX_DIR = Path(os.environ.get("BRIDGE_SANDBOX_DIR", str(_DEFAULT_SANDBOX))).resolve()
SANDBOX_DIR.mkdir(parents=True, exist_ok=True)

ALLOWED_EFFORTS = ("low", "medium", "high")
MODEL_ID_PATTERN = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._:-]{0,127}$")
# Strictly allow only xAI Grok models on Cursor CLI (e.g. grok-4.7-*, cursor-grok-4.6-*, cursor-grok-4.5-*)
GROK_MODEL_PATTERN = re.compile(r"^(?:cursor-)?grok-[a-zA-Z0-9._-]+$")
ANSI_ESCAPE_RE = re.compile(r"\x1B(?:[@-Z\\-_]|\[[0-?]*[ -/]*[@-~])")


class ModelRoutingError(ValueError):
    """Raised when a requested model/engine/effort pair violates routing rules."""


ENGINE_SPECS: dict[str, dict[str, Any]] = {
    "gpt": {
        "id": "gpt",
        "label": "GPT CLI",
        "subtitle": "Codex CLI",
        "owned_by": "codex-cli",
        "supports_fast": True,
        "efforts": list(ALLOWED_EFFORTS),
        "default_config": {
            "model": os.environ.get("BRIDGE_GPT_DEFAULT_MODEL", "gpt-6.2-astra"),
            "effort": "low",
            "fast": False,
        },
        "env_bin": "CODEX_BIN",
        "bin_candidates": [
            str(Path.home() / ".local/bin/codex"),
            "codex",
        ],
        "base_models": [
            {"id": "gpt-6.2-astra", "label": "gpt-6.2-astra"},
            {"id": "gpt-6.2-sol", "label": "gpt-6.2-sol"},
            {"id": "gpt-6.1-terra", "label": "gpt-6.1-terra"},
            {"id": "gpt-6.1-sol", "label": "gpt-6.1-sol"},
            {"id": "gpt-6-astra", "label": "gpt-6-astra"},
            {"id": "gpt-6-sol", "label": "gpt-6-sol"},
            {"id": "gpt-6-luna", "label": "gpt-6-luna"},
            {"id": "gpt-5.6-luna", "label": "gpt-5.6-luna"},
        ],
    },
    "agy": {
        "id": "agy",
        "label": "AGY CLI",
        "subtitle": "Antigravity CLI",
        "owned_by": "agy-cli",
        "supports_fast": False,
        "efforts": list(ALLOWED_EFFORTS),
        "default_config": {
            "model": os.environ.get("BRIDGE_AGY_DEFAULT_MODEL", "gemini-4-neon"),
            "effort": "low",
            "fast": False,
        },
        "env_bin": "AGY_BIN",
        "bin_candidates": [
            str(Path.home() / ".local/bin/agy"),
            "agy",
        ],
        "base_models": [
            {"id": "gemini-4-neon", "label": "gemini-4-neon"},
            {"id": "gemini-4-carbon", "label": "gemini-4-carbon"},
            {"id": "gemini-4-hydrogen", "label": "gemini-4-hydrogen"},
            {"id": "claude-sonnet-5-5", "label": "claude-sonnet-5-5"},
            {"id": "claude-opus-5-5", "label": "claude-opus-5-5"},
        ],
    },
    "grok": {
        "id": "grok",
        "label": "Grok CLI",
        "subtitle": "Cursor CLI",
        "owned_by": "cursor-grok-cli",
        "supports_fast": True,
        "efforts": list(ALLOWED_EFFORTS),
        "default_config": {
            "model": os.environ.get("BRIDGE_GROK_DEFAULT_MODEL", "grok-4.7"),
            "effort": "low",
            "fast": True,
        },
        "env_bin": "CURSOR_AGENT_BIN",
        "bin_candidates": [
            str(Path.home() / ".local/bin/cursor-agent"),
            "cursor-agent",
        ],
        "base_models": [
            {"id": "grok-4.7", "label": "grok-4.7"},
            {"id": "cursor-grok-4.6", "label": "grok-4.6"},
            {"id": "cursor-grok-4.5", "label": "grok-4.5"},
        ],
    },
}

ENGINE_ALIASES: dict[str, str] = {
    "gpt": "gpt",
    "codex": "gpt",
    "openai": "gpt",
    "agy": "agy",
    "antigravity": "agy",
    "grok": "grok",
    "cursor": "grok",
    "xai": "grok",
}

GROK_BASE_ALIASES: dict[str, str] = {
    "grok-4.6": "cursor-grok-4.6",
    "grok-4.5": "cursor-grok-4.5",
}

SEMAPHORE = threading.Semaphore(MAX_CONCURRENCY)
CACHE_LOCK = threading.Lock()
RESPONSE_CACHE: OrderedDict[str, str] = OrderedDict()


def find_cli_binary(engine_id: str) -> str | None:
    spec = ENGINE_SPECS[engine_id]
    env_bin = os.environ.get(spec["env_bin"], "").strip()
    if env_bin and Path(env_bin).is_file() and os.access(env_bin, os.X_OK):
        return env_bin

    for candidate in spec["bin_candidates"]:
        if os.path.sep in candidate:
            if Path(candidate).is_file() and os.access(candidate, os.X_OK):
                return candidate
        else:
            found = shutil.which(candidate)
            if found and Path(found).is_file() and os.access(found, os.X_OK):
                return found
    return None


def compose_effective_model(engine_id: str, base_model: str, effort: str, fast: bool) -> str:
    if engine_id == "gpt":
        return base_model
    if engine_id == "agy":
        return f"{base_model}-{effort}"
    if engine_id == "grok":
        return f"{base_model}-{effort}{'-fast' if fast else ''}"
    return base_model


def list_expanded_models(engine_id: str) -> list[dict[str, Any]]:
    spec = ENGINE_SPECS[engine_id]
    items: list[dict[str, Any]] = []
    if engine_id == "gpt":
        for bm in spec["base_models"]:
            items.append({"id": bm["id"], "base_model": bm["id"], "label": bm["label"]})
    elif engine_id == "agy":
        for bm in spec["base_models"]:
            for eff in ALLOWED_EFFORTS:
                full = f"{bm['id']}-{eff}"
                items.append({"id": full, "base_model": bm["id"], "effort": eff, "label": full})
    elif engine_id == "grok":
        for bm in spec["base_models"]:
            for eff in ALLOWED_EFFORTS:
                for is_fast in (True, False):
                    full = compose_effective_model("grok", bm["id"], eff, is_fast)
                    items.append(
                        {
                            "id": full,
                            "base_model": bm["id"],
                            "effort": eff,
                            "fast": is_fast,
                            "label": full,
                        }
                    )
    return items


def discover_clis() -> dict[str, dict[str, Any]]:
    result: dict[str, dict[str, Any]] = {}
    for engine_id in ("gpt", "agy", "grok"):
        spec = ENGINE_SPECS[engine_id]
        cli_bin = find_cli_binary(engine_id)
        dc = spec["default_config"]
        default_full = compose_effective_model(engine_id, dc["model"], dc["effort"], dc["fast"])
        result[engine_id] = {
            "id": engine_id,
            "label": spec["label"],
            "subtitle": spec["subtitle"],
            "available": cli_bin is not None,
            "bin": cli_bin,
            "supports_fast": spec["supports_fast"],
            "efforts": list(spec["efforts"]),
            "default_config": dict(dc),
            "default_model": default_full,
            "base_models": list(spec["base_models"]),
            "models": list_expanded_models(engine_id),
        }
    return result


def normalize_effort(value: Any, fallback: str = "low") -> str:
    if value is None or str(value).strip() == "":
        return fallback
    v = str(value).strip().lower()
    if v in ALLOWED_EFFORTS:
        return v
    raise ModelRoutingError(f"Unsupported reasoning_effort: {value!r} (expected low/medium/high)")


def parse_bool_optional(value: Any) -> bool | None:
    if value is None:
        return None
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        low = value.strip().lower()
        if low in ("true", "1", "yes", "fast", "on"):
            return True
        if low in ("false", "0", "no", "default", "standard", "off"):
            return False
    return bool(value)


def split_suffix_effort_fast(raw: str) -> tuple[str, str | None, bool | None]:
    """Parse optional -low/-medium/-high and -fast suffixes from a full model ID."""
    text = raw.strip()
    inferred_fast: bool | None = None
    inferred_effort: str | None = None

    if text.endswith("-fast"):
        inferred_fast = True
        text = text[: -len("-fast")]

    for eff in ("xhigh", "medium", "high", "low"):
        if text.endswith(f"-{eff}"):
            if eff in ALLOWED_EFFORTS:
                inferred_effort = eff
            text = text[: -(len(eff) + 1)]
            break

    return text, inferred_effort, inferred_fast


def resolve_route(
    requested_model: str | None,
    explicit_engine: str | None = None,
    explicit_effort: Any = None,
    explicit_fast: Any = None,
) -> tuple[str, str, str, bool]:
    """
    Resolve and validate (engine_id, cli_model_id, effort, fast).
    Enforces strict xAI Grok-only constraint for Grok CLI.
    """
    engine: str | None = None
    if explicit_engine and str(explicit_engine).strip():
        normalized_eng = str(explicit_engine).strip().lower()
        engine = ENGINE_ALIASES.get(normalized_eng)
        if engine is None:
            raise ModelRoutingError(f"Unknown CLI engine: {explicit_engine!r}")

    raw = (requested_model or "").strip()
    if "/" in raw:
        prefix, rest = raw.split("/", 1)
        prefix_engine = ENGINE_ALIASES.get(prefix.strip().lower())
        if prefix_engine is None:
            raise ModelRoutingError(f"Unsupported model prefix: {prefix!r}")
        if engine is not None and engine != prefix_engine:
            raise ModelRoutingError(
                f"Engine mismatch: engine={engine!r} conflicts with model prefix {prefix!r}"
            )
        engine = prefix_engine
        raw = rest.strip()

    if not raw or raw.lower() in ("local-model", "default", "auto"):
        target_engine = engine or DEFAULT_ENGINE
        dc = ENGINE_SPECS[target_engine]["default_config"]
        effort = normalize_effort(explicit_effort, dc["effort"])
        fast_opt = parse_bool_optional(explicit_fast)
        fast = dc["fast"] if fast_opt is None else fast_opt
        if target_engine == "agy":
            fast = False
        cli_model = compose_effective_model(target_engine, dc["model"], effort, fast)
        return target_engine, cli_model, effort, fast

    if not MODEL_ID_PATTERN.match(raw):
        raise ModelRoutingError(f"Invalid model identifier: {raw!r}")

    # Infer engine if not explicitly specified
    if engine is None:
        lower = raw.lower()
        if lower.startswith(("grok-", "cursor-grok-")):
            engine = "grok"
        elif lower.startswith(("gemini-", "claude-")):
            engine = "agy"
        elif lower.startswith(("gpt-", "o3", "o4", "codex")):
            engine = "gpt"
        else:
            raise ModelRoutingError(f"Cannot route model {raw!r} to any local CLI (gpt/agy/grok).")

    fast_opt = parse_bool_optional(explicit_fast)
    explicit_eff_val = normalize_effort(explicit_effort) if explicit_effort is not None and str(explicit_effort).strip() != "" else None

    if engine == "gpt":
        if not raw.lower().startswith(("gpt-", "o3", "o4", "codex")):
            raise ModelRoutingError(f"Model {raw!r} is not supported on GPT CLI (Codex CLI).")
        base, parsed_eff, parsed_fast = split_suffix_effort_fast(raw)
        effort = explicit_eff_val or parsed_eff or ENGINE_SPECS["gpt"]["default_config"]["effort"]
        fast = fast_opt if fast_opt is not None else (parsed_fast if parsed_fast is not None else False)
        return "gpt", base, effort, fast

    if engine == "agy":
        if not raw.lower().startswith(("gemini-", "claude-")):
            raise ModelRoutingError(f"Model {raw!r} is not supported on AGY CLI (Antigravity CLI).")
        base, parsed_eff, _ = split_suffix_effort_fast(raw)
        effort = explicit_eff_val or parsed_eff or ENGINE_SPECS["agy"]["default_config"]["effort"]
        cli_model = compose_effective_model("agy", base, effort, False)
        return "agy", cli_model, effort, False

    if engine == "grok":
        if not GROK_MODEL_PATTERN.match(raw):
            raise ModelRoutingError(
                f"Grok CLI strictly allows xAI Grok models only; rejected model {raw!r}."
            )
        base, parsed_eff, parsed_fast = split_suffix_effort_fast(raw)
        base = GROK_BASE_ALIASES.get(base, base)
        if not GROK_MODEL_PATTERN.match(base):
            raise ModelRoutingError(
                f"Grok CLI strictly allows xAI Grok models only; rejected model {raw!r}."
            )
        effort = explicit_eff_val or parsed_eff or ENGINE_SPECS["grok"]["default_config"]["effort"]
        if fast_opt is not None:
            fast = fast_opt
        elif parsed_fast is not None:
            fast = parsed_fast
        elif parsed_eff is not None:
            # Explicit non-fast full model ID like "grok-4.7-low"
            fast = False
        else:
            fast = ENGINE_SPECS["grok"]["default_config"]["fast"]
        cli_model = compose_effective_model("grok", base, effort, fast)
        return "grok", cli_model, effort, fast

    raise ModelRoutingError(f"Unsupported engine: {engine!r}")


def extract_text_content(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict) and item.get("type") == "text":
                parts.append(str(item.get("text", "")))
        return "\n".join(parts)
    return str(content or "")


def build_prompt(messages: list[dict[str, Any]]) -> str:
    system_parts: list[str] = []
    dialogue_parts: list[str] = []

    for msg in messages:
        role = str(msg.get("role", "user")).lower()
        text = extract_text_content(msg.get("content", "")).strip()
        if not text:
            continue
        if role in ("system", "developer"):
            system_parts.append(text)
        elif role == "assistant":
            dialogue_parts.append(f"[Assistant]\n{text}")
        else:
            dialogue_parts.append(text if len(messages) <= 2 else f"[User]\n{text}")

    guardrail = (
        "Pure text API mode: no tools, no workspace/file access, no greetings or addressing the user (e.g. 'Boss'), "
        "no markdown fences or commentary. Preserve all <<<id>>>...<<</id>>> segment tags exactly."
    )

    sections = [guardrail]
    if system_parts:
        sections.append("System Instructions:\n" + "\n\n".join(system_parts))
    if dialogue_parts:
        sections.append("Input:\n" + "\n\n".join(dialogue_parts))

    return "\n\n---\n\n".join(sections) + "\n"


def clean_cli_output(text: str) -> str:
    cleaned = ANSI_ESCAPE_RE.sub("", text or "")
    return cleaned.strip()


def cache_get(key: str) -> str | None:
    if CACHE_SIZE <= 0:
        return None
    with CACHE_LOCK:
        val = RESPONSE_CACHE.get(key)
        if val is not None:
            RESPONSE_CACHE.move_to_end(key)
        return val


def cache_set(key: str, value: str) -> None:
    if CACHE_SIZE <= 0:
        return
    with CACHE_LOCK:
        RESPONSE_CACHE[key] = value
        RESPONSE_CACHE.move_to_end(key)
        while len(RESPONSE_CACHE) > CACHE_SIZE:
            RESPONSE_CACHE.popitem(last=False)


def run_gpt_cli(cli_bin: str, model: str, effort: str, fast: bool, prompt: str) -> str:
    tmp_path: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            prefix="codex-bridge-", suffix=".txt", delete=False
        ) as tf:
            tmp_path = tf.name

        service_tier = "fast" if fast else "default"
        cmd = [
            cli_bin,
            "exec",
            "--ephemeral",
            "--skip-git-repo-check",
            "--ignore-user-config",
            "--ignore-rules",
            "-s",
            "read-only",
            "-C",
            str(SANDBOX_DIR),
            "-m",
            model,
            "-c",
            f'model_reasoning_effort="{effort}"',
            "-c",
            f'service_tier="{service_tier}"',
            "-o",
            tmp_path,
            "-",
        ]

        proc = subprocess.run(
            cmd,
            input=prompt,
            text=True,
            capture_output=True,
            timeout=CLI_TIMEOUT_SEC,
            cwd=str(SANDBOX_DIR),
            shell=False,
            check=False,
        )

        file_output = ""
        if tmp_path and os.path.exists(tmp_path):
            with open(tmp_path, "r", encoding="utf-8", errors="replace") as f:
                file_output = clean_cli_output(f.read())

        if proc.returncode != 0:
            err_msg = clean_cli_output(proc.stderr or proc.stdout or f"exit code {proc.returncode}")
            raise RuntimeError(f"GPT CLI (codex) failed: {err_msg[:500]}")

        if file_output:
            return file_output

        stdout_output = clean_cli_output(proc.stdout)
        if stdout_output:
            return stdout_output

        raise RuntimeError("GPT CLI (codex) returned empty output.")
    finally:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.unlink(tmp_path)
            except OSError:
                pass


def run_agy_cli(cli_bin: str, model: str, effort: str, prompt: str) -> str:
    cmd = [
        cli_bin,
        "--disable-slash-commands",
        "--output-format",
        "text",
        "--model",
        model,
        "--effort",
        effort,
        "--sandbox",
        f"-p={prompt}",
    ]
    proc = subprocess.run(
        cmd,
        stdin=subprocess.DEVNULL,
        text=True,
        capture_output=True,
        timeout=CLI_TIMEOUT_SEC,
        cwd=str(SANDBOX_DIR),
        shell=False,
        check=False,
    )
    if proc.returncode != 0:
        err_msg = clean_cli_output(proc.stderr or proc.stdout or f"exit code {proc.returncode}")
        raise RuntimeError(f"AGY CLI failed: {err_msg[:500]}")

    output = clean_cli_output(proc.stdout)
    if not output:
        raise RuntimeError("AGY CLI returned empty output.")
    return output


def run_grok_cli(cli_bin: str, model: str, prompt: str) -> str:
    # Defense-in-depth: strictly enforce xAI Grok allowlist right before invoking cursor-agent
    if not GROK_MODEL_PATTERN.match(model):
        raise ModelRoutingError(f"Refused non-Grok model on Cursor CLI: {model!r}")

    cmd = [
        cli_bin,
        "-p",
        "--mode",
        "ask",
        "--model",
        model,
        "--output-format",
        "text",
        "--trust",
        "--workspace",
        str(SANDBOX_DIR),
    ]
    proc = subprocess.run(
        cmd,
        input=prompt,
        text=True,
        capture_output=True,
        timeout=CLI_TIMEOUT_SEC,
        cwd=str(SANDBOX_DIR),
        shell=False,
        check=False,
    )
    if proc.returncode != 0:
        err_msg = clean_cli_output(proc.stderr or proc.stdout or f"exit code {proc.returncode}")
        raise RuntimeError(f"Grok CLI (cursor-agent) failed: {err_msg[:500]}")

    output = clean_cli_output(proc.stdout)
    if not output:
        raise RuntimeError("Grok CLI (cursor-agent) returned empty output.")
    return output


def invoke_cli(engine_id: str, model: str, effort: str, fast: bool, prompt: str) -> tuple[str, bool]:
    cache_key = hashlib.sha256(
        f"{engine_id}\0{model}\0{effort}\0{int(fast)}\0{prompt}".encode("utf-8")
    ).hexdigest()
    cached = cache_get(cache_key)
    if cached is not None:
        return cached, True

    cli_bin = find_cli_binary(engine_id)
    if not cli_bin:
        spec = ENGINE_SPECS[engine_id]
        raise FileNotFoundError(
            f"{spec['label']} ({spec['subtitle']}) binary not found on this machine."
        )

    with SEMAPHORE:
        cached_after_wait = cache_get(cache_key)
        if cached_after_wait is not None:
            return cached_after_wait, True

        if engine_id == "gpt":
            output = run_gpt_cli(cli_bin, model, effort, fast, prompt)
        elif engine_id == "agy":
            output = run_agy_cli(cli_bin, model, effort, prompt)
        elif engine_id == "grok":
            output = run_grok_cli(cli_bin, model, prompt)
        else:
            raise ModelRoutingError(f"Unsupported engine: {engine_id!r}")

    if output:
        cache_set(cache_key, output)
    return output, False


class BridgeHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt: str, *args: Any) -> None:
        ts = time.strftime("%H:%M:%S")
        sys.stderr.write(f"[{ts}] {self.address_string()} - {fmt % args}\n")

    def _send_cors_headers(self) -> None:
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        req_headers = self.headers.get("Access-Control-Request-Headers")
        self.send_header(
            "Access-Control-Allow-Headers",
            req_headers if req_headers else "Content-Type, Authorization, X-Requested-With",
        )
        self.send_header("Access-Control-Allow-Private-Network", "true")
        self.send_header(
            "Access-Control-Expose-Headers",
            "X-Bridge-Cache, X-Bridge-Engine, X-Bridge-Effort, X-Bridge-Fast",
        )

    def _send_json(
        self,
        status: int,
        payload: dict[str, Any],
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self._send_cors_headers()
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        if extra_headers:
            for k, v in extra_headers.items():
                self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def do_OPTIONS(self) -> None:
        self.send_response(204)
        self._send_cors_headers()
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self) -> None:
        path = self.path.split("?", 1)[0].rstrip("/")
        if path in ("", "/health"):
            clis = discover_clis()
            with CACHE_LOCK:
                cache_entries = len(RESPONSE_CACHE)
            self._send_json(
                200,
                {
                    "status": "ok",
                    "service": "ai-translator-cli-bridge",
                    "host": HOST,
                    "port": PORT,
                    "default_engine": DEFAULT_ENGINE,
                    "max_concurrency": MAX_CONCURRENCY,
                    "timeout_sec": CLI_TIMEOUT_SEC,
                    "cache_size": CACHE_SIZE,
                    "cache_entries": cache_entries,
                    "clis": clis,
                },
            )
            return

        if path in ("/v1/models", "/models"):
            now = int(time.time())
            clis = discover_clis()
            data: list[dict[str, Any]] = []
            groups: dict[str, list[dict[str, Any]]] = {}

            for engine_id in ("gpt", "agy", "grok"):
                cli_info = clis[engine_id]
                spec = ENGINE_SPECS[engine_id]
                group_items: list[dict[str, Any]] = []
                for m in cli_info["models"]:
                    item = {
                        "id": m["id"],
                        "prefixed_id": f"{engine_id}/{m['id']}",
                        "object": "model",
                        "created": now,
                        "owned_by": spec["owned_by"],
                        "engine": engine_id,
                        "cli": engine_id,
                        "group": spec["label"],
                        "subtitle": spec["subtitle"],
                        "base_model": m["base_model"],
                        "available": cli_info["available"],
                    }
                    if "effort" in m:
                        item["effort"] = m["effort"]
                    if "fast" in m:
                        item["fast"] = m["fast"]
                    data.append(item)
                    group_items.append(item)
                groups[engine_id] = group_items

            self._send_json(
                200,
                {
                    "object": "list",
                    "data": data,
                    "groups": groups,
                },
            )
            return

        self._send_json(404, {"error": {"message": f"Not found: {path}"}})

    def do_POST(self) -> None:
        path = self.path.split("?", 1)[0].rstrip("/")
        if path not in ("/v1/chat/completions", "/chat/completions"):
            self._send_json(404, {"error": {"message": f"Not found: {path}"}})
            return

        try:
            content_len = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            content_len = 0

        raw = self.rfile.read(content_len) if content_len > 0 else b"{}"
        try:
            body = json.loads(raw.decode("utf-8"))
        except json.JSONDecodeError as exc:
            self._send_json(400, {"error": {"message": f"Invalid JSON: {exc}"}})
            return

        if not isinstance(body, dict):
            self._send_json(400, {"error": {"message": "Request body must be a JSON object"}})
            return

        messages = body.get("messages")
        if not isinstance(messages, list) or not messages:
            self._send_json(400, {"error": {"message": "Missing non-empty 'messages' list"}})
            return

        requested_model = body.get("model")
        explicit_engine = body.get("engine") or body.get("cli")
        explicit_effort = body.get("reasoning_effort") or body.get("effort")
        explicit_fast = body.get("fast")

        try:
            engine_id, model, effort, fast = resolve_route(
                requested_model,
                explicit_engine=explicit_engine,
                explicit_effort=explicit_effort,
                explicit_fast=explicit_fast,
            )
        except ModelRoutingError as exc:
            self._send_json(400, {"error": {"message": str(exc), "type": "invalid_request_error"}})
            return

        stream = bool(body.get("stream", False))
        prompt = build_prompt(messages)
        completion_id = f"chatcmpl-{uuid.uuid4().hex[:16]}"
        created = int(time.time())
        t0 = time.monotonic()

        if stream:
            self.send_response(200)
            self._send_cors_headers()
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "close")
            self.send_header("X-Bridge-Engine", engine_id)
            self.send_header("X-Bridge-Effort", effort)
            self.send_header("X-Bridge-Fast", "true" if fast else "false")
            self.end_headers()

            try:
                first_chunk = {
                    "id": completion_id,
                    "object": "chat.completion.chunk",
                    "created": created,
                    "model": model,
                    "choices": [
                        {
                            "index": 0,
                            "delta": {"role": "assistant", "content": ""},
                            "finish_reason": None,
                        }
                    ],
                }
                self.wfile.write(
                    f"data: {json.dumps(first_chunk, ensure_ascii=False)}\n\n".encode("utf-8")
                )
                self.wfile.flush()

                text, hit = invoke_cli(engine_id, model, effort, fast, prompt)
                content_chunk = {
                    "id": completion_id,
                    "object": "chat.completion.chunk",
                    "created": created,
                    "model": model,
                    "choices": [
                        {"index": 0, "delta": {"content": text}, "finish_reason": None}
                    ],
                }
                end_chunk = {
                    "id": completion_id,
                    "object": "chat.completion.chunk",
                    "created": created,
                    "model": model,
                    "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
                }
                self.wfile.write(
                    f"data: {json.dumps(content_chunk, ensure_ascii=False)}\n\n".encode("utf-8")
                )
                self.wfile.write(
                    f"data: {json.dumps(end_chunk, ensure_ascii=False)}\n\n".encode("utf-8")
                )
                self.wfile.write(b"data: [DONE]\n\n")
                self.wfile.flush()
                self.log_message(
                    "OK stream engine=%s model=%s effort=%s fast=%s cache=%s len=%d %.2fs",
                    engine_id,
                    model,
                    effort,
                    fast,
                    "HIT" if hit else "MISS",
                    len(text),
                    time.monotonic() - t0,
                )
            except BrokenPipeError:
                self.log_message("DISCONNECT stream engine=%s model=%s", engine_id, model)
            except Exception as exc:
                self.log_message("ERR stream engine=%s model=%s: %s", engine_id, model, exc)
                try:
                    err_chunk = {"error": {"message": str(exc), "type": "bridge_error"}}
                    self.wfile.write(
                        f"data: {json.dumps(err_chunk, ensure_ascii=False)}\n\n".encode("utf-8")
                    )
                    self.wfile.write(b"data: [DONE]\n\n")
                    self.wfile.flush()
                except BrokenPipeError:
                    pass
            return

        try:
            text, hit = invoke_cli(engine_id, model, effort, fast, prompt)
        except subprocess.TimeoutExpired:
            self._send_json(
                504,
                {
                    "error": {
                        "message": f"{ENGINE_SPECS[engine_id]['label']} timed out after {CLI_TIMEOUT_SEC}s"
                    }
                },
            )
            return
        except FileNotFoundError as exc:
            self._send_json(503, {"error": {"message": str(exc)}})
            return
        except ModelRoutingError as exc:
            self._send_json(400, {"error": {"message": str(exc)}})
            return
        except Exception as exc:
            self.log_message("ERR engine=%s model=%s: %s", engine_id, model, exc)
            self._send_json(502, {"error": {"message": str(exc)}})
            return

        self.log_message(
            "OK engine=%s model=%s effort=%s fast=%s cache=%s len=%d %.2fs",
            engine_id,
            model,
            effort,
            fast,
            "HIT" if hit else "MISS",
            len(text),
            time.monotonic() - t0,
        )
        self._send_json(
            200,
            {
                "id": completion_id,
                "object": "chat.completion",
                "created": created,
                "model": model,
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": text},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
            },
            extra_headers={
                "X-Bridge-Cache": "HIT" if hit else "MISS",
                "X-Bridge-Engine": engine_id,
                "X-Bridge-Effort": effort,
                "X-Bridge-Fast": "true" if fast else "false",
            },
        )


def main() -> None:
    clis = discover_clis()
    server = ThreadingHTTPServer((HOST, PORT), BridgeHandler)
    print(f"CLI 網頁翻譯本機 Bridge 已啟動：http://{HOST}:{PORT}")
    print(f"唯讀空工作目錄：{SANDBOX_DIR}")
    print(f"並發上限：{MAX_CONCURRENCY} | 逾時：{CLI_TIMEOUT_SEC}s | 快取：{CACHE_SIZE} 條")
    for eng_id in ("gpt", "agy", "grok"):
        info = clis[eng_id]
        status = f"可用 ({info['bin']})" if info["available"] else "未找到"
        print(f"  - {info['label']} ({info['subtitle']}): {status} | 預設: {info['default_model']}")
    print("按 Ctrl+C 停止服務。")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n正在停止 CLI Bridge...")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()

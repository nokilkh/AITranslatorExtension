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
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

ALLOWED_LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}
RAW_HOST = os.environ.get("BRIDGE_HOST", "127.0.0.1").strip()
HOST = RAW_HOST if RAW_HOST in ALLOWED_LOOPBACK_HOSTS else "127.0.0.1"
PORT = int(os.environ.get("BRIDGE_PORT", "8787"))
MAX_CONCURRENCY = max(1, int(os.environ.get("BRIDGE_MAX_CONCURRENCY", "6")))
CLI_TIMEOUT_SEC = max(15, int(os.environ.get("BRIDGE_TIMEOUT_SEC", "120")))
CACHE_SIZE = max(0, int(os.environ.get("BRIDGE_CACHE_SIZE", "500")))


def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        return default


MODEL_CACHE_TTL_SEC = _env_int("BRIDGE_MODEL_CACHE_TTL_SEC", 300)
MODEL_DISCOVERY_TIMEOUT_SEC = max(1, _env_int("BRIDGE_DISCOVERY_TIMEOUT_SEC", 10))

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
ZERO_WIDTH_RE = re.compile(r"[\u200b-\u200d\ufeff]")
_EFFORT_SUFFIXES = ("xhigh", "medium", "high", "low", "max", "none")
_SKIPPED_EFFORTS = frozenset({"xhigh", "max", "none"})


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
MODEL_DISCOVERY_LOCK = threading.Lock()
MODEL_DISCOVERY_STATE: dict[str, dict[str, Any]] = {}
MODEL_DISCOVERY_INFLIGHT: dict[str, threading.Event] = {}
DYNAMIC_GROK_ALIASES: dict[str, str] = {}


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


def codex_models_cache_path() -> Path:
    return Path(os.environ.get("CODEX_HOME", str(Path.home() / ".codex"))) / "models_cache.json"


def strip_cli_decorations(text: str) -> str:
    return ZERO_WIDTH_RE.sub("", ANSI_ESCAPE_RE.sub("", text or ""))


def _cli_fingerprint(cli_bin: str | None) -> tuple[str | None, int | None]:
    if not cli_bin:
        return (None, None)
    try:
        real = os.path.realpath(cli_bin)
    except OSError:
        return (cli_bin, None)
    try:
        return (real, os.stat(real).st_mtime_ns)
    except OSError:
        return (real, None)


def codex_cache_fingerprint() -> tuple[bool, int | None, int | None]:
    try:
        st = codex_models_cache_path().stat()
        return (True, st.st_mtime_ns, st.st_size)
    except OSError:
        return (False, None, None)


def engine_disk_fingerprint(engine_id: str) -> tuple[Any, ...]:
    cli_fp = _cli_fingerprint(find_cli_binary(engine_id))
    if engine_id == "gpt":
        return (cli_fp, codex_cache_fingerprint())
    return (cli_fp,)


def split_effort_suffix(raw_id: str) -> tuple[str, str | None]:
    text = raw_id.strip()
    for eff in _EFFORT_SUFFIXES:
        suffix = f"-{eff}"
        if text.endswith(suffix) and len(text) > len(suffix):
            return text[: -len(suffix)], eff
    return text, None


def split_fast_and_effort(raw_id: str) -> tuple[str, str | None, bool]:
    text = raw_id.strip()
    is_fast = False
    if text.endswith("-fast") and len(text) > len("-fast"):
        is_fast = True
        text = text[: -len("-fast")]
    base, effort = split_effort_suffix(text)
    return base, effort, is_fast


def _grok_version_key(label: str) -> tuple[int, ...]:
    match = re.search(r"(\d+(?:\.\d+)*)", label or "")
    if not match:
        return (0,)
    return tuple(int(part) for part in match.group(1).split("."))


def _allowed_efforts_from_levels(model: dict[str, Any]) -> list[str]:
    levels = model.get("supported_reasoning_levels")
    found: set[str] = set()
    if isinstance(levels, list):
        for level in levels:
            if isinstance(level, dict):
                name = str(level.get("effort", "")).strip().lower()
            elif isinstance(level, str):
                name = level.strip().lower()
            else:
                continue
            if name in ALLOWED_EFFORTS:
                found.add(name)
    if not found:
        return list(ALLOWED_EFFORTS)
    return [effort for effort in ALLOWED_EFFORTS if effort in found]


def parse_gpt_models_payload(payload: Any) -> list[dict[str, Any]]:
    if isinstance(payload, dict):
        raw_models = payload.get("models")
    elif isinstance(payload, list):
        raw_models = payload
    else:
        return []
    if not isinstance(raw_models, list):
        return []

    ranked: list[tuple[float, int, str]] = []
    for idx, model in enumerate(raw_models):
        if not isinstance(model, dict):
            continue
        if model.get("visibility") == "hide":
            continue
        slug = model.get("slug")
        if not isinstance(slug, str) or not MODEL_ID_PATTERN.match(slug):
            continue
        priority = model.get("priority")
        if isinstance(priority, bool) or not isinstance(priority, (int, float)):
            sort_priority: float = 10**9
        else:
            sort_priority = float(priority)
        ranked.append((sort_priority, idx, slug))
    ranked.sort(key=lambda item: (item[0], item[1]))

    by_index = {idx: model for idx, model in enumerate(raw_models) if isinstance(model, dict)}
    result: list[dict[str, Any]] = []
    for _priority, idx, slug in ranked:
        model = by_index.get(idx) or {}
        result.append(
            {
                "id": slug,
                "label": slug,
                "efforts": _allowed_efforts_from_levels(model),
                "supports_fast": True,
                "has_effort_suffix": False,
                "variant_ids": {},
            }
        )
    return result


def parse_agy_models_output(stdout: str) -> list[dict[str, Any]]:
    grouped: OrderedDict[str, dict[str, Any]] = OrderedDict()
    for raw_line in (stdout or "").splitlines():
        line = strip_cli_decorations(raw_line).strip()
        if "\t" not in line:
            continue
        raw_id, _name = line.split("\t", 1)
        raw_id = raw_id.strip()
        if not raw_id or not MODEL_ID_PATTERN.match(raw_id):
            continue
        base, effort = split_effort_suffix(raw_id)
        if effort in _SKIPPED_EFFORTS:
            continue
        if effort in ALLOWED_EFFORTS:
            if not base or not MODEL_ID_PATTERN.match(base):
                continue
            entry = grouped.get(base)
            if entry is None:
                entry = {
                    "id": base,
                    "label": base,
                    "efforts": [],
                    "supports_fast": False,
                    "has_effort_suffix": True,
                    "variant_ids": {},
                }
                grouped[base] = entry
            else:
                entry["has_effort_suffix"] = True
            if effort not in entry["efforts"]:
                entry["efforts"].append(effort)
            entry["variant_ids"][effort] = raw_id
            continue
        entry = grouped.get(raw_id)
        if entry is None:
            grouped[raw_id] = {
                "id": raw_id,
                "label": raw_id,
                "efforts": [],
                "supports_fast": False,
                "has_effort_suffix": False,
                "variant_ids": {"": raw_id},
            }
        elif entry.get("has_effort_suffix"):
            entry["variant_ids"].setdefault("", raw_id)
    for entry in grouped.values():
        entry["efforts"] = [effort for effort in ALLOWED_EFFORTS if effort in entry["efforts"]]
    return list(grouped.values())


def parse_grok_models_output(stdout: str) -> list[dict[str, Any]]:
    grouped: OrderedDict[str, dict[str, Any]] = OrderedDict()
    for raw_line in (stdout or "").splitlines():
        line = strip_cli_decorations(raw_line).strip()
        if not line:
            continue
        matched = re.match(r"^(\S+)\s+-\s+\S", line)
        if not matched:
            continue
        raw_id = matched.group(1).strip()
        if not raw_id or not GROK_MODEL_PATTERN.match(raw_id):
            continue
        base, effort, is_fast = split_fast_and_effort(raw_id)
        if effort in _SKIPPED_EFFORTS:
            continue
        if effort is not None and effort not in ALLOWED_EFFORTS:
            continue
        if not base or not GROK_MODEL_PATTERN.match(base):
            continue
        entry = grouped.get(base)
        if entry is None:
            entry = {
                "id": base,
                "label": re.sub(r"^cursor-", "", base),
                "efforts": [],
                "supports_fast": False,
                "has_effort_suffix": False,
                "variant_ids": {},
            }
            grouped[base] = entry
        if effort in ALLOWED_EFFORTS:
            entry["has_effort_suffix"] = True
            if effort not in entry["efforts"]:
                entry["efforts"].append(effort)
            entry["variant_ids"][(effort, is_fast)] = raw_id
        else:
            entry["variant_ids"][(None, is_fast)] = raw_id
        if is_fast:
            entry["supports_fast"] = True
    models = list(grouped.values())
    for entry in models:
        entry["efforts"] = [effort for effort in ALLOWED_EFFORTS if effort in entry["efforts"]]
    models.sort(key=lambda item: _grok_version_key(str(item.get("label") or "")), reverse=True)
    return models


def _load_codex_models_payload() -> Any:
    with codex_models_cache_path().open("r", encoding="utf-8") as handle:
        return json.load(handle)


def _run_models_command(cli_bin: str) -> str:
    proc = subprocess.run(
        [cli_bin, "models"],
        stdin=subprocess.DEVNULL,
        text=True,
        capture_output=True,
        timeout=MODEL_DISCOVERY_TIMEOUT_SEC,
        cwd=str(SANDBOX_DIR),
        shell=False,
        check=False,
    )
    stdout = proc.stdout or ""
    if proc.returncode != 0 and not stdout.strip():
        err = clean_cli_output(proc.stderr or proc.stdout or f"exit code {proc.returncode}")
        raise RuntimeError(err[:300])
    return stdout


def _discover_engine_models(engine_id: str) -> list[dict[str, Any]]:
    if engine_id == "gpt":
        return parse_gpt_models_payload(_load_codex_models_payload())
    if engine_id == "agy":
        cli_bin = find_cli_binary("agy")
        if not cli_bin:
            raise FileNotFoundError("AGY CLI binary not found")
        return parse_agy_models_output(_run_models_command(cli_bin))
    if engine_id == "grok":
        cli_bin = find_cli_binary("grok")
        if not cli_bin:
            raise FileNotFoundError("Grok CLI binary not found")
        return parse_grok_models_output(_run_models_command(cli_bin))
    raise ModelRoutingError(f"Unsupported engine: {engine_id!r}")


def fallback_base_models(engine_id: str) -> list[dict[str, Any]]:
    spec = ENGINE_SPECS[engine_id]
    models: list[dict[str, Any]] = []
    for bm in spec["base_models"]:
        item: dict[str, Any] = {
            "id": bm["id"],
            "label": bm.get("label", bm["id"]),
            "efforts": list(ALLOWED_EFFORTS),
            "supports_fast": bool(spec["supports_fast"]),
            "has_effort_suffix": engine_id != "gpt",
            "variant_ids": {},
        }
        if engine_id == "agy":
            item["variant_ids"] = {eff: f"{bm['id']}-{eff}" for eff in ALLOWED_EFFORTS}
        elif engine_id == "grok":
            vids: dict[tuple[str, bool], str] = {}
            for eff in ALLOWED_EFFORTS:
                vids[(eff, False)] = f"{bm['id']}-{eff}"
                vids[(eff, True)] = f"{bm['id']}-{eff}-fast"
            item["variant_ids"] = vids
        models.append(item)
    return models


def _replace_grok_aliases(models: list[dict[str, Any]]) -> None:
    fresh: dict[str, str] = {}
    for bm in models:
        label = str(bm.get("label") or "")
        base = str(bm.get("id") or "")
        if label and base and label not in fresh:
            fresh[label] = base
    with MODEL_DISCOVERY_LOCK:
        DYNAMIC_GROK_ALIASES.clear()
        DYNAMIC_GROK_ALIASES.update(fresh)


def canonical_grok_base(base: str) -> str:
    with MODEL_DISCOVERY_LOCK:
        mapped = DYNAMIC_GROK_ALIASES.get(base)
    if mapped:
        return mapped
    return GROK_BASE_ALIASES.get(base, base)


def _store_model_state(
    engine_id: str,
    models: list[dict[str, Any]],
    source: str,
    fingerprint: tuple[Any, ...],
    updated_at: int | None,
) -> dict[str, Any]:
    if engine_id == "grok":
        _replace_grok_aliases(models)
    state = {
        "fingerprint": fingerprint,
        "base_models": models,
        "source": source,
        "updated_at": updated_at,
        "fetched_at": time.time(),
    }
    with MODEL_DISCOVERY_LOCK:
        MODEL_DISCOVERY_STATE[engine_id] = state
    return state


def _store_fallback(engine_id: str, fingerprint: tuple[Any, ...]) -> dict[str, Any]:
    return _store_model_state(
        engine_id,
        fallback_base_models(engine_id),
        "fallback",
        fingerprint,
        None,
    )


def _probe_and_publish(engine_id: str, keep_previous_on_error: bool) -> None:
    fingerprint = engine_disk_fingerprint(engine_id)
    try:
        models = _discover_engine_models(engine_id)
        if not models:
            raise RuntimeError(f"empty model list for {engine_id}")
        source = "live"
        updated_at: int | None = int(time.time())
    except Exception:
        if keep_previous_on_error:
            with MODEL_DISCOVERY_LOCK:
                prev = MODEL_DISCOVERY_STATE.get(engine_id)
                if (
                    prev is not None
                    and prev.get("source") == "live"
                    and prev.get("fingerprint") == fingerprint
                ):
                    prev["fetched_at"] = time.time()
                    return
        models = fallback_base_models(engine_id)
        source = "fallback"
        updated_at = None
    _store_model_state(engine_id, models, source, fingerprint, updated_at)


def _claim_inflight_locked(engine_id: str) -> tuple[threading.Event, bool]:
    existing = MODEL_DISCOVERY_INFLIGHT.get(engine_id)
    if existing is not None:
        return existing, False
    event = threading.Event()
    MODEL_DISCOVERY_INFLIGHT[engine_id] = event
    return event, True


def _spawn_model_probe(engine_id: str, event: threading.Event, keep_previous_on_error: bool) -> None:
    def _run() -> None:
        try:
            _probe_and_publish(engine_id, keep_previous_on_error=keep_previous_on_error)
        except Exception:
            if not keep_previous_on_error:
                _store_fallback(engine_id, engine_disk_fingerprint(engine_id))
        finally:
            with MODEL_DISCOVERY_LOCK:
                MODEL_DISCOVERY_INFLIGHT.pop(engine_id, None)
            event.set()

    threading.Thread(target=_run, name=f"model-refresh-{engine_id}", daemon=True).start()


def get_engine_models(engine_id: str, force_refresh: bool = False) -> dict[str, Any]:
    fingerprint = engine_disk_fingerprint(engine_id)
    now = time.time()

    with MODEL_DISCOVERY_LOCK:
        state = MODEL_DISCOVERY_STATE.get(engine_id)
        if (
            state is not None
            and not force_refresh
            and state.get("fingerprint") == fingerprint
            and (now - float(state.get("fetched_at", 0.0))) <= MODEL_CACHE_TTL_SEC
        ):
            return state

        stale_cache = None
        if (
            state is not None
            and not force_refresh
            and state.get("fingerprint") == fingerprint
        ):
            stale_cache = state
        event, is_leader = _claim_inflight_locked(engine_id)

    if stale_cache is not None:
        if is_leader:
            _spawn_model_probe(engine_id, event, keep_previous_on_error=True)
        return stale_cache

    if not is_leader:
        event.wait(timeout=MODEL_DISCOVERY_TIMEOUT_SEC + 5.0)
        with MODEL_DISCOVERY_LOCK:
            current = MODEL_DISCOVERY_STATE.get(engine_id)
        if current is not None:
            return current
        return {
            "fingerprint": fingerprint,
            "base_models": fallback_base_models(engine_id),
            "source": "fallback",
            "updated_at": None,
            "fetched_at": time.time(),
        }

    try:
        _probe_and_publish(engine_id, keep_previous_on_error=False)
    except Exception:
        _store_fallback(engine_id, fingerprint)
    finally:
        with MODEL_DISCOVERY_LOCK:
            MODEL_DISCOVERY_INFLIGHT.pop(engine_id, None)
        event.set()

    with MODEL_DISCOVERY_LOCK:
        current = MODEL_DISCOVERY_STATE.get(engine_id)
    if current is None:
        return _store_fallback(engine_id, fingerprint)
    return current


def public_base_model(bm: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": bm["id"],
        "label": bm.get("label", bm["id"]),
        "efforts": list(bm.get("efforts") or []),
        "supports_fast": bool(bm.get("supports_fast")),
        "has_effort_suffix": bool(bm.get("has_effort_suffix")),
    }


def adjusted_default_config(engine_id: str, base_models: list[dict[str, Any]]) -> dict[str, Any]:
    dc = dict(ENGINE_SPECS[engine_id]["default_config"])
    if not base_models:
        return dc
    known_ids = {bm["id"] for bm in base_models}
    if dc["model"] not in known_ids:
        by_label = {bm.get("label"): bm["id"] for bm in base_models}
        dc["model"] = by_label.get(dc["model"], base_models[0]["id"])
    selected = next((bm for bm in base_models if bm["id"] == dc["model"]), base_models[0])
    dc["model"] = selected["id"]
    efforts = list(selected.get("efforts") or [])
    if efforts and dc.get("effort") not in efforts:
        dc["effort"] = efforts[0]
    if engine_id == "agy" or not selected.get("supports_fast"):
        dc["fast"] = False
    return dc


def compose_effective_model(engine_id: str, base_model: str, effort: str, fast: bool) -> str:
    if engine_id == "gpt":
        return base_model
    if engine_id == "agy":
        return f"{base_model}-{effort}" if effort else base_model
    if engine_id == "grok":
        if not effort:
            return f"{base_model}{'-fast' if fast else ''}"
        return f"{base_model}-{effort}{'-fast' if fast else ''}"
    return base_model


def select_cli_model(engine_id: str, bm: dict[str, Any], effort: str, fast: bool) -> str:
    base = str(bm["id"])
    vids = bm.get("variant_ids") or {}
    if engine_id == "gpt":
        return base
    if engine_id == "agy":
        if not bm.get("has_effort_suffix"):
            return str(vids.get("", base))
        if effort and effort in vids:
            return str(vids[effort])
        if effort:
            return f"{base}-{effort}"
        return base
    if engine_id == "grok":
        has_eff = bool(bm.get("has_effort_suffix"))
        key = (effort if has_eff else None, bool(fast))
        if key in vids:
            chosen = str(vids[key])
        elif not has_eff:
            if not fast and (None, False) in vids:
                chosen = str(vids[(None, False)])
            elif fast and bm.get("supports_fast"):
                chosen = str(vids.get((None, True), f"{base}-fast"))
            else:
                chosen = str(vids.get((None, False), base))
        else:
            chosen = compose_effective_model("grok", base, effort or "low", fast)
        if not GROK_MODEL_PATTERN.match(chosen):
            raise ModelRoutingError(
                f"Grok CLI strictly allows xAI Grok models only; rejected model {chosen!r}."
            )
        return chosen
    return base


def list_expanded_models(engine_id: str, base_models: list[dict[str, Any]]) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    if engine_id == "gpt":
        for bm in base_models:
            items.append({"id": bm["id"], "base_model": bm["id"], "label": bm.get("label", bm["id"])})
        return items
    if engine_id == "agy":
        for bm in base_models:
            if not bm.get("has_effort_suffix"):
                vid = (bm.get("variant_ids") or {}).get("", bm["id"])
                items.append({"id": vid, "base_model": bm["id"], "label": bm.get("label", bm["id"])})
                continue
            efforts = list(bm.get("efforts") or ALLOWED_EFFORTS)
            vids = bm.get("variant_ids") or {}
            for eff in efforts:
                full = vids.get(eff) or f"{bm['id']}-{eff}"
                items.append({"id": full, "base_model": bm["id"], "effort": eff, "label": full})
        return items
    if engine_id == "grok":
        for bm in base_models:
            vids = bm.get("variant_ids") or {}
            if not bm.get("has_effort_suffix"):
                fast_flags = (True, False) if bm.get("supports_fast") else (False,)
                emitted = False
                for is_fast in fast_flags:
                    full = vids.get((None, is_fast))
                    if full is None and not vids:
                        full = bm["id"] + ("-fast" if is_fast else "")
                    if not full or not GROK_MODEL_PATTERN.match(str(full)):
                        continue
                    items.append(
                        {"id": full, "base_model": bm["id"], "fast": is_fast, "label": full}
                    )
                    emitted = True
                if not emitted and GROK_MODEL_PATTERN.match(str(bm["id"])):
                    items.append(
                        {"id": bm["id"], "base_model": bm["id"], "fast": False, "label": bm.get("label", bm["id"])}
                    )
                continue
            efforts = list(bm.get("efforts") or ALLOWED_EFFORTS)
            fast_flags = (True, False) if bm.get("supports_fast") else (False,)
            for eff in efforts:
                for is_fast in fast_flags:
                    full = vids.get((eff, is_fast))
                    if full is None:
                        if vids:
                            continue
                        full = compose_effective_model("grok", bm["id"], eff, is_fast)
                    if not GROK_MODEL_PATTERN.match(str(full)):
                        continue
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


def discover_clis(force_refresh: bool = False) -> dict[str, dict[str, Any]]:
    engine_ids = ("gpt", "agy", "grok")
    states: dict[str, dict[str, Any]] = {}
    with ThreadPoolExecutor(max_workers=3, thread_name_prefix="cli-model-probe") as pool:
        futures = {
            engine_id: pool.submit(get_engine_models, engine_id, force_refresh)
            for engine_id in engine_ids
        }
        for engine_id in engine_ids:
            try:
                states[engine_id] = futures[engine_id].result(
                    timeout=MODEL_DISCOVERY_TIMEOUT_SEC + 15
                )
            except Exception:
                with MODEL_DISCOVERY_LOCK:
                    current = MODEL_DISCOVERY_STATE.get(engine_id)
                if current is not None:
                    states[engine_id] = current
                else:
                    states[engine_id] = _store_fallback(
                        engine_id, engine_disk_fingerprint(engine_id)
                    )

    result: dict[str, dict[str, Any]] = {}
    for engine_id in engine_ids:
        spec = ENGINE_SPECS[engine_id]
        state = states[engine_id]
        base_models = list(state.get("base_models") or [])
        cli_bin = find_cli_binary(engine_id)
        dc = adjusted_default_config(engine_id, base_models)
        selected = next((bm for bm in base_models if bm["id"] == dc["model"]), None)
        if selected is None:
            default_full = compose_effective_model(engine_id, dc["model"], dc["effort"], bool(dc["fast"]))
        else:
            effort_for_model = "" if engine_id == "agy" and not selected.get("has_effort_suffix") else dc["effort"]
            try:
                default_full = select_cli_model(engine_id, selected, effort_for_model, bool(dc["fast"]))
            except ModelRoutingError:
                default_full = selected["id"]
        result[engine_id] = {
            "id": engine_id,
            "label": spec["label"],
            "subtitle": spec["subtitle"],
            "available": cli_bin is not None,
            "bin": cli_bin,
            "supports_fast": spec["supports_fast"],
            "efforts": list(spec["efforts"]),
            "default_config": dc,
            "default_model": default_full,
            "base_models": [public_base_model(bm) for bm in base_models],
            "model_source": state.get("source") or "fallback",
            "models_updated_at": state.get("updated_at"),
            "models": list_expanded_models(engine_id, base_models),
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
    """Parse optional effort and -fast suffixes from a full model ID."""
    text = raw.strip()
    inferred_fast: bool | None = None
    if text.endswith("-fast") and len(text) > len("-fast"):
        inferred_fast = True
        text = text[: -len("-fast")]
    base, effort = split_effort_suffix(text)
    inferred_effort = effort if effort in ALLOWED_EFFORTS else None
    return base, inferred_effort, inferred_fast


def _has_any_prefix(value: str, prefixes: tuple[str, ...]) -> bool:
    lower = value.lower()
    return any(lower.startswith(prefix) for prefix in prefixes)


def match_catalog_model(
    engine_id: str,
    models: list[dict[str, Any]],
    raw: str,
) -> tuple[dict[str, Any] | None, str | None, bool | None]:
    for bm in models:
        if raw == bm.get("id") or raw == bm.get("label"):
            return bm, None, None
        for key, vid in (bm.get("variant_ids") or {}).items():
            if vid != raw:
                continue
            if isinstance(key, tuple) and len(key) == 2:
                eff, is_fast = key
                parsed_eff = eff if eff in ALLOWED_EFFORTS else None
                return bm, parsed_eff, bool(is_fast)
            if key in ALLOWED_EFFORTS:
                return bm, str(key), None
            return bm, None, None

    base, effort, is_fast = split_suffix_effort_fast(raw)
    if engine_id == "grok" and GROK_MODEL_PATTERN.match(base):
        base = canonical_grok_base(base)
    if base == raw and engine_id != "grok":
        return None, None, None
    for bm in models:
        if base == bm.get("id") or base == bm.get("label"):
            return bm, effort, is_fast
    return None, None, None


def _coerce_listed_effort(
    bm: dict[str, Any] | None,
    explicit_effort: str | None,
    parsed_effort: str | None,
    fallback: str,
    *,
    blank_when_unsuffixed: bool,
) -> str:
    if bm is not None and blank_when_unsuffixed and not bm.get("has_effort_suffix"):
        return explicit_effort or ""
    effort = explicit_effort or parsed_effort or fallback
    if bm is None:
        return effort
    allowed = list(bm.get("efforts") or [])
    if allowed and effort not in allowed:
        if explicit_effort:
            raise ModelRoutingError(
                f"Unsupported reasoning_effort: {explicit_effort!r} (expected {'/'.join(allowed)})"
            )
        return str(allowed[0])
    return effort


def infer_engine_from_catalog(raw: str) -> str | None:
    base, _effort, _fast = split_suffix_effort_fast(raw)
    if GROK_MODEL_PATTERN.match(raw) or GROK_MODEL_PATTERN.match(base):
        return "grok"
    for engine_id in ("gpt", "agy"):
        state = get_engine_models(engine_id, force_refresh=False)
        bm, _parsed_eff, _parsed_fast = match_catalog_model(
            engine_id, list(state.get("base_models") or []), raw
        )
        if bm is not None:
            return engine_id
    if _has_any_prefix(raw, ("gemini-", "claude-")) or _has_any_prefix(base, ("gemini-", "claude-")):
        return "agy"
    if _has_any_prefix(raw, ("gpt-", "o3", "o4", "codex")) or _has_any_prefix(base, ("gpt-", "o3", "o4", "codex")):
        return "gpt"
    return None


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
        state = get_engine_models(target_engine, force_refresh=False)
        base_models = list(state.get("base_models") or [])
        dc = adjusted_default_config(target_engine, base_models)
        selected = next((bm for bm in base_models if bm["id"] == dc["model"]), None)
        if selected is None and base_models:
            selected = base_models[0]
        explicit_given = explicit_effort is not None and str(explicit_effort).strip() != ""
        explicit_eff_val = normalize_effort(explicit_effort) if explicit_given else None
        fast_opt = parse_bool_optional(explicit_fast)
        fast = dc["fast"] if fast_opt is None else fast_opt
        if target_engine == "agy":
            fast = False
        effort = _coerce_listed_effort(
            selected,
            explicit_eff_val,
            None,
            str(dc["effort"]),
            blank_when_unsuffixed=target_engine == "agy",
        )
        if selected is not None and not selected.get("supports_fast") and fast_opt is None:
            fast = False
        if selected is None:
            cli_model = compose_effective_model(target_engine, dc["model"], effort, fast)
        else:
            cli_model = select_cli_model(target_engine, selected, effort, fast)
        if target_engine == "grok" and not GROK_MODEL_PATTERN.match(cli_model):
            raise ModelRoutingError(
                f"Grok CLI strictly allows xAI Grok models only; rejected model {cli_model!r}."
            )
        return target_engine, cli_model, effort, fast

    if not MODEL_ID_PATTERN.match(raw):
        raise ModelRoutingError(f"Invalid model identifier: {raw!r}")

    if engine is None:
        engine = infer_engine_from_catalog(raw)
        if engine is None:
            raise ModelRoutingError(f"Cannot route model {raw!r} to any local CLI (gpt/agy/grok).")

    fast_opt = parse_bool_optional(explicit_fast)
    explicit_eff_val = (
        normalize_effort(explicit_effort)
        if explicit_effort is not None and str(explicit_effort).strip() != ""
        else None
    )

    if engine == "gpt":
        state = get_engine_models("gpt", force_refresh=False)
        models = list(state.get("base_models") or [])
        bm, parsed_eff, parsed_fast = match_catalog_model("gpt", models, raw)
        base, split_eff, split_fast = split_suffix_effort_fast(raw)
        parsed_eff = parsed_eff if parsed_eff is not None else split_eff
        parsed_fast = parsed_fast if parsed_fast is not None else split_fast
        if bm is None and not _has_any_prefix(raw, ("gpt-", "o3", "o4", "codex")) and not _has_any_prefix(base, ("gpt-", "o3", "o4", "codex")):
            raise ModelRoutingError(f"Model {raw!r} is not supported on GPT CLI (Codex CLI).")
        fallback_effort = ENGINE_SPECS["gpt"]["default_config"]["effort"]
        if bm is not None and explicit_eff_val is None and parsed_eff is None:
            selected_efforts = list(bm.get("efforts") or [])
            if selected_efforts and fallback_effort not in selected_efforts:
                fallback_effort = str(selected_efforts[0])
        effort = _coerce_listed_effort(
            bm,
            explicit_eff_val,
            parsed_eff,
            str(fallback_effort),
            blank_when_unsuffixed=False,
        )
        fast = fast_opt if fast_opt is not None else (True if parsed_fast else False)
        cli_model = bm["id"] if bm is not None else base
        return "gpt", cli_model, effort, fast

    if engine == "agy":
        state = get_engine_models("agy", force_refresh=False)
        models = list(state.get("base_models") or [])
        bm, parsed_eff, _parsed_fast = match_catalog_model("agy", models, raw)
        base, split_eff, _split_fast = split_suffix_effort_fast(raw)
        parsed_eff = parsed_eff if parsed_eff is not None else split_eff
        if bm is None and not _has_any_prefix(raw, ("gemini-", "claude-")) and not _has_any_prefix(base, ("gemini-", "claude-")):
            raise ModelRoutingError(f"Model {raw!r} is not supported on AGY CLI (Antigravity CLI).")
        if bm is not None and not bm.get("has_effort_suffix"):
            effort = explicit_eff_val or ""
            cli_model = select_cli_model("agy", bm, effort, False)
            return "agy", cli_model, effort, False
        fallback_effort = ENGINE_SPECS["agy"]["default_config"]["effort"]
        target = bm
        if target is None:
            cli_model = compose_effective_model(
                "agy",
                base,
                explicit_eff_val or parsed_eff or fallback_effort,
                False,
            )
            return "agy", cli_model, explicit_eff_val or parsed_eff or fallback_effort, False
        effort = _coerce_listed_effort(
            target,
            explicit_eff_val,
            parsed_eff,
            str(fallback_effort),
            blank_when_unsuffixed=False,
        )
        cli_model = select_cli_model("agy", target, effort, False)
        return "agy", cli_model, effort, False

    if engine == "grok":
        if not GROK_MODEL_PATTERN.match(raw):
            raise ModelRoutingError(
                f"Grok CLI strictly allows xAI Grok models only; rejected model {raw!r}."
            )
        base, parsed_eff, parsed_fast = split_suffix_effort_fast(raw)
        if not GROK_MODEL_PATTERN.match(base):
            raise ModelRoutingError(
                f"Grok CLI strictly allows xAI Grok models only; rejected model {raw!r}."
            )
        state = get_engine_models("grok", force_refresh=False)
        models = list(state.get("base_models") or [])
        base = canonical_grok_base(base)
        if not GROK_MODEL_PATTERN.match(base):
            raise ModelRoutingError(
                f"Grok CLI strictly allows xAI Grok models only; rejected model {raw!r}."
            )
        bm, matched_eff, matched_fast = match_catalog_model("grok", models, raw)
        if parsed_eff is None:
            parsed_eff = matched_eff
        if parsed_fast is None and matched_fast is not None:
            parsed_fast = matched_fast
        if bm is None:
            for item in models:
                if item.get("id") == base or item.get("label") == base:
                    bm = item
                    break
        if bm is not None:
            base = str(bm["id"])
            if not GROK_MODEL_PATTERN.match(base):
                raise ModelRoutingError(
                    f"Grok CLI strictly allows xAI Grok models only; rejected model {raw!r}."
                )
        fallback_effort = ENGINE_SPECS["grok"]["default_config"]["effort"]
        unsuffixed = bm is not None and not bm.get("has_effort_suffix")
        effort = _coerce_listed_effort(
            bm,
            explicit_eff_val,
            parsed_eff,
            str(fallback_effort),
            blank_when_unsuffixed=unsuffixed,
        )
        if fast_opt is not None:
            fast = fast_opt
        elif parsed_fast is not None:
            fast = parsed_fast
        elif parsed_eff is not None:
            fast = False
        elif bm is not None and not bm.get("supports_fast"):
            fast = False
        else:
            fast = bool(ENGINE_SPECS["grok"]["default_config"]["fast"])
        if bm is not None:
            cli_model = select_cli_model("grok", bm, effort, fast)
        else:
            cli_model = compose_effective_model("grok", base, effort, fast)
        if not GROK_MODEL_PATTERN.match(cli_model):
            raise ModelRoutingError(
                f"Grok CLI strictly allows xAI Grok models only; rejected model {cli_model!r}."
            )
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
    ]
    if effort:
        cmd.extend(["--effort", effort])
    cmd.extend(
        [
            "--sandbox",
            f"-p={prompt}",
        ]
    )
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

    def _refresh_requested(self) -> bool:
        refresh_values = parse_qs(urlsplit(self.path).query).get("refresh", [])
        return any(str(value).strip().lower() in {"1", "true"} for value in refresh_values)

    def do_GET(self) -> None:
        path = self.path.split("?", 1)[0].rstrip("/")
        force_refresh = self._refresh_requested()
        if path in ("", "/health"):
            clis = discover_clis(force_refresh=force_refresh)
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
            clis = discover_clis(force_refresh=force_refresh)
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


def warmup_model_cache() -> None:
    try:
        discover_clis(force_refresh=True)
    except Exception:
        return


def main() -> None:
    threading.Thread(
        target=warmup_model_cache,
        name="model-cache-warmup",
        daemon=True,
    ).start()
    server = ThreadingHTTPServer((HOST, PORT), BridgeHandler)
    print(f"CLI 網頁翻譯本機 Bridge 已啟動：http://{HOST}:{PORT}")
    print(f"唯讀空工作目錄：{SANDBOX_DIR}")
    print(f"並發上限：{MAX_CONCURRENCY} | 逾時：{CLI_TIMEOUT_SEC}s | 快取：{CACHE_SIZE} 條")
    print(f"模型偵測快取：{MODEL_CACHE_TTL_SEC}s | 偵測逾時：{MODEL_DISCOVERY_TIMEOUT_SEC}s")
    for eng_id in ("gpt", "agy", "grok"):
        spec = ENGINE_SPECS[eng_id]
        cli_bin = find_cli_binary(eng_id)
        status = f"可用 ({cli_bin})" if cli_bin else "未找到"
        dc = spec["default_config"]
        default_full = compose_effective_model(eng_id, dc["model"], dc["effort"], bool(dc["fast"]))
        print(f"  - {spec['label']} ({spec['subtitle']}): {status} | 預設: {default_full}")
    print("本機模型清單於背景偵測中。按 Ctrl+C 停止服務。")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n正在停止 CLI Bridge...")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()

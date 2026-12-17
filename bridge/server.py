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

import json
import errno
import os
import re
import shutil
import socket
import sys
import threading
import time
import uuid
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs

if __package__:
    from . import jobs, agent_manager
    from .management_health import management_socket
    from .safe_log import LOGGER, log_dir, make_handler, safe_log
    from .runtime_config import BridgeError, SERVICE, load_config, normalize_error
    from .cli_runtime import CliRuntime, GROK_MODEL_PATTERN, fingerprint as _cli_fingerprint, remaining
else:
    import jobs, agent_manager
    from management_health import management_socket
    from safe_log import LOGGER, log_dir, make_handler, safe_log
    from runtime_config import BridgeError, SERVICE, load_config, normalize_error
    from cli_runtime import CliRuntime, GROK_MODEL_PATTERN, fingerprint as _cli_fingerprint, remaining

ALLOWED_EFFORTS = ("low", "medium", "high")
MODEL_ID_PATTERN = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._:-]{0,127}$")
ANSI_ESCAPE_RE = re.compile(r"\x1B(?:[@-Z\\-_]|\[[0-?]*[ -/]*[@-~])")
ZERO_WIDTH_RE = re.compile(r"[\u200b-\u200d\ufeff]")
_EFFORT_SUFFIXES = ("xhigh", "medium", "high", "low", "max", "none")
_SKIPPED_EFFORTS = frozenset({"xhigh", "max", "none"})


ENGINE_SPECS: dict[str, dict[str, Any]] = {
    "gpt": {
        "id": "gpt",
        "label": "GPT CLI",
        "subtitle": "Codex CLI",
        "owned_by": "codex-cli",
        "supports_fast": True,
        "efforts": list(ALLOWED_EFFORTS),
        "default_config": {
            "model": "gpt-6.2-astra",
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
            "model": "gemini-4-neon",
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
            "model": "grok-4.7",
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

DEFAULT_ENGINE = "grok"
CONFIG = load_config({})
RUNTIME = CliRuntime(CONFIG)
MODEL_DISCOVERY_LOCK = threading.Lock()
MODEL_DISCOVERY_STATE = {}
MODEL_DISCOVERY_INFLIGHT = {}
REGISTRY = None


def configure(config):
    global CONFIG, RUNTIME, REGISTRY, DEFAULT_ENGINE, HTTP_INFLIGHT_SEM
    CONFIG = config
    RUNTIME = CliRuntime(config)
    REGISTRY = jobs.Registry(config, complete)
    DEFAULT_ENGINE = os.environ.get("BRIDGE_DEFAULT_ENGINE", "grok").strip().lower()
    if DEFAULT_ENGINE not in ENGINE_SPECS:
        DEFAULT_ENGINE = "grok"
    HTTP_INFLIGHT_SEM = threading.BoundedSemaphore(config.max_http_inflight)
    with MODEL_DISCOVERY_LOCK:
        MODEL_DISCOVERY_STATE.clear()
        MODEL_DISCOVERY_INFLIGHT.clear()
    return REGISTRY


def find_cli_binary(engine_id: str) -> str | None:
    spec = ENGINE_SPECS[engine_id]
    env_bin = os.environ.get(spec["env_bin"], "").strip()
    if env_bin and Path(env_bin).is_file() and os.access(env_bin, os.X_OK):
        return os.path.abspath(env_bin)

    for candidate in spec["bin_candidates"]:
        if os.path.sep in candidate:
            if Path(candidate).is_file() and os.access(candidate, os.X_OK):
                return candidate
        else:
            found = shutil.which(candidate)
            if found and Path(found).is_file() and os.access(found, os.X_OK):
                return os.path.abspath(found)
    return None


def codex_models_cache_path() -> Path:
    return Path(os.environ.get("CODEX_HOME", str(Path.home() / ".codex"))) / "models_cache.json"


def strip_cli_decorations(text: str) -> str:
    return ZERO_WIDTH_RE.sub("", ANSI_ESCAPE_RE.sub("", text or ""))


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
    if "supported_reasoning_levels" not in model:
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
        if not isinstance(slug, str) or not MODEL_ID_PATTERN.fullmatch(slug):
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
        if any(entry["id"] == slug for entry in result):
            continue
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
        if not MODEL_ID_PATTERN.fullmatch(raw_id) or not GROK_MODEL_PATTERN.fullmatch(raw_id):
            continue
        base, effort, is_fast = split_fast_and_effort(raw_id)
        if effort in _SKIPPED_EFFORTS:
            continue
        if effort is not None and effort not in ALLOWED_EFFORTS:
            continue
        if not base or not GROK_MODEL_PATTERN.fullmatch(base):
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
            entry["variant_ids"][("", is_fast)] = raw_id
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


def _discover(engine, deadline, check):
    if engine == "gpt":
        return parse_gpt_models_payload(_load_codex_models_payload())
    binary = find_cli_binary(engine)
    if not binary:
        return []
    text = RUNTIME.probe(binary, "models", deadline, check)
    return (parse_agy_models_output if engine == "agy" else parse_grok_models_output)(text)


def _refresh(engine, fingerprint, event, previous, deadline, check):
    try:
        try:
            models = _discover(engine, deadline, check)
        except Exception:
            models = []
        now = time.monotonic()
        if models:
            state = dict(source="live", updated_at=int(time.time()), verified=now)
        elif previous and previous["source"] == "live" and now - previous["verified"] < 86400:
            state = dict(previous)
            models = previous["all_models"]
        else:
            models = fallback_base_models(engine)
            state = dict(source="fallback", updated_at=None, verified=0)
        # An explicit incompatible GPT list must not turn into the permissive fallback.
        allowed = [m for m in models if engine != "gpt" or m["efforts"]]
        blocked = frozenset(m["id"] for m in models if engine == "gpt" and not m["efforts"])
        state.update(base_models=allowed, all_models=models, blocked=blocked,
                     fingerprint=fingerprint, fetched_at=now)
        with MODEL_DISCOVERY_LOCK:
            if MODEL_DISCOVERY_INFLIGHT.get(engine) is event:
                MODEL_DISCOVERY_STATE[engine] = state
        return state
    finally:
        with MODEL_DISCOVERY_LOCK:
            if MODEL_DISCOVERY_INFLIGHT.get(engine) is event:
                MODEL_DISCOVERY_INFLIGHT.pop(engine)
        event.set()


def get_engine_models(engine_id, force_refresh=False, deadline=None, check=lambda: None):
    if deadline is None:
        deadline = time.monotonic() + CONFIG.discovery_timeout_sec + 1
    while True:
        check()
        remaining(deadline)
        fingerprint = engine_disk_fingerprint(engine_id)
        with MODEL_DISCOVERY_LOCK:
            old = MODEL_DISCOVERY_STATE.get(engine_id)
            now = time.monotonic()
            if old and (old["fingerprint"] != fingerprint or
                        (old["source"] == "live" and now - old["verified"] >= 86400)):
                old = None
            if old and not force_refresh and now - old["fetched_at"] < CONFIG.model_cache_ttl_sec:
                return old
            event = MODEL_DISCOVERY_INFLIGHT.get(engine_id)
            leader = event is None
            if leader:
                event = MODEL_DISCOVERY_INFLIGHT[engine_id] = threading.Event()
        args = (engine_id, fingerprint, event, old)
        if old and not force_refresh:
            if leader:
                refresh_deadline = time.monotonic() + CONFIG.discovery_timeout_sec
                threading.Thread(target=_refresh, args=(*args, refresh_deadline, lambda: None), daemon=True).start()
            return old
        if leader:
            state = _refresh(*args, deadline, check)
        else:
            while not event.wait(min(.05, remaining(deadline))):
                check()
            with MODEL_DISCOVERY_LOCK:
                state = MODEL_DISCOVERY_STATE.get(engine_id)
        check()
        remaining(deadline)
        if state and state["fingerprint"] == engine_disk_fingerprint(engine_id):
            return state


def public_base_model(bm: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": bm["id"],
        "label": bm.get("label", bm["id"]),
        "efforts": list(bm.get("efforts") or []),
        "supports_fast": bool(bm.get("supports_fast")),
        "has_effort_suffix": bool(bm.get("has_effort_suffix")),
    }


def _default(engine, models):
    default = dict(ENGINE_SPECS[engine]["default_config"])
    preferred = os.environ.get(f"BRIDGE_{engine.upper()}_DEFAULT_MODEL", default["model"])
    selected = next((m for m in models if m["id"] == preferred or m["label"] == preferred), models[0])
    return selected, default


def _grok_variant(models, raw, effort, fast):
    selected, defaults = _default("grok", models)
    if raw:
        if not GROK_MODEL_PATTERN.fullmatch(raw):
            raise BridgeError("invalid_model")
        # A base ID can also be an exact standalone variant. Explicit controls
        # make it a selector, otherwise the exact variant wins.
        base, _, _ = split_fast_and_effort(raw)
        selected = next((m for m in models if m["id"] == base), None)
        if selected is None:
            selected = next((m for m in models if m["label"] == base), None)
        if not selected:
            raise BridgeError("invalid_model")
        canonical = selected["id"] + raw[len(base):]
        if raw != base or (effort is None and fast is None and canonical in selected["variant_ids"].values()):
            for (level, flag), variant in selected["variant_ids"].items():
                if (variant == canonical and (effort is None or effort == level)
                        and (fast is None or fast == flag)):
                    return variant, level, flag
            raise BridgeError("invalid_model")
    for level in dict.fromkeys([defaults["effort"], *ALLOWED_EFFORTS, ""]):
        if effort is not None and effort != level:
            continue
        for flag in (defaults["fast"], not defaults["fast"]):
            variant = selected["variant_ids"].get((level, flag))
            if variant and (fast is None or fast == flag):
                return variant, level, flag
    raise BridgeError("invalid_model")


def list_expanded_models(engine_id, base_models):
    items = []
    for bm in base_models:
        if engine_id == "gpt":
            items.append(dict(id=bm["id"], base_model=bm["id"], label=bm["label"]))
            continue
        for key, model in bm["variant_ids"].items():
            item = dict(id=model, base_model=bm["id"], label=model)
            if engine_id == "grok":
                if not GROK_MODEL_PATTERN.fullmatch(model):
                    continue
                key, item["fast"] = key
            if key:
                item["effort"] = key
            items.append(item)
    return items


def parse_bool_optional(value):
    if value is None or isinstance(value, bool):
        return value
    if type(value) is int and value in (0, 1):
        return bool(value)
    if isinstance(value, str):
        low = value.strip().lower()
        if low in ("true", "1", "yes", "fast", "on"):
            return True
        if low in ("false", "0", "no", "default", "standard", "off"):
            return False
    raise BridgeError("invalid_fast")


def _effort(value):
    if value is None:
        return None
    if isinstance(value, str) and value.strip().lower() in (*ALLOWED_EFFORTS, ""):
        return value.strip().lower()
    raise BridgeError("invalid_effort")


def _engine(value):
    if value is None:
        return None
    if isinstance(value, str) and value.strip().lower() in ENGINE_ALIASES:
        return ENGINE_ALIASES[value.strip().lower()]
    raise BridgeError("invalid_model")


def _select(engine, state, raw, effort, fast):
    models = state["base_models"]
    if engine == "grok":
        if not models:
            raise BridgeError("invalid_model")
        allowed = frozenset(item["id"] for item in list_expanded_models(engine, models))
        model, level, flag = _grok_variant(models, raw, effort, fast)
        if model not in allowed:
            raise BridgeError("invalid_model")
        return model, level, flag, allowed

    if not raw:
        if not models:
            raise BridgeError("invalid_model")
        raw = _default(engine, models)[0]["id"]
    bm = next((m for m in models if m["id"] == raw), None)
    base, suffix, suffix_fast = (raw, None, False) if bm else split_fast_and_effort(raw)
    if not bm:
        bm = next((m for m in models if m["id"] == base), None)
    prefixes = ("gpt-", "o3", "o4", "codex") if engine == "gpt" else ("gemini-", "claude-")
    if (base in state.get("blocked", ()) or raw in state.get("blocked", ())
            or not bm and not base.lower().startswith(prefixes)):
        raise BridgeError("invalid_model")
    if suffix in _SKIPPED_EFFORTS or (suffix and effort is not None and suffix != effort):
        raise BridgeError("invalid_effort")
    if suffix_fast and fast is False or engine == "agy" and (suffix_fast or fast):
        raise BridgeError("invalid_fast")
    options = bm["efforts"] if bm else ALLOWED_EFFORTS
    if engine == "agy" and ((bm and not options) or effort == "" and (not bm or "" in bm["variant_ids"])):
        if suffix or effort:
            raise BridgeError("invalid_effort")
        return base, "", False, frozenset()
    if not options or effort == "":
        raise BridgeError("invalid_effort")
    level = effort or suffix or options[0]
    if level not in options:
        raise BridgeError("invalid_effort")
    model = base if engine == "gpt" else f"{base}-{level}"
    return model, level, bool(fast or suffix_fast), frozenset()


def _resolve(requested_model, explicit_engine, explicit_effort, explicit_fast, deadline, check):
    engine = _engine(explicit_engine)
    raw = (requested_model or "").strip()
    if "/" in raw:
        prefix, raw = raw.split("/", 1)
        selected = _engine(prefix)
        if (engine and selected != engine) or not raw:
            raise BridgeError("invalid_model")
        engine = selected
    if raw.lower() in ("", "default", "local-model", "auto"):
        raw = ""
        engine = engine or DEFAULT_ENGINE
    elif not MODEL_ID_PATTERN.fullmatch(raw):
        raise BridgeError("invalid_model")
    if engine == "grok" and raw and not GROK_MODEL_PATTERN.fullmatch(raw):
        raise BridgeError("invalid_model")
    if engine is None:
        if GROK_MODEL_PATTERN.fullmatch(raw):
            engine = "grok"
        else:
            for candidate in ("gpt", "agy"):
                state = get_engine_models(candidate, deadline=deadline, check=check)
                if any(m["id"] in (raw, split_fast_and_effort(raw)[0]) for m in state["base_models"]):
                    engine = candidate
                    break
            if not engine:
                engine = "agy" if raw.startswith(("gemini-", "claude-")) else "gpt"
    state = get_engine_models(engine, deadline=deadline, check=check)
    return (engine, *_select(engine, state, raw, _effort(explicit_effort), parse_bool_optional(explicit_fast)))


def resolve_route(requested_model, explicit_engine=None, explicit_effort=None, explicit_fast=None, deadline=None):
    return _resolve(requested_model, explicit_engine, explicit_effort, explicit_fast, deadline, lambda: None)[:4]


def _cli_info(engine, refresh):
    binary = find_cli_binary(engine)
    capability = RUNTIME.capabilities(engine, binary)
    spec = ENGINE_SPECS[engine]
    try:
        if not capability["available"]:
            raise BridgeError("cli_not_found")
        state = get_engine_models(engine, force_refresh=refresh)
    except BridgeError:
        state = dict(base_models=fallback_base_models(engine), source="fallback", updated_at=None)
    models = state["base_models"]
    dc = {"model": "", "effort": "", "fast": False}
    model = ""
    if models:
        model, effort, fast, _ = _select(engine, state, "", None, None)
        dc.update(model=_default(engine, models)[0]["id"], effort=effort, fast=fast)
    return {**capability, "id": engine, "label": spec["label"], "subtitle": spec["subtitle"],
            "supports_fast": spec["supports_fast"], "efforts": list(spec["efforts"]),
            "default_config": dc, "default_model": model,
            "base_models": [public_base_model(bm) for bm in models],
            "model_source": state["source"], "models_updated_at": state["updated_at"],
            "models": list_expanded_models(engine, models)}


def discover_clis(force_refresh=False):
    with ThreadPoolExecutor(max_workers=3) as pool:
        infos = pool.map(lambda engine: _cli_info(engine, force_refresh), ENGINE_SPECS)
        return dict(zip(ENGINE_SPECS, infos))


def extract_text_content(content):
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        raise BridgeError()
    parts = []
    for item in content:
        if isinstance(item, dict) and item.get("type") == "text":
            item = item.get("text")
        if not isinstance(item, str):
            raise BridgeError()
        parts.append(item)
    return "\n".join(parts)


def parse_completion_request(body, *, allow_stream):
    if not isinstance(body, dict):
        raise BridgeError()
    stream = body.get("stream", False)
    if type(stream) is not bool or stream and not allow_stream:
        raise BridgeError()
    messages = body.get("messages")
    if not isinstance(messages, list) or not messages:
        raise BridgeError()
    for message in messages:
        if (not isinstance(message, dict) or not isinstance(message.get("role", "user"), str)
                or not extract_text_content(message.get("content")).strip()):
            raise BridgeError()
    if body.get("model") is not None and not isinstance(body["model"], str):
        raise BridgeError()
    if "temperature" in body and type(body["temperature"]) not in (float, int):
        raise BridgeError()
    parse_bool_optional(body.get("fast"))
    for names, normalizer in [(("engine", "cli"), _engine), (("reasoning_effort", "effort"), _effort)]:
        values = {normalizer(body[k]) for k in names if body.get(k) is not None}
        if len(values) > 1:
            raise BridgeError()
    fmt = body.get("input_format", "plain")
    if fmt not in ("plain", "tagged_v1") or body.get("cache_policy", "default") not in (
            "default", "refresh", "no-store"):
        raise BridgeError()
    count = body.get("segment_count")
    if fmt == "tagged_v1" or "segment_count" in body:
        if type(count) is not int or not 1 <= count <= 80:
            raise BridgeError()
    return body


def validate_tagged_output(text, expected_count):
    # Only complete, canonical records can enter the LRU. The client still
    # receives the entire original output for selective recovery.
    seen = set()
    pos = 0
    for match in re.finditer(r"<<<(0|[1-9][0-9]?)>>>", text):
        if text[pos:match.start()].strip() or match.start() < pos:
            return False
        index = int(match[1])
        if index in seen or index >= expected_count:
            return False
        close = f"<<</{index}>>>"
        end = text.find(close, match.end())
        if end < 0:
            return False
        content = text[match.end():end]
        if content.endswith("<") or not content.strip() or re.search(r"<<|>>|<\s*/?\s*[0-9]+\s*>", content):
            return False
        seen.add(index)
        pos = end + len(close)
    return len(seen) == expected_count and not text[pos:].strip()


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


def complete(body, ticket):
    ticket.check()
    t0 = time.monotonic()
    effort = body.get("reasoning_effort")
    engine, model, level, fast, allowed = _resolve(
        body.get("model"), body.get("engine") or body.get("cli"),
        effort if effort is not None else body.get("effort"), body.get("fast"),
        ticket.deadline, ticket.check)
    ticket.check()
    timings = dict(route=(time.monotonic() - t0) * 1000,
                   queue=(t0 - ticket.created) * 1000, cli=0)
    prompt = build_prompt(body["messages"])
    fmt = body.get("input_format", "plain")
    count = body.get("segment_count")
    policy = body.get("cache_policy", "default")
    key = jobs.digest(["guardrail-v1", fmt, count, engine, model, level, fast, prompt])
    binary = find_cli_binary(engine)

    def run(check, start):
        return RUNTIME.execute(engine, binary, model, level, fast, prompt, ticket.deadline,
                               allowed=allowed, check=check, start=start, timings=timings)

    def valid(text):
        return fmt == "plain" or validate_tagged_output(text, count)

    text, cache = REGISTRY.translate(ticket, key, policy, run, valid, timings)
    ticket.check()
    timings["total"] = (time.monotonic() - ticket.created) * 1000
    result = {"id": "chatcmpl-" + uuid.uuid4().hex[:16], "object": "chat.completion",
              "created": int(time.time()), "model": model,
              "choices": [{"index": 0, "message": {"role": "assistant", "content": text},
                           "finish_reason": "stop"}],
              "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}}
    headers = {"X-Bridge-Cache": cache, "X-Bridge-Engine": engine, "X-Bridge-Effort": level,
               "X-Bridge-Fast": str(fast).lower(),
               "Server-Timing": ", ".join(f"{k};dur={v:.1f}" for k, v in timings.items())}
    return dict(result=result, cache=cache, timings_ms={k: round(v, 1) for k, v in timings.items()}), headers


def readiness():
    clis = {engine: {"available": RUNTIME.capabilities(engine, find_cli_binary(engine), probe=False)["available"]}
            for engine in ENGINE_SPECS}
    return dict(status="ok", service=SERVICE, host=CONFIG.host, port=CONFIG.port,
                instance_id=REGISTRY.instance, clis=clis)


def health(refresh=False):
    clis = discover_clis(refresh)
    with REGISTRY.lock:
        entries = len(REGISTRY.cache)
    return dict(status="ok", service=SERVICE, host=CONFIG.host, port=CONFIG.port,
                protocol_version=2, instance_id=REGISTRY.instance,
                default_engine=DEFAULT_ENGINE, max_concurrency=CONFIG.max_concurrency,
                timeout_sec=CONFIG.timeout_sec, cache_size=CONFIG.cache_size, cache_entries=entries,
                capabilities=dict(jobs_v1=True, job_cancel=True, job_idempotency=True,
                                  cache_no_store=True, cache_refresh=True, tagged_batch_v1=True),
                auth=dict(mode=CONFIG.auth.mode, token_required=CONFIG.auth.digest is not None,
                          allow_no_origin=CONFIG.auth.allow_no_origin),
                limits=dict(max_body_bytes=CONFIG.max_body_bytes, agy_max_prompt_bytes=CONFIG.agy_max_prompt_bytes,
                            job_result_ttl_sec=CONFIG.job_result_ttl_sec, max_jobs=CONFIG.max_jobs), clis=clis)


def model_list(refresh):
    clis = discover_clis(refresh)
    groups = {}
    for engine, spec in ENGINE_SPECS.items():
        items = []
        for item in clis[engine]["models"]:
            items.append({**item, "prefixed_id": engine + "/" + item["id"], "object": "model",
                          "created": int(time.time()), "owned_by": spec["owned_by"], "engine": engine,
                          "cli": engine, "group": spec["label"], "subtitle": spec["subtitle"],
                          "available": clis[engine]["available"]})
        groups[engine] = items
    return {"object": "list", "groups": groups, "data": [m for items in groups.values() for m in items]}


ROUTES = {"/health": "health", "": "health", "/v1/models": "models", "/models": "models",
          "/v1/chat/completions": "chat", "/chat/completions": "chat", "/v1/jobs": "jobs"}
CORS_HEADERS = ("Content-Type", "Authorization", "X-Requested-With", "X-Job-Key")
METHODS = ("GET", "POST", "DELETE", "OPTIONS")


class SafeThreadingHTTPServer(ThreadingHTTPServer):
    def service_actions(self):
        for handler in LOGGER.handlers:
            if hasattr(handler, "maintain"):
                handler.maintain()

    def handle_error(self, request, client_address):
        safe_log("internal_error")


class IPv6ThreadingHTTPServer(SafeThreadingHTTPServer):
    address_family = socket.AF_INET6


class BridgeHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def setup(self):
        self.timeout = CONFIG.socket_timeout_sec
        super().setup()

    def handle_one_request(self):
        self.route = "unknown"
        self.origin = None
        self.sent = False
        self.t0 = time.monotonic()
        try:
            super().handle_one_request()
        except OSError:
            self._disconnect()

    def log_request(self, code="-", size="-"):
        safe_log("request", route=self.route, status=int(code), elapsed_ms=int((time.monotonic()-self.t0)*1000))

    def log_message(self, *args):
        pass

    def log_error(self, *args):
        safe_log("request_error")

    def send_error(self, code, message=None, explain=None):
        if not self.sent:
            self._error(BridgeError())

    def _disconnect(self):
        self.close_connection = True
        safe_log("client_disconnected")
        return False

    def safe_write(self, data):
        try:
            self.wfile.write(data)
            return True
        except OSError:
            return self._disconnect()

    def safe_flush(self):
        try:
            self.wfile.flush()
            return True
        except OSError:
            return self._disconnect()

    def finish(self):
        try:
            super().finish()
        except OSError:
            self._disconnect()

    def _headers(self, status, size, extra=None, stream=False, close=False):
        self.sent = True
        self.send_response(status)
        self.send_header("Vary", "Origin")
        if self.origin:
            self.send_header("Access-Control-Allow-Origin", self.origin)
            self.send_header("Access-Control-Allow-Methods", ", ".join(METHODS))
            self.send_header("Access-Control-Allow-Headers", ", ".join(CORS_HEADERS))
            self.send_header("Access-Control-Allow-Private-Network", "true")
            self.send_header("Access-Control-Expose-Headers",
                             "X-Bridge-Cache, X-Bridge-Engine, X-Bridge-Effort, X-Bridge-Fast, Server-Timing")
        self.send_header("Cache-Control", "no-store")
        if stream:
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        elif status != 204:
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(size))
        if close or stream:
            self.close_connection = True
            self.send_header("Connection", "close")
        for name, value in (extra or {}).items():
            self.send_header(name, value)
        try:
            self.end_headers()
            return True
        except OSError:
            return self._disconnect()

    def _json(self, status, payload, extra=None, close=False):
        body = b"" if payload is None else json.dumps(payload, ensure_ascii=False).encode()
        if self._headers(status, len(body), extra, close=close) and body:
            self.safe_write(body)

    def _error(self, error):
        self._json(error.status, {"error": error.public()}, close=True)

    def _sse(self, result, headers):
        if not self._headers(200, 0, headers, stream=True):
            return
        common = {k: result[k] for k in ("id", "created", "model")}
        text = result["choices"][0]["message"]["content"]
        for delta in ({"role": "assistant", "content": ""}, {"content": text}, {}):
            chunk = dict(common, object="chat.completion.chunk",
                         choices=[dict(index=0, delta=delta, finish_reason=None if delta else "stop")])
            if not self.safe_write(("data: " + json.dumps(chunk, ensure_ascii=False) + "\n\n").encode()):
                return
        if self.safe_write(b"data: [DONE]\n\n"):
            self.safe_flush()

    def _one(self, header, code="invalid_request"):
        values = self.headers.get_all(header, [])
        if len(values) > 1:
            raise BridgeError(code)
        return values[0] if values else None

    def _authorize(self):
        origin = self._one("Origin", "origin_denied")
        if not CONFIG.auth.permits(origin):
            raise BridgeError("origin_required" if origin is None else "origin_denied")
        self.origin = origin
        if self.command == "OPTIONS":
            method = self._one("Access-Control-Request-Method")
            requested = self._one("Access-Control-Request-Headers")
            if method is not None and method not in METHODS:
                raise BridgeError()
            if requested is not None and not {x.strip().lower() for x in requested.split(",")} <= {
                    name.lower() for name in CORS_HEADERS}:
                raise BridgeError()
        elif not CONFIG.auth.accepts(self._one("Authorization", "authentication_required")):
            raise BridgeError("authentication_required")

    def _length(self):
        if "Transfer-Encoding" in self.headers:
            raise BridgeError()
        raw = self._one("Content-Length")
        if raw is None:
            return 0
        raw = raw.strip()
        if not re.fullmatch("[0-9]+", raw):
            raise BridgeError()
        if self.command != "POST" and (len(raw) > 12 or int(raw) != 0):
            raise BridgeError()
        if len(raw) > 12 or int(raw) > CONFIG.max_body_bytes:
            raise BridgeError("body_too_large")
        return int(raw)

    def _body(self, size, ticket):
        raw = bytearray()
        try:
            while len(raw) < size:
                self.connection.settimeout(min(CONFIG.socket_timeout_sec, remaining(ticket.deadline)))
                chunk = self.rfile.read1(min(size - len(raw), 65536))
                if not chunk:
                    raise BridgeError()
                raw.extend(chunk)
        except OSError:
            ticket.check()
            raise BridgeError("request_timeout") from None
        finally:
            self.connection.settimeout(CONFIG.socket_timeout_sec)
        try:
            body = json.loads(raw.decode("utf-8"))
            # Reject non-finite numbers and unpaired surrogates even in optional fields.
            json.dumps(body, ensure_ascii=False, allow_nan=False).encode()
        except (ValueError, RecursionError):
            raise BridgeError() from None
        return parse_completion_request(body, allow_stream=self.route == "chat")

    def _post(self, size):
        if self.route not in ("chat", "jobs"):
            raise BridgeError("not_found")
        ticket = jobs.Ticket(self.t0, self.t0 + CONFIG.timeout_sec)
        body = self._body(size, ticket)
        ticket.check()
        if self.route == "jobs":
            job_id = body.pop("request_id", None)
            return self._json(202, REGISTRY.submit(job_id, self._one("X-Job-Key"), body, ticket))
        data, headers = complete(body, ticket)
        REGISTRY.publish(ticket)
        if body.get("stream"):
            return self._sse(data["result"], headers)
        self._json(200, data["result"], headers)

    def _dispatch(self):
        self.t0 = time.monotonic()
        path, _, query = self.path.partition("?")
        path = path.rstrip("/")
        self.route = ROUTES.get(path, "unknown")
        if path.startswith("/v1/jobs/"):
            self.route = "job_cancel" if self.command == "DELETE" else "job_status"
        try:
            self._authorize()
            size = self._length()
            if self.command == "OPTIONS":
                return self._json(204, None)
            if self.command == "POST":
                if not HTTP_INFLIGHT_SEM.acquire(blocking=False):
                    raise BridgeError("overloaded")
                try:
                    return self._post(size)
                finally:
                    HTTP_INFLIGHT_SEM.release()
            if self.route in ("job_status", "job_cancel"):
                status, data = REGISTRY.access(path[len("/v1/jobs/"):], self._one("X-Job-Key"),
                                               self.command == "DELETE")
                return self._json(status, data)
            if self.command == "GET" and self.route in ("health", "models"):
                if self.route == "health" and query == "ready=1":
                    return self._json(200, readiness())
                refresh = any(v.lower() in ("1", "true") for v in parse_qs(query).get("refresh", []))
                if not HTTP_INFLIGHT_SEM.acquire(blocking=False):
                    raise BridgeError("overloaded")
                try:
                    return self._json(200, health(refresh) if self.route == "health" else model_list(refresh))
                finally:
                    HTTP_INFLIGHT_SEM.release()
            raise BridgeError("not_found")
        except Exception as exc:
            if self.sent:
                self._disconnect()
            else:
                self._error(normalize_error(exc))

    do_GET = do_POST = do_DELETE = do_OPTIONS = _dispatch


def warmup():
    try:
        discover_clis()
    except Exception:
        safe_log("internal_error")


def main():
    config = load_config(os.environ)
    configure(config)
    label = os.environ.get("AI_TRANSLATOR_LABEL") if os.environ.get("AI_TRANSLATOR_MANAGED") == "1" else None
    cls = IPv6ThreadingHTTPServer if config.host == "::1" else SafeThreadingHTTPServer
    try:
        server = cls((config.host, config.port), BridgeHandler)
    except OSError as exc:
        if exc.errno == errno.EADDRINUSE:
            sys.exit(agent_manager.occupied_hint(config))
        raise
    with server, management_socket(config, label, readiness):
        if label:
            LOGGER.addHandler(make_handler(log_dir(label)))
        threading.excepthook = lambda _: safe_log("internal_error")
        safe_log("ready")
        print(f"CLI Bridge 已啟動，監聽埠 {config.port}")
        for engine, info in readiness()["clis"].items():
            print(f"{engine} {'available' if info['available'] else 'unavailable'}")
        threading.Thread(target=warmup, daemon=True).start()
        try:
            server.serve_forever()
        finally:
            REGISTRY.close()
            safe_log("stopping")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
    except Exception:
        sys.exit("Bridge 啟動失敗，請檢查設定及監聽埠。")

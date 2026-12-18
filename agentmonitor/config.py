"""config.json: log roots, server, detector thresholds, local HMAC key.

The file lives next to the package (project root). It is created on first run.
It holds a random HMAC key used to hash tool arguments, so keep it out of git.
"""
from __future__ import annotations

import copy
import json
import os
import secrets
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = Path(os.environ.get("AGENTMONITOR_CONFIG", ROOT / "config.json"))

DEFAULTS: dict = {
    "log_roots": [
        {"source": "claude", "path": "~/.claude/projects", "enabled": True},
        {"source": "codex", "path": "~/.codex/sessions", "enabled": True},
        {"source": "codex", "path": "~/.codex/archived_sessions", "enabled": True},
    ],
    "db_path": "data/agentmonitor.db",
    "pricing_path": "pricing.json",
    "host": "127.0.0.1",
    "port": 8765,
    "scan_interval_sec": 30,
    "detectors": {
        "cache_drop_window": 5,           # previous requests used for the median
        "cache_drop_points": 0.30,        # drop in hit rate (0..1) vs that median
        "cache_drop_min_prompt": 10000,   # ignore small prompts
        "context_jump_min_tokens": 20000, # absolute floor for a context jump
        "context_jump_mad_k": 3.0,        # jump > k * MAD of the session's deltas
        "context_util_warn": 0.80,        # prompt / context window
        "dup_tool_min_count": 2,          # same tool + same args hash in one session
    },
    "hmac_key": None,
}

_lock = threading.Lock()


def _merge(base: dict, override: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = v
    return out


def load(path: Path | None = None) -> dict:
    path = Path(path or CONFIG_PATH)
    with _lock:
        data = {}
        if path.exists():
            data = json.loads(path.read_text(encoding="utf-8"))
        cfg = _merge(DEFAULTS, data)
        if not cfg.get("hmac_key"):
            cfg["hmac_key"] = secrets.token_hex(32)
            _write(path, cfg)
        elif not path.exists():
            _write(path, cfg)
        cfg["_path"] = str(path)
        return cfg


def save(cfg: dict) -> None:
    path = Path(cfg.get("_path") or CONFIG_PATH)
    with _lock:
        _write(path, cfg)


def _write(path: Path, cfg: dict) -> None:
    clean = {k: v for k, v in cfg.items() if not k.startswith("_")}
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(clean, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


def resolve(cfg: dict, rel: str) -> Path:
    p = Path(os.path.expanduser(rel))
    return p if p.is_absolute() else ROOT / p

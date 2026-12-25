#!/usr/bin/env python3
"""Shared utilities for tripwire: config loading, JSONL parsing, and audit logging."""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

DEFAULT_CONFIG: dict[str, Any] = {
    "verbose_hooks": False,
    "strict_blind_edit": False,
    "strict_stop_unverified": False,
    "overcheck_post_pass_tool_limit": 6,
    "overcheck_wall_minutes": 18,
    "audit_log_relpath": ".claude/tripwire-audit.jsonl",
    "smoke_gate": {
        "enabled": False,
        "strict": False,
        "command": "",
        "max_step_time_regression_pct": 15.0,
        "require_trainable_params_match": True,
        "require_nonzero_grads": True,
        "baseline_path": ".claude/tripwire-smoke-baseline.json",
    },
    "cross_vendor": {
        "default_provider": "gemini",
        "spec_files": ["DESIGN.md", "PLAN.md", "SPEC.md", "CLAUDE.md"],
        "max_diff_chars": 40000,
    },
}

RULE_FILE_PATTERNS = (
    "CLAUDE.md",
    "CLAUDE.local.md",
    "AGENTS.md",
    "/.claude/",
)

TRIGGER_PHRASES = (
    "bit-identical",
    "bit identical",
    "bitwise identical",
    "unreviewed",
    "zero tolerance",
    "never deviate",
)


def deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    merged = dict(base)
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(merged.get(k), dict):
            merged[k] = deep_merge(merged[k], v)
        else:
            merged[k] = v
    return merged


def load_config(cwd: str | Path | None = None) -> dict[str, Any]:
    root = Path(cwd or os.getcwd())
    candidates = [
        root / ".tripwire.json",
        root / ".claude" / "tripwire.json",
        Path.home() / ".claude" / "tripwire.json",
    ]
    cfg = deep_merge({}, DEFAULT_CONFIG)
    for path in reversed(candidates):
        if path.is_file():
            try:
                user_cfg = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(user_cfg, dict):
                    cfg = deep_merge(cfg, user_cfg)
            except (OSError, json.JSONDecodeError):
                pass
    return cfg


def normalize_path(path_str: str | None, cwd: str | None = None) -> str:
    if not path_str:
        return ""
    p = Path(path_str)
    if not p.is_absolute() and cwd:
        p = Path(cwd) / p
    try:
        return str(p.resolve())
    except OSError:
        return os.path.normpath(str(p))


def is_rule_or_memory_file(path_str: str | None) -> bool:
    if not path_str:
        return False
    norm = path_str.replace("\\", "/")
    name = os.path.basename(norm)
    if name in ("CLAUDE.md", "CLAUDE.local.md", "AGENTS.md", "MEMORY.md"):
        return True
    if "/.claude/" in norm or norm.startswith(".claude/"):
        return True
    if "/memory/" in norm and norm.endswith(".md"):
        return True
    return False


def parse_timestamp(ts: Any) -> datetime | None:
    if not isinstance(ts, str) or not ts:
        return None
    try:
        return datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except ValueError:
        return None


def load_jsonl_records(path: str | Path) -> tuple[list[dict[str, Any]], int]:
    records: list[dict[str, Any]] = []
    malformed = 0
    p = Path(path)
    if not p.is_file():
        return records, malformed
    with p.open("r", encoding="utf-8", errors="replace") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
                if isinstance(obj, dict):
                    records.append(obj)
                else:
                    malformed += 1
            except json.JSONDecodeError:
                malformed += 1
    return records, malformed


def find_recent_transcripts(cwd: str | None = None, limit: int = 5) -> list[Path]:
    projects_dir = Path.home() / ".claude" / "projects"
    if not projects_dir.is_dir():
        return []
    files = list(projects_dir.glob("*/*.jsonl"))
    if cwd:
        slug = cwd.replace("/", "-").replace("_", "-")
        matching = [f for f in files if slug.lstrip("-") in f.parent.name]
        if matching:
            files = matching
    files.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    return files[:limit]


def append_audit_event(cwd: str | None, event: dict[str, Any], cfg: dict[str, Any] | None = None) -> None:
    if not cwd:
        return
    cfg = cfg or load_config(cwd)
    rel = cfg.get("audit_log_relpath", ".claude/tripwire-audit.jsonl")
    log_path = Path(cwd) / rel
    try:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "ts": datetime.now(timezone.utc).isoformat(),
            **event,
        }
        with log_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(payload) + "\n")
    except OSError:
        pass
